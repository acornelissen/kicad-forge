"""What a part's datasheet requires around it, as rules kforge can check.

One file for each part, named for its LCSC number, in the shipped store
(kforge/facts/parts/) or a board repo's own kforge.facts/parts/. Someone
reads the datasheet and writes down what it asks for; SCH-DATASHEET holds
every board that uses the part to it. The file says which datasheet and
each rule says which page, so a reader can check the rule against its
source, which is the whole of its authority.

    lcsc = "C2860046"
    mpn = "TPS7A0233PDQNR"
    source = "TI TPS7A02 datasheet SBVS277C"
    verified_on = "2026-12-06"

    [[require]]
    pins = ["OUT"]
    cap = { min_uf = 1.0, to = "GND" }
    why = "C_OUT is 1 uF minimum: section 6.3 p5"

A rule names pins of the part, by number or by the name its symbol gives
them (a name several pins share covers each), and one of nine checks:

  cap = { min_uf = N, to = "PIN" }   a capacitor of at least N uF from each
                                     pin to the net of the part's own PIN.
                                     Also: max_uf, the most every capacitor
                                     between the two nets may add up to;
                                     together = true, when the minimum may
                                     be met by them added up; near =
                                     ["PIN", ...], other pins the capacitor
                                     may stand by (see below);
                                     effective_uf = N, the least that must
                                     be left at the net's DC voltage (see
                                     below)
  pull = { to = "PIN" }              a resistor from each pin to the net of
                                     PIN: a pull-up to a supply pin, a
                                     pull-down to a ground pin. With
                                     min_ohm, max_ohm or both, a resistor
                                     of a value in that range
  pullup = { ground = "PIN" }        a resistor from each pin to a supply
                                     that is not a pin of this part: any
                                     net some part has a power pin on,
                                     other than this part's ground. Takes
                                     min_ohm and max_ohm as pull does
  series = { min_ohm = N, max_ohm = N }
                                     whatever each pin goes to, it goes
                                     through one resistor of a value in
                                     that range, with nothing else on the
                                     pin. A pin left unconnected passes
  inductor = { to = "PIN" }          an inductor from each pin to the net of
                                     PIN, with min_uh, max_uh or both for
                                     its value in microhenries
  held = { to = "PIN" }              each pin is never left floating:
                                     another part drives its net (an
                                     output, bidirectional, tri-state or
                                     power pin), or a resistor runs from
                                     it to the net of PIN, to a supply or
                                     to a driven net. For a pin whose own
                                     pull lets go: TPS7A02's EN pulldown
                                     disconnects once EN has been high, so
                                     a switch from VIN to EN left the rail
                                     on when it opened
  connected = true                   each pin is wired to something
  unconnected = true                 each pin is wired to nothing
  tied = "PIN"                       each pin is on the same net as PIN

A resistance is in ohms. A part marked within 1 % of a limit counts as on
it.

Any rule can carry a condition, for a requirement the datasheet states for
one configuration only:

  when = { pin = "PIN", tied = "PIN" }       only where those two pins of
                                             the part share a net
  when = { pin = "PIN", connected = true }   only where that pin is wired
                                             to something (false: where it
                                             is not)

The board declares nothing: how it is wired says which configuration it is
in. A rule whose condition does not hold is set aside, and the gate says
how many were.

PCB-PLACE holds each such capacitor to within reach of its pin. Where the
datasheet states a minimum for a whole supply and not for one pin, the rule
names one of the supply's pins and lists the others in `near`: the one
capacitor may then stand by any of them.

A ceramic capacitor loses capacitance under DC bias: a 10 uF 0402 at 5 V
can keep less than half. Where the datasheet states a minimum after
derating, the rule says so with `effective_uf`, beside the nominal
`min_uf` the datasheet also gives (or the same number, when it gives only
the effective one). SCH-DATASHEET then reads each capacitor's DC-bias curve
(kforge.facts.bias) at the voltage across it, which the board declares in
kforge.toml as `[nets.NAME] volts = N`.

Nets are named through the part's own pins, never by a board's net names,
so one fact fits every board. A part whose datasheet asks for nothing
around it says so, with the reason: `nothing_required = "..."`.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.model import lcsc_number

KINDS = (
    "cap", "pull", "pullup", "series", "inductor", "connected", "unconnected",
    "tied", "held",
)  # fmt: skip


@dataclass(frozen=True)
class Rule:
    pins: tuple[str, ...]
    kind: str  # one of KINDS
    why: str  # the datasheet requirement, with its page
    to: str = ""  # cap, pull, tied, held: the part's own pin whose net is meant
    min_uf: float = 0.0  # cap only
    # cap only: other pins of the part the capacitor may stand by instead.
    # A minimum stated for a supply, not for one pin, is met by a capacitor
    # at any pin of that supply; PCB-PLACE measures to the nearest of them.
    near: tuple[str, ...] = ()
    # pull and series: the resistor's value, in ohms; None leaves that side
    # open. A pull with neither asks only that a resistor is there.
    min_ohm: float | None = None
    max_ohm: float | None = None
    # cap only: the most all the capacitors between the two nets may add up
    # to, and whether the minimum may be met by them added up too.
    max_uf: float | None = None
    together: bool = False
    # cap only: the least capacitance that must be left at the DC voltage
    # across the capacitor, in uF, where the datasheet states its minimum
    # after derating. None: the datasheet's minimum is nominal.
    effective_uf: float | None = None
    # inductor only: its value, in microhenries.
    min_uh: float | None = None
    max_uh: float | None = None
    # The configuration this rule is for: ("tied", pin, to) or
    # ("connected", pin, True or False). None: every board.
    when: tuple | None = None


@dataclass(frozen=True)
class PartFact:
    lcsc: str
    mpn: str
    source: str
    verified_on: str
    rules: tuple[Rule, ...]
    nothing_required: str = ""
    path: Path | None = None


def _limits(
    value: dict, others: set[str], where: str, kind: str, unit: str, what: str
) -> dict:
    """A rule's lower and upper limit in one unit, checked: {"min_<unit>":
    ..., "max_<unit>": ...} with None for a side the rule leaves open."""
    low, high = f"min_{unit}", f"max_{unit}"
    unknown = set(value) - others - {low, high}
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)} in {kind}")
    out = {}
    for key in (low, high):
        n = value.get(key)
        if n is not None and (
            isinstance(n, bool) or not isinstance(n, (int, float)) or n < 0
        ):
            raise ForgeError(f"{where}: {kind} {key} is {what}")
        out[key] = None if n is None else float(n)
    if out[low] is not None and out[high] is not None and out[low] > out[high]:
        raise ForgeError(f"{where}: {kind} {low} is above {high}")
    return out


def _ohms(value: dict, others: set[str], where: str, kind: str) -> dict:
    """A rule's resistance limits (see _limits)."""
    out = _limits(value, others, where, kind, "ohm", "a resistance in ohms")
    if kind == "series" and out["min_ohm"] is None and out["max_ohm"] is None:
        raise ForgeError(f"{where}: series needs min_ohm, max_ohm or both")
    return out


