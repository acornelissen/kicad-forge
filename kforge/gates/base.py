"""The gate framework's core types.

A gate inspects some part of the design and returns a CheckResult. Severity
is never part of that result — a gate either passes, fails, or is not
applicable (na). Failures can be recorded as accepted overrides (see
kforge.gates.overrides), but they are never silenced: an accepted finding is
still printed, just no longer blocking.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from kforge import ForgeError
from kforge.config import NetSpec, board_config, board_names, net_config, net_specs
from kforge.gates.overrides import Override
from kforge.kicad import drc_json, erc_json
from kforge.model import Design
from kforge.model.from_netlist import netlist_from_sch
from kforge.model.from_pcb import load_pcb
from kforge.sch.read import SchDocument, load_sch

Status = Literal["pass", "fail", "na"]


@dataclass(frozen=True)
class Finding:
    key: str  # stable override key: a ref, a net, "type:refs", a file:line
    detail: str
    # Where on the board it is, when the gate knows: (x, y) in millimetres
    # on the page, as KiCad's editor shows them. Kept out of `detail`, so
    # the same defect in 22 places is still one line with 22 places.
    at: tuple[tuple[float, float], ...] = ()


@dataclass
class CheckResult:
    gate_id: str
    status: Status
    origin: str
    evidence: str
    findings: list[Finding] = field(default_factory=list)  # unaccepted
    accepted: list[Finding] = field(default_factory=list)  # overridden
    # What a reader needs once to make sense of several findings. Said on
    # every finding it buried them; said here it is one line.
    notes: list[str] = field(default_factory=list)
    # What a reader must hear whether the gate passes or fails: something
    # about the run itself, such as a package from another kforge version.
    warnings: list[str] = field(default_factory=list)


@dataclass
class Context:
    repo: Path
    sch: Path | None = None
    pcb: Path | None = None
    overrides: list[Override] = field(default_factory=list)
    # One gate's own hook into this run, keyed by a name only that gate
    # needs to know - e.g. FAB-LAYERS' --export-cmd passthrough, SRC-LIVE's
    # injectable fetch. A Nth gate-specific need is a new key, never a new
    # Context field. See kforge.gates.fab_layers.EXPORT_CMD_KEY and
    # kforge.gates.src_live.FETCH_KEY for the pattern each key follows: a
    # module-level constant next to the gate that owns it, so the string
    # lives in exactly one place.
    extras: dict[str, Any] = field(default_factory=dict)
    _pcb_design: Design | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _sch_doc: SchDocument | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _drc: dict | None = field(default=None, init=False, repr=False, compare=False)
    _erc: dict | None = field(default=None, init=False, repr=False, compare=False)
    _netlist: Design | None = field(default=None, init=False, repr=False, compare=False)
    _board_names: tuple[str, ...] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def pcb_path(self) -> Path:
        if self.pcb is None:
            raise ForgeError("this check reads a board file, and the run has none")
        return self.pcb

    def sch_path(self) -> Path:
        if self.sch is None:
            raise ForgeError("this check reads a schematic, and the run has none")
        return self.sch

    def extra(self, key: str, default: Any = None) -> Any:
        return self.extras.get(key, default)

    @property
    def board_names(self) -> tuple[str, ...]:
        """The names this board answers to, its path in the repo first
        (kforge.config.board_names). Worked out once: it searches the repo."""
        if self._board_names is None:
            f = self.pcb or self.sch
            self._board_names = board_names(self.repo, f) if f else ()
        return self._board_names

    @property
    def board(self) -> str:
        """This board's own name: its project folder's path in the repo."""
        return self.board_names[0] if self.board_names else ""

    def board_config(self) -> dict:
        """kforge.toml's [board] settings for this board, [boards.<name>]
        applied (kforge.config.board_config)."""
        return board_config(self.repo, self.board_names)

    def net_volts(self) -> dict[str, float]:
        """kforge.toml's declared DC voltage for each net of this board
        (kforge.config.net_config)."""
        return net_config(self.repo, self.board_names)

    def net_specs(self) -> dict[str, NetSpec]:
        """Everything kforge.toml declares for each net of this board:
        voltage, current and where it comes from (kforge.config.net_specs)."""
        return net_specs(self.repo, self.board_names)

    def load_pcb(self) -> Design:
        """Parsed self.pcb, memoized: a stage run shares one Context across
        every gate, and several gates each read the same board file."""
        if self._pcb_design is None:
            self._pcb_design = load_pcb(self.pcb_path())
        return self._pcb_design

    def load_sch(self) -> SchDocument:
        """Parsed self.sch, memoized the same way as load_pcb()."""
        if self._sch_doc is None:
            self._sch_doc = load_sch(self.sch_path())
        return self._sch_doc

    def netlist(self) -> Design:
        """Exported netlist for self.sch, memoized the same way as load_pcb.

        Three gates read it now - SCH-NETCHECK, SCH-GOLDEN, FAB-GOLDEN - and
        every export shells out to kicad-cli for a full netlist run over the
        schematic. A stage shares one Context, so it should pay for one.
        """
        if self._netlist is None:
            self._netlist = netlist_from_sch(self.sch_path())
        return self._netlist

    def erc_report(self) -> dict:
        """KiCad's ERC for self.sch, memoized: SCH-ERC and FAB-ERC both read it."""
        if self._erc is None:
            self._erc = erc_json(self.sch_path())
        return self._erc

    def drc_report(self) -> dict:
        """KiCad's DRC for self.pcb, memoized for the whole stage.

        drc_json shells out to kicad-cli and runs a full DRC, so a gate
        that wants the report used to cost a board-sized DRC run - three
        of them per layout stage, on the same unchanged file. Every DRC
        category now has a gate that owns it (kforge.gates.drc_types), and
        that only works if a gate is cheap to add.

        A failure is deliberately not cached: kicad-cli missing is a fact
        about the environment, not about the board, and caching the
        exception would make one early failure permanent for the run.
        """
        if self._drc is None:
            self._drc = drc_json(self.pcb_path())
        return self._drc


