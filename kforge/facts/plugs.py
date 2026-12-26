"""Plug facts: the room a connector's mated plug takes up.

A board's STEP has each receptacle and never the plug in it. A printed case
for dyad.ink passed every clearance check against `kforge board step`'s
parts, then had no room for the antenna's U.FL plug on the module or the
cell's plug in its socket. `kforge board step` adds each fitted part's
plug from its fact, as a solid of its own beside the parts.

One file per part, kforge/facts/plugs/<MAKER>__<MPN>.toml, named as
kforge.facts.identity says. A plug that turns on its post, like a U.FL,
sweeps a cylinder about it:

    manufacturer = "..."      # as the datasheet names the maker
    mpn = "..."
    lcsc = "C..."             # optional, as are digikey and mouser
    footprint = "..."         # the footprint axis_mm is measured in
    kind = "turns"
    axis_mm = [6.0, -7.14]    # the post, from the body's centre
    reach_mm = 4.0            # how far the plug reaches from the post
    base_mm = 0.8             # optional: where it starts above the face
    height_mm = 3.3           # its top above the face
    source = "<maker> <part> datasheet, p.<n>, <which drawing>"
    verified_on = "<date>"

A plug that goes in one way, like a side-entry wire-to-board plug, takes a
box out of one side of the receptacle's body:

    kind = "fixed"
    side = "-y"               # the side it comes out of: +x, -x, +y or -y
    length_mm = 4.0           # how far past that side
    width_mm = 5.0            # across, centred on the body
    height_mm = 3.0

Positions are in the footprint's own frame, as KiCad draws it at 0 degrees
on the front: x to the right, y down, from the centre of the part's body in
the STEP. Heights are from the face the part is mounted on, as body facts
are. A board repo's own facts in kforge.facts/plugs/ win over the shipped
ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kforge import ForgeError
from kforge.config import read_toml
from kforge.facts.identity import (
    IDENTITY_KEYS,
    FactIndex,
    Makers,
    PartId,
    load_index,
    load_makers,
    read_part_id,
)

_COMMON = IDENTITY_KEYS | {
    "footprint", "kind", "base_mm", "height_mm", "source", "verified_on",
}  # fmt: skip
_KINDS = {
    "turns": _COMMON | {"axis_mm", "reach_mm"},
    "fixed": _COMMON | {"side", "length_mm", "width_mm"},
}
SIDES = ("+x", "-x", "+y", "-y")


@dataclass(frozen=True)
class PlugFact:
    ident: PartId
    footprint: str
    kind: str  # "turns" | "fixed"
    base_mm: float
    height_mm: float
    source: str
    verified_on: str
    # kind "turns"
    axis_mm: tuple[float, float] = (0.0, 0.0)
    reach_mm: float = 0.0
    # kind "fixed"
    side: str = ""
    length_mm: float = 0.0
    width_mm: float = 0.0
    path: Path | None = None


def _length(data: dict, key: str, where: str, default: float | None = None) -> float:
    value = data.get(key, default)
    if value is None:
        raise ForgeError(f"{where}: needs {key}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ForgeError(f"{where}: {key} must be a length in mm, 0 or more")
    return float(value)


def _size(data: dict, key: str, where: str) -> float:
    value = _length(data, key, where)
    if value == 0:
        raise ForgeError(f"{where}: {key} must be more than 0")
    return value


def read_plug_fact(path: Path, makers: Makers | None = None) -> PlugFact:
    where = str(path)
    data = read_toml(path)
    kind = data.get("kind")
    if kind not in _KINDS:
        raise ForgeError(f'{where}: kind must be "turns" or "fixed"')
    unknown = set(data) - _KINDS[kind]
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)}")
    ident = read_part_id(data, path, makers or load_makers(), "plug")
    for key in ("footprint", "source", "verified_on"):
        if not str(data.get(key, "")).strip():
            raise ForgeError(
                f"{where}: needs {key}"
                + (
                    ": the datasheet and the page the plug's size is on"
                    if key == "source"
                    else ""
                )
            )
    base = _length(data, "base_mm", where, 0.0)
    height = _size(data, "height_mm", where)
    if height <= base:
        raise ForgeError(f"{where}: height_mm must be above base_mm")
    common: dict[str, Any] = {
        "ident": ident,
        "footprint": str(data["footprint"]).strip(),
        "kind": kind,
        "base_mm": base,
        "height_mm": height,
        "source": str(data["source"]).strip(),
        "verified_on": str(data["verified_on"]),
        "path": path,
    }
    if kind == "turns":
        axis = data.get("axis_mm", [0.0, 0.0])
        if (
            not isinstance(axis, list)
            or len(axis) != 2
            or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in axis
            )
        ):
            raise ForgeError(f"{where}: axis_mm must be [x, y] in mm")
        return PlugFact(
            **common,
            axis_mm=(float(axis[0]), float(axis[1])),
            reach_mm=_size(data, "reach_mm", where),
        )
    side = data.get("side")
    if side not in SIDES:
        raise ForgeError(f"{where}: side must be one of {', '.join(SIDES)}")
    return PlugFact(
        **common,
        side=side,
        length_mm=_size(data, "length_mm", where),
        width_mm=_size(data, "width_mm", where),
    )


def load_plugs(repo: Path | None = None) -> FactIndex[PlugFact]:
    """Every plug fact kforge ships, overlaid with the repo's own, by
    manufacturer and MPN. FactIndex.find() finds a board part's."""
    return load_index("plug", "plugs", read_plug_fact, repo)
