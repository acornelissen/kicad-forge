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
them (a name several pins share covers each), and one of four checks:

  cap = { min_uf = N, to = "PIN" }   a capacitor of at least N uF from each
                                     pin to the net of the part's own PIN
                                     (near = ["PIN", ...] lists other pins
                                     it may stand by: see below)
  pull = { to = "PIN" }              a resistor from each pin to the net of
                                     PIN: a pull-up to a supply pin, a
                                     pull-down to a ground pin
  connected = true                   each pin is wired to something
  tied = "PIN"                       each pin is on the same net as PIN

PCB-PLACE holds each such capacitor to within reach of its pin. Where the
datasheet states a minimum for a whole supply and not for one pin, the rule
names one of the supply's pins and lists the others in `near`: the one
capacitor may then stand by any of them.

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

KINDS = ("cap", "pull", "connected", "tied")


@dataclass(frozen=True)
class Rule:
    pins: tuple[str, ...]
    kind: str  # one of KINDS
    why: str  # the datasheet requirement, with its page
    to: str = ""  # cap, pull, tied: the part's own pin whose net is meant
    min_uf: float = 0.0  # cap only
    # cap only: other pins of the part the capacitor may stand by instead.
    # A minimum stated for a supply, not for one pin, is met by a capacitor
    # at any pin of that supply; PCB-PLACE measures to the nearest of them.
    near: tuple[str, ...] = ()


@dataclass(frozen=True)
class PartFact:
    lcsc: str
    mpn: str
    source: str
    verified_on: str
    rules: tuple[Rule, ...]
    nothing_required: str = ""
    path: Path | None = None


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
    unknown = set(raw) - {"pins", "why", kind}
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)} in a rule")
    common = {"pins": tuple(pins), "kind": kind, "why": why.strip()}

    if kind == "connected":
        if value is not True:
            raise ForgeError(f"{where}: write connected = true")
        return Rule(**common)
    if kind == "tied":
        if not isinstance(value, str) or not value:
            raise ForgeError(f'{where}: write tied = "PIN"')
        return Rule(**common, to=value)
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("to"), str)
        or not value["to"]
    ):
        raise ForgeError(f'{where}: {kind} needs to = "PIN", a pin of this part')
    if kind == "pull":
        if set(value) != {"to"}:
            raise ForgeError(f'{where}: write pull = {{ to = "PIN" }}')
        return Rule(**common, to=value["to"])
    min_uf = value.get("min_uf")
    if not {"to", "min_uf"} <= set(value) <= {"to", "min_uf", "near"} or isinstance(
        min_uf, bool
    ):
        raise ForgeError(f'{where}: write cap = {{ min_uf = N, to = "PIN" }}')
    if not isinstance(min_uf, (int, float)) or min_uf <= 0:
        raise ForgeError(f"{where}: cap min_uf must be a number above 0")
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
    return Rule(**common, to=value["to"], min_uf=float(min_uf), near=tuple(near))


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