class Gate(Protocol):
    id: str
    what: str  # what a pass means, in a line
    stages: frozenset[str]
    origin: str  # the failure that made the gate exist

    def run(self, ctx: Context) -> CheckResult: ...


# A DRC finding that named no net was once keyed type:<position>:<digest>.
# The position is gone from new keys; an override recorded with one is read
# as the key it would be written under now, so it still accepts what it
# accepted.
_POSITIONED = re.compile(r"(?P<type>[a-z_]+):\d+:(?P<digest>[0-9a-f]{8})")


def current_key(key: str) -> str:
    m = _POSITIONED.fullmatch(key)
    return f"{m['type']}:{m['digest']}" if m else key


def finish(
    gate: Gate,
    ctx: Context,
    findings: list[Finding],
    evidence: str,
    notes: Sequence[str] = (),
    warnings: Sequence[str] = (),
) -> CheckResult:
    """Split findings into accepted/unaccepted against ctx.overrides.

    A finding is accepted if an override matches (gate.id, finding.key).
    Status is "fail" iff any unaccepted findings remain.
    """
    keys = {(o.gate, current_key(o.key)) for o in ctx.overrides}
    accepted, open_ = [], []
    for f in findings:
        settled = (gate.id, f.key) in keys and not could_not_check(f.key)
        (accepted if settled else open_).append(f)
    return CheckResult(
        gate_id=gate.id,
        status="fail" if open_ else "pass",
        origin=gate.origin,
        evidence=evidence,
        findings=open_,
        accepted=accepted,
        notes=list(notes),
        warnings=list(warnings),
    )


# The evidence of a gate that could not make its check, and the key of the
# one finding it carries.
UNCHECKED = "could not check"
UNCHECKED_KEY = "unchecked"


def could_not_check(key: str) -> bool:
    """The key of something a gate could not look at: the whole check
    (`unchecked`), or one thing among those it did check (`unchecked:C123`,
    a part whose stock lookup failed). No override settles either. The
    finding is about the run, and an accept would pass whatever the gate
    would have found there on every later run."""
    return key == UNCHECKED_KEY or key.startswith(UNCHECKED_KEY + ":")


def unchecked(gate: Gate, why: str) -> CheckResult:
    """The gate could not make its check: its tool would not run, or what
    it reads could not be read. That is a refusal, not n/a. "Does not apply"
    is a fact about the board; "could not check" is a fact about the run,
    and a run that could not look must not report that it saw nothing.

    No override can accept it: the finding is about this machine, not the
    board, and an accepted one would wave through every defect the tool
    would have found from then on.
    """
    return CheckResult(
        gate_id=gate.id,
        status="fail",
        origin=gate.origin,
        evidence=UNCHECKED,
        findings=[Finding(key=UNCHECKED_KEY, detail=why)],
    )


def na(gate: Gate, evidence: str) -> CheckResult:
    return CheckResult(
        gate_id=gate.id, status="na", origin=gate.origin, evidence=evidence
    )
