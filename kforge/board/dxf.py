"""The few DXF entities a board outline needs: LINE, ARC and CIRCLE.

A mechanical model exports its board outline and keep-outs as a DXF, one
layer per purpose. This reads only the ENTITIES section and only those three
entity types, and refuses anything else rather than drawing it wrong: a
SPLINE or a polyline silently dropped would be a missing edge. Pure text;
no ezdxf, no pcbnew.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError

# Group codes per entity: layer, then the numbers each one needs.
_LAYER = "8"
_FIELDS = {
    "LINE": ("10", "20", "11", "21"),
    "ARC": ("10", "20", "40", "50", "51"),
    "CIRCLE": ("10", "20", "40"),
}


@dataclass(frozen=True)
class DxfEntity:
    """One entity in the drawing's own frame: mm, y up."""

    kind: str  # "line" | "arc" | "circle"
    layer: str
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 0.0
    cx: float = 0.0
    cy: float = 0.0
    r: float = 0.0
    start_deg: float = 0.0  # arcs run counter-clockwise from start to end
    end_deg: float = 0.0


def _pairs(text: str) -> list[tuple[str, str]]:
    lines = text.splitlines()
    if len(lines) % 2:
        lines = lines[:-1]
    return [(lines[i].strip(), lines[i + 1].strip()) for i in range(0, len(lines), 2)]


def _entities_section(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    for i, (code, value) in enumerate(pairs):
        if (
            code == "2"
            and value == "ENTITIES"
            and i
            and pairs[i - 1] == ("0", "SECTION")
        ):
            end = next(
                (j for j in range(i + 1, len(pairs)) if pairs[j] == ("0", "ENDSEC")),
                len(pairs),
            )
            return pairs[i + 1 : end]
    raise ForgeError("DXF has no ENTITIES section")


# $INSUNITS values and what one drawing unit is in mm. A DXF with no
# $INSUNITS at all says nothing, and is read as millimetres: that is what
# kforge asks for and what a bare ENTITIES-only export is. One that names a
# unit is believed: inches are scaled, and anything else is refused by name
# rather than drawn at the wrong size.
_UNIT_MM = {"4": 1.0, "1": 25.4}
_UNIT_NAMES = {
    "0": "no unit",
    "2": "feet",
    "3": "miles",
    "5": "centimetres",
    "6": "metres",
    "8": "microinches",
    "9": "mils",
    "10": "yards",
    "13": "microns",
    "14": "decimetres",
}
# The group codes that are lengths, per entity: scaled with the unit.
_LENGTHS = {"10", "20", "11", "21", "40"}


def _unit_scale(pairs: list[tuple[str, str]], path: Path) -> float:
    for i, pair in enumerate(pairs[:-1]):
        if pair == ("9", "$INSUNITS"):
            unit = pairs[i + 1][1]
            if unit in _UNIT_MM:
                return _UNIT_MM[unit]
            name = _UNIT_NAMES.get(unit, f"unit code {unit}")
            raise ForgeError(
                f"{path.name} is drawn in {name} ($INSUNITS {unit}); export it "
                "in millimetres or inches"
            )
    return 1.0


def _entity(kind: str, groups: dict[str, str], path: Path, scale: float) -> DxfEntity:
    need = _FIELDS[kind]
    missing = [c for c in (_LAYER, *need) if c not in groups]
    if missing:
        raise ForgeError(f"{path.name}: {kind} is missing group codes {missing}")
    # An extrusion direction other than straight up puts the entity in a
    # turned frame; (0, 0, -1), the common one, mirrors its x. Not drawn
    # wrong: refused.
    normal = tuple(
        float(groups.get(c, d)) for c, d in (("210", 0), ("220", 0), ("230", 1))
    )
    if max(abs(normal[0]), abs(normal[1]), abs(normal[2] - 1.0)) > 1e-9:
        raise ForgeError(
            f"{path.name}: a {kind} on layer {groups[_LAYER]} has extrusion "
            f"direction {normal}, so it is not drawn in the plane as read. "
            "Flatten the drawing before exporting"
        )
    v = {c: float(groups[c]) * (scale if c in _LENGTHS else 1.0) for c in need}
    layer = groups[_LAYER]
    if kind == "LINE":
        return DxfEntity("line", layer, x1=v["10"], y1=v["20"], x2=v["11"], y2=v["21"])
    if kind == "ARC":
        return DxfEntity(
            "arc",
            layer,
            cx=v["10"],
            cy=v["20"],
            r=v["40"],
            start_deg=v["50"],
            end_deg=v["51"],
        )
    return DxfEntity("circle", layer, cx=v["10"], cy=v["20"], r=v["40"])


def read_dxf(path: Path) -> list[DxfEntity]:
    """Every LINE, ARC and CIRCLE in the ENTITIES section, in file order,
    in millimetres whatever unit the file declares."""
    path = Path(path)
    everything = _pairs(path.read_text(errors="replace"))
    scale = _unit_scale(everything, path)
    pairs = _entities_section(everything)
    out: list[DxfEntity] = []
    kind: str | None = None
    groups: dict[str, str] = {}
    for code, value in [*pairs, ("0", "EOF")]:
        if code != "0":
            if kind is not None:
                groups.setdefault(code, value)
            continue
        if kind is not None:
            out.append(_entity(kind, groups, path, scale))
        if value == "EOF":
            break
        if value not in _FIELDS:
            raise ForgeError(
                f"{path.name}: {value} entity; only LINE, ARC and CIRCLE are read, "
                "so export the outline as those"
            )
        kind, groups = value, {}
    return out