def _when(raw, where: str) -> tuple | None:
    """A rule's condition, checked: one pin of the part and one thing to be
    true of it on the boards the rule is for."""
    if raw is None:
        return None
    shape = (
        f'{where}: write when = {{ pin = "PIN", tied = "PIN" }} or '
        f'when = {{ pin = "PIN", connected = true }}'
    )
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("pin"), str)
        or not raw["pin"]
    ):
        raise ForgeError(shape)
    tests = set(raw) - {"pin"}
    if tests == {"tied"} and isinstance(raw["tied"], str) and raw["tied"]:
        return ("tied", raw["pin"], raw["tied"])
    if tests == {"connected"} and isinstance(raw["connected"], bool):
        return ("connected", raw["pin"], raw["connected"])
    raise ForgeError(shape)


def _rule(raw: dict, where: str) -> Rule:
    if not isinstance(raw, dict):
        raise ForgeError(f"{where}: a [[require]] entry must be a table")
    pins = raw.get("pins")
    if (
        not isinstance(pins, list)
        or not pins
        or not all(isinstance(p, str) for p in pins)
    ):
        raise ForgeError(f'{where}: a rule needs pins = ["NAME", ...]')
    why = raw.get("why")
    if not isinstance(why, str) or not why.strip():
        raise ForgeError(
            f"{where}: the rule for {', '.join(pins)} needs a why, citing the "
            "datasheet page it comes from"
        )
    kinds = [k for k in KINDS if k in raw]
    if len(kinds) != 1:
        raise ForgeError(
            f"{where}: the rule for {', '.join(pins)} needs exactly one of "
            f"{', '.join(KINDS)}, and has {len(kinds)}"
        )
    kind, value = kinds[0], raw[kinds[0]]
    unknown = set(raw) - {"pins", "why", "when", kind}
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)} in a rule")
    common = {
        "pins": tuple(pins),
        "kind": kind,
        "why": why.strip(),
        "when": _when(raw.get("when"), where),
    }

    if kind in ("connected", "unconnected"):
        if value is not True:
            raise ForgeError(f"{where}: write {kind} = true")
        return Rule(**common)
    if kind == "series":
        if not isinstance(value, dict) or not value:
            raise ForgeError(f"{where}: write series = {{ min_ohm = N, max_ohm = N }}")
        return Rule(**common, **_ohms(value, set(), where, "series"))
    if kind == "tied":
        if not isinstance(value, str) or not value:
            raise ForgeError(f'{where}: write tied = "PIN"')
        return Rule(**common, to=value)
    if kind == "pullup":
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("ground"), str)
            or not value["ground"]
        ):
            raise ForgeError(
                f'{where}: pullup needs ground = "PIN", the part\'s own ground pin'
            )
        return Rule(
            **common, to=value["ground"], **_ohms(value, {"ground"}, where, "pullup")
        )
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("to"), str)
        or not value["to"]
    ):
        raise ForgeError(f'{where}: {kind} needs to = "PIN", a pin of this part')
    if kind == "pull":
        return Rule(**common, to=value["to"], **_ohms(value, {"to"}, where, "pull"))
    if kind == "held":
        if set(value) != {"to"}:
            raise ForgeError(f'{where}: write held = {{ to = "PIN" }}')
        return Rule(**common, to=value["to"])
    if kind == "inductor":
        limits = _limits(value, {"to"}, where, "inductor", "uh", "an inductance in uH")
        return Rule(**common, to=value["to"], **limits)
    min_uf = value.get("min_uf")
    allowed = {"to", "min_uf", "near", "max_uf", "together", "effective_uf"}
    if not {"to", "min_uf"} <= set(value) <= allowed or isinstance(min_uf, bool):
        raise ForgeError(f'{where}: write cap = {{ min_uf = N, to = "PIN" }}')
    if not isinstance(min_uf, (int, float)) or min_uf <= 0:
        raise ForgeError(f"{where}: cap min_uf must be a number above 0")
    max_uf = value.get("max_uf")
    if max_uf is not None and (
        isinstance(max_uf, bool)
        or not isinstance(max_uf, (int, float))
        or max_uf < min_uf
    ):
        raise ForgeError(f"{where}: cap max_uf is a number, at least min_uf")
    effective_uf = value.get("effective_uf")
    if effective_uf is not None and (
        isinstance(effective_uf, bool)
        or not isinstance(effective_uf, (int, float))
        or effective_uf <= 0
    ):
        raise ForgeError(f"{where}: cap effective_uf must be a number above 0")
    together = value.get("together", False)
    if not isinstance(together, bool) or ("together" in value and not together):
        raise ForgeError(f"{where}: write together = true, or leave it out")
    near = value.get("near", [])
    if (
        not isinstance(near, list)
        or not all(isinstance(n, str) and n for n in near)
        or ("near" in value and not near)
    ):
        raise ForgeError(f'{where}: cap near is a list of pins, near = ["PIN", ...]')
    if near and len(pins) != 1:
        raise ForgeError(
            f"{where}: a cap rule with near is one capacitor for a supply, so "
            "it names one pin; the rest of that supply's pins go in near"
        )
    return Rule(
        **common,
        to=value["to"],
        min_uf=float(min_uf),
        near=tuple(near),
        max_uf=None if max_uf is None else float(max_uf),
        together=together,
        effective_uf=None if effective_uf is None else float(effective_uf),
    )


