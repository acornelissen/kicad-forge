"""Body facts: how far a part's body reaches above and below the board.

`kforge board step` measures each part's body in the STEP it exports and
refuses when the model disagrees with its fact. A model can be right in
size and still sit at the wrong height: dyad.ink main's mid-mount USB-C
receptacle came out 0.7 mm deeper than its drawing, under the panel it
had to clear, and nothing checked it.

One file per part, kforge/facts/bodies/<MAKER>__<MPN>.toml, named as
kforge.facts.identity says:

    manufacturer = "..."      # as the datasheet names the maker
    mpn = "..."
    lcsc = "C..."             # optional, as are digikey and mouser
    height_above_mm = 2.4     # the body's top above the face it is mounted on
    height_below_mm = 0.8     # optional: how far it reaches into or past it
    source = "<maker> <part> datasheet, p.<n>, <which drawing>"
    verified_on = "<date>"

Heights are from the face the part is mounted on, so a part on the back
reads the same as on the front. height_below_mm defaults to 0: a surface
part's body does not go into the board. A board repo's own facts in
kforge.facts/bodies/ win over the shipped ones.

A part that sits down into the board, a mid-mount receptacle, needs a
cut-out, and its drawing dimensions more than the notch: dyad.ink Rev B's
USB-C wanted reliefs for its shell's side bumps and at the inner corners,
and a plain notch passed every gate (PCB-CUTOUT). The fact can say so:

    cutout_frame = ["A1", "B1"]   # two pads, by number
    cutout_land = { span_mm = 6.4, pads_mm = [[0.6, 1.0], [0.6, 1.0]] }
    [[cutout]]
    what = "notch"
    rect = [0.0, 1.2, 10.2, 4.95]  # centre u, v and size along u, v
    [[cutout]]
    what = "side relief"
    circle = [5.4, 0.0, 0.65]      # centre u, v and diameter

The shapes are a union, in mm, in the frame of the two pads: the origin is
midway between their centres and u runs from the first to the second; v is
at right angles, positive the way KiCad's y runs when u points along its x.
A footprint from any library whose pads are numbered as the datasheet
numbers them places the cut-out the same.

A pad's centre moves when its land is trimmed: dyad.ink's USB-C signal
pads, cut back 0.10 mm to stand off the notch for JLCPCB's ordinary
process, would have moved the whole cut-out with them. So the fact is
bound to the land it was measured on: cutout_land gives the frame pads'
spacing and each one's size along u and v, and PCB-CUTOUT refuses a
footprint whose frame pads differ. Such a board needs a fact of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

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

_KEYS = IDENTITY_KEYS | {
    "height_above_mm",
    "height_below_mm",
    "source",
    "verified_on",
    "cutout_frame",
    "cutout_land",
    "cutout",
}


@dataclass(frozen=True)
class CutoutShape:
    """One rect or circle of a part's required board cut-out, in the frame
    of its body fact's two pads: a rect's centre and size along u and v, a
    circle's centre and diameter (size_v_mm = size_u_mm)."""

    what: str
    kind: str  # "rect" | "circle"
    u_mm: float
    v_mm: float
    size_u_mm: float
    size_v_mm: float


@dataclass(frozen=True)
class BodyFact:
    ident: PartId
    height_above_mm: float
    height_below_mm: float
    source: str
    verified_on: str
    path: Path | None = None
    cutout_frame: tuple[str, str] | None = None
    cutout: tuple[CutoutShape, ...] = ()
    # The land the cut-out was measured on: the frame pads' centre spacing
    # and each pad's size along u and v.
    cutout_span_mm: float = 0.0
    cutout_pads_mm: tuple[tuple[float, float], tuple[float, float]] | None = None


