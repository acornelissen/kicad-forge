"""Basic parts that could stand in for a board's Extended passives.

JLCPCB charges a loading fee for each unique Extended part on a board, and
none for a Basic one. A board went to quote with a 27 ohm and a 1.8 kohm
resistor as Extended parts where Basic 22 ohm and 2.2 kohm ones would have
done. For each Extended chip resistor or ceramic capacitor this finds the
Basic part of the same package and value, or else the nearest Basic value
below and above it. Whether the circuit tolerates the change is the
designer's call: this only lists the choices.

A capacitor's alternative is rated for at least the original's voltage; its
dielectric is shown, not matched. Values come from the catalogue's own
attributes, never from its free-text description.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

# The catalogue's category for each kind of part, and the attribute that
# holds its value.
KINDS = {
    "Chip Resistor - Surface Mount": "Resistance",
    "Multilayer Ceramic Capacitors MLCC - SMD/SMT": "Capacitance",
}

_PREFIX = {
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "": 1.0,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
}
_QUANTITY = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([pnuµμmkKMG]?)")


def quantity(text: str | None) -> float | None:
    """A catalogue value such as "27Ω", "1.8kΩ", "100nF" or "50V", in
    base units; None when it is not one."""
    m = _QUANTITY.match(text or "")
    if not m:
        return None
    return float(m.group(1)) * _PREFIX[m.group(2)]


def attribute(hit: dict, name: str) -> str | None:
    for a in hit.get("attributes") or []:
        if a.get("attribute_name_en") == name:
            return a.get("attribute_value_name")
    return None


def value_of(hit: dict) -> float | None:
    """A resistor's or capacitor's value; None for any other part."""
    name = KINDS.get(hit.get("componentTypeEn", ""))
    return quantity(attribute(hit, name)) if name else None


def rating(hit: dict) -> str:
    """A capacitor's voltage and dielectric, as " 50V X7R"; "" otherwise."""
    if KINDS.get(hit.get("componentTypeEn", "")) != "Capacitance":
        return ""
    volts = attribute(hit, "Voltage Rating") or "?"
    return f" {volts} {attribute(hit, 'Temperature Coefficient') or ''}".rstrip()


def is_extended_passive(hit: dict) -> bool:
    return hit.get("componentLibraryType") == "expand" and value_of(hit) is not None


@dataclass(frozen=True)
class Alternative:
    hit: dict
    value: float
    change: float  # the value's change, as a fraction of the original


def alternatives(part: dict, basics: list[dict]) -> list[Alternative]:
    """The Basic parts that could replace `part`: those of its value, or
    else the nearest value below and the nearest above. Same category and
    package; a capacitor's at least its voltage. One part per value, the
    one with most stock."""
    value = value_of(part)
    if value is None:
        return []
    kind, package = part.get("componentTypeEn"), part.get("componentSpecificationEn")
    volts = quantity(attribute(part, "Voltage Rating"))
    best: dict[float, dict] = {}
    for b in basics:
        v = value_of(b)
        if (
            v is None
            or b.get("componentTypeEn") != kind
            or b.get("componentSpecificationEn") != package
            or b.get("componentLibraryType") != "base"
        ):
            continue
        if volts is not None:
            rated = quantity(attribute(b, "Voltage Rating"))
            if rated is None or rated < volts:
                continue
        held = best.get(v)
        if held is None or b.get("stockCount", 0) > held.get("stockCount", 0):
            best[v] = b

    def alt(v: float) -> Alternative:
        change = 0.0 if value == 0 else (v - value) / value
        return Alternative(best[v], v, change)

    same = [v for v in best if math.isclose(v, value, rel_tol=1e-6, abs_tol=1e-15)]
    if same:
        return [alt(same[0])]
    below = [v for v in best if v < value]
    above = [v for v in best if v > value]
    return [
        alt(v)
        for v in (max(below, default=None), min(above, default=None))
        if v is not None
    ]