def read_part_fact(path: Path) -> PartFact:
    """One fact file, checked: a fact that cannot be traced to a datasheet,
    or whose rules cannot be read one way only, is refused by name."""
    where = path.name
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ForgeError(f"{where}: {e}") from e
    lcsc = lcsc_number(data.get("lcsc"), where)
    if lcsc is None or f"{lcsc}.toml" != path.name:
        raise ForgeError(f"{where}: lcsc must be the LCSC number the file is named for")
    for key in ("source", "verified_on"):
        if not str(data.get(key, "")).strip():
            raise ForgeError(
                f"{where}: needs {key}; a requirement nobody can check against "
                "its datasheet is not a fact"
            )
    rules = tuple(_rule(r, where) for r in data.get("require", []))
    nothing = str(data.get("nothing_required", "")).strip()
    if rules and nothing:
        raise ForgeError(f"{where}: has rules and nothing_required; keep one")
    if not rules and not nothing:
        raise ForgeError(
            f"{where}: has no [[require]] rule. If the datasheet asks for "
            'nothing around the part, say so: nothing_required = "why"'
        )
    return PartFact(
        lcsc=lcsc,
        mpn=str(data.get("mpn", "")),
        source=str(data["source"]).strip(),
        verified_on=str(data["verified_on"]),
        rules=rules,
        nothing_required=nothing,
        path=path,
    )


def load_part_facts(repo: Path | None = None) -> dict[str, PartFact]:
    """Every part fact kforge ships, overlaid with the repo's own: a fact in
    the repo's kforge.facts/parts/ replaces the shipped one for that part."""
    from kforge.facts import _root, overlay_root

    facts: dict[str, PartFact] = {}
    overlay = overlay_root(repo)
    for root in (_root(), overlay):
        folder = root / "parts" if root is not None else None
        if folder is None or not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.toml")):
            fact = read_part_fact(Path(str(path)))
            facts[fact.lcsc] = fact
    return facts
