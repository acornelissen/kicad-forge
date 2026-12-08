"""PCB-LIB: the board's footprints still match the libraries they came from.

A footprint on the board is a COPY. Edit the library afterwards - or build
the board against a library version you no longer have - and the two drift,
with nothing in the board file to say so. KiCad reports it as
lib_footprint_mismatch, and it matters two ways: a fab package plots the
copy on the board, so a library fix silently does not ship; and a board
nobody can rebuild from its libraries is a board nobody can revise.

Origin: the sweep that followed ICARUS's 2026-08-23
report. lib_footprint_mismatch was the single largest category no kforge gate
looked at - 257 violations across the boards on hand - because PCB-DRC and
PCB-SILK each carried a private allowlist and discarded everything else.

Findings key on library:footprint, not on the part. The mismatch is a
property of the FOOTPRINT: L45 v3's 81 violations are two footprints, another
board's 63 are fifteen, T45 v5's 27 are ten. Keying per placement would demand 81
override entries to say one thing, and nobody writes 81 - they stop running
the gate, which is the failure this gate exists to prevent. It is the same
lesson as C965789's rotation residual: key a finding on the thing the defect
belongs to.
"""

from __future__ import annotations

import re
from collections import defaultdict

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.gates.drc_types import owned_by, placed

_TRACKED_TYPES = tuple(sorted(owned_by("PCB-LIB")))
_MISMATCH_RE = re.compile(
    r"Footprint '([^']+)' does not match copy in library '([^']+)'"
)


def _footprint_key(v) -> str:
    """library:footprint, read from KiCad's own description. Anything that
    does not parse falls back to the violation type, so an unexpected
    wording groups everything under one honest key rather than crashing."""
    m = _MISMATCH_RE.search(v.get("description", ""))
    return f"{m.group(2)}:{m.group(1)}" if m else v.get("type", "lib")


def _refs(violations) -> list[str]:
    out = []
    for v in violations:
        for item in v.get("items", []):
            text = item.get("description", "")
            m = re.search(r"Footprint (\S+)", text)
            if m:
                out.append(m.group(1))
    return sorted(set(out))


class PcbLib:
    id = "PCB-LIB"
    what = "each footprint on the board still matches the library it came from"
    stages = frozenset({"layout", "fab"})
    origin = (
        "257 lib_footprint_mismatch violations across "
        "the boards on hand, discarded unseen by two allowlists"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        try:
            report = ctx.drc_report()
        except ForgeError as e:
            return unchecked(self, f"kicad-cli unavailable: {e}")

        by_footprint = defaultdict(list)
        for v in report.get("violations", []):
            if v.get("type") in _TRACKED_TYPES:
                by_footprint[_footprint_key(v)].append(v)

        findings = []
        for key, violations in sorted(by_footprint.items()):
            refs = _refs(violations)
            where = (
                f" ({', '.join(refs[:4])}{'...' if len(refs) > 4 else ''})"
                if refs
                else ""
            )
            findings.append(
                Finding(
                    key=key,
                    detail=(
                        f"{key} differs from its library copy, on "
                        f"{len(violations)} placement(s){where} - update the "
                        "footprint from the library, or the library from the "
                        "board, so the two say the same thing"
                    ),
                    at=tuple(point for v in violations for point in placed(v)),
                )
            )

        total = sum(len(v) for v in by_footprint.values())
        return finish(
            self,
            ctx,
            findings,
            f"{len(by_footprint)} footprint(s) differ from their library copy, "
            f"across {total} placement(s)",
        )