def _height(data: dict, key: str, where: str, default: float | None = None) -> float:
    value = data.get(key, default)
    if value is None:
        raise ForgeError(f"{where}: needs {key}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ForgeError(f"{where}: {key} must be a length in mm, 0 or more")
    return float(value)


def read_body_fact(path: Path, makers: Makers | None = None) -> BodyFact:
    where = str(path)
    data = read_toml(path)
    unknown = set(data) - _KEYS
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)}")
    ident = read_part_id(data, path, makers or load_makers(), "body")
    for key in ("source", "verified_on"):
        if not str(data.get(key, "")).strip():
            raise ForgeError(
                f"{where}: needs {key}"
                + (
                    ": the datasheet and the page the height is on"
                    if key == "source"
                    else ""
                )
            )
    above = _height(data, "height_above_mm", where)
    if above == 0:
        raise ForgeError(f"{where}: height_above_mm must be more than 0")
    frame, shapes = _cutout(data, where)
    span, pads = _cutout_land(data, where) if frame else (0.0, None)
    return BodyFact(
        ident=ident,
        height_above_mm=above,
        height_below_mm=_height(data, "height_below_mm", where, 0.0),
        source=str(data["source"]).strip(),
        verified_on=str(data["verified_on"]),
        path=path,
        cutout_frame=frame,
        cutout=shapes,
        cutout_span_mm=span,
        cutout_pads_mm=pads,
    )


def _cutout_land(
    data: dict, where: str
) -> tuple[float, tuple[tuple[float, float], tuple[float, float]]]:
    land = data.get("cutout_land")
    usage = (
        "cutout_land = { span_mm = <centre to centre>, pads_mm = "
        "[[<along u>, <along v>], [<along u>, <along v>]] }, the frame pads as "
        "measured"
    )
    if not isinstance(land, dict) or set(land) != {"span_mm", "pads_mm"}:
        raise ForgeError(f"{where}: cutout_frame needs {usage}")
    span, pads = land["span_mm"], land["pads_mm"]

    def length(x) -> bool:
        return not isinstance(x, bool) and isinstance(x, (int, float)) and x > 0

    if (
        not length(span)
        or not isinstance(pads, list)
        or len(pads) != 2
        or not all(
            isinstance(p, list) and len(p) == 2 and all(map(length, p)) for p in pads
        )
    ):
        raise ForgeError(f"{where}: {usage}")
    a, b = ((float(p[0]), float(p[1])) for p in pads)
    return float(span), (a, b)


def _cutout(
    data: dict, where: str
) -> tuple[tuple[str, str] | None, tuple[CutoutShape, ...]]:
    frame, entries = data.get("cutout_frame"), data.get("cutout")
    if frame is None and entries is None:
        return None, ()
    if (
        not isinstance(frame, list)
        or len(frame) != 2
        or not all(isinstance(n, str) and n.strip() for n in frame)
        or frame[0] == frame[1]
    ):
        raise ForgeError(
            f"{where}: cutout_frame must name two different pads, as "
            'cutout_frame = ["A1", "B1"]'
        )
    if not isinstance(entries, list) or not entries:
        raise ForgeError(f"{where}: cutout_frame needs at least one [[cutout]]")
    shapes = []
    for i, entry in enumerate(entries, start=1):
        at = f"{where}: cutout {i}"
        if not isinstance(entry, dict):
            raise ForgeError(f"{at}: must be a [[cutout]] table")
        unknown = set(entry) - {"what", "rect", "circle"}
        if unknown:
            raise ForgeError(f"{at}: unknown key(s) {sorted(unknown)}")
        kinds = [k for k in ("rect", "circle") if k in entry]
        if len(kinds) != 1:
            raise ForgeError(f"{at}: needs one of rect or circle")
        kind = kinds[0]
        values = entry[kind]
        size = 4 if kind == "rect" else 3
        if (
            not isinstance(values, list)
            or len(values) != size
            or any(
                isinstance(x, bool) or not isinstance(x, (int, float)) for x in values
            )
        ):
            shape = "[u, v, size_u, size_v]" if kind == "rect" else "[u, v, diameter]"
            raise ForgeError(f"{at}: {kind} must be {size} numbers in mm, {shape}")
        u, v, a = (float(x) for x in values[:3])
        b = float(values[3]) if kind == "rect" else a
        if a <= 0 or b <= 0:
            raise ForgeError(f"{at}: its size must be more than 0")
        shapes.append(
            CutoutShape(str(entry.get("what", kind)).strip() or kind, kind, u, v, a, b)
        )
    return (frame[0].strip(), frame[1].strip()), tuple(shapes)


def load_bodies(repo: Path | None = None) -> FactIndex[BodyFact]:
    """Every body fact kforge ships, overlaid with the repo's own, by
    manufacturer and MPN. FactIndex.find() finds a board part's."""
    return load_index("body", "bodies", read_body_fact, repo)
