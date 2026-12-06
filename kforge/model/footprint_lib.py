"""Standalone .kicad_mod footprint LIBRARY files (a .pretty/ directory's
contents) - distinct from a placed footprint instance on a board
(kforge.model.from_pcb). Modern files root on (footprint ...); anything
pre-KiCad-6 roots on (module ...) instead, with the same child node
shapes underneath (fp_line, pad, model, ...) - so a single tree walk
handles both, and legacy_format is a separate flag rather than a reason
to skip the rest of the checks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.config import COPIES
from kforge.model.from_pcb import _arc_extremes
from kforge.sexpr import Node, parse

_ROOTS = ("footprint", "module")
_COURTYARD_LAYERS = {"F.CrtYd", "B.CrtYd"}

# .history/: editor/backup snapshots. -bak, .autosave: manual/editor
# backups. Mirrors kforge.cli.discover.EXCLUDE.
EXCLUDE = (".history", "-bak", ".autosave", *COPIES)


@dataclass
class LibraryFootprint:
    path: Path
    name: str
    legacy_format: bool
    model_paths: tuple[str, ...]
    has_courtyard: bool
    # The courtyard's extent and each pad's box, footprint coordinates:
    # (x0, y0, x1, y1). None when there is no courtyard.
    courtyard_box: tuple[float, float, float, float] | None = None
    pad_boxes: tuple[tuple[str, tuple[float, float, float, float]], ...] = ()


def _layers(node: Node) -> set[str]:
    """Every (layer ...) atom anywhere under node - graphic items store
    their layer differently across item types and format versions, so a
    single recursive collector is more robust than enumerating each
    fp_line/fp_poly/gr_* shape by name."""
    found = set()
    layer = node.first("layer")
    if layer is not None and layer.atoms():
        found.add(layer.atom())
    for child in node.items:
        if isinstance(child, Node):
            found |= _layers(child)
    return found


def _xy(node: Node, head: str):
    c = node.first(head)
    if c is None or len(c.atoms()) < 2:
        return None
    return float(c.atom(0)), float(c.atom(1))


def _points(node: Node) -> list[tuple[float, float]]:
    """The points a courtyard graphic reaches: ends, corners, polygon
    vertices, a circle's box, and an arc's furthest points, which its
    start, mid and end alone can miss."""
    if node.head == "fp_circle":
        c, e = _xy(node, "center"), _xy(node, "end")
        if not (c and e):
            return []
        r = math.hypot(e[0] - c[0], e[1] - c[1])
        return [(c[0] - r, c[1] - r), (c[0] + r, c[1] + r)]
    out = [p for p in (_xy(node, h) for h in ("start", "end", "mid")) if p]
    if node.head == "fp_arc":
        out += _arc_extremes(node)
    pts = node.first("pts")
    if pts is not None:
        out += [(float(xy.atom(0)), float(xy.atom(1))) for xy in pts.all("xy")]
    return out


def _courtyard_box(root: Node):
    pts = []
    for node in root.items:
        if not isinstance(node, Node) or not node.head.startswith("fp_"):
            continue
        layer = node.first("layer")
        if layer is not None and layer.atoms() and layer.atom() in _COURTYARD_LAYERS:
            pts += _points(node)
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _pad_boxes(root: Node):
    """Each pad's box: its size, turned by its own angle (a quarter turn
    swaps the sides; any other turn takes the box round the rotated pad)."""
    out = []
    for pad in root.all("pad"):
        atoms = pad.atoms()
        if len(atoms) > 1 and atoms[1] == "np_thru_hole":
            continue  # a mechanical hole, no copper: not a pad the rule means
        at, size = pad.first("at"), pad.first("size")
        if at is None or size is None:
            continue
        x, y = float(at.atom(0)), float(at.atom(1))
        sx, sy = float(size.atom(0)), float(size.atom(1))
        t = math.radians(float(at.atom(2))) if len(at.atoms()) > 2 else 0.0
        hw = (abs(sx * math.cos(t)) + abs(sy * math.sin(t))) / 2
        hh = (abs(sx * math.sin(t)) + abs(sy * math.cos(t))) / 2
        out.append(
            (pad.atom() if pad.atoms() else "", (x - hw, y - hh, x + hw, y + hh))
        )
    return tuple(out)


def load_footprint(path: Path) -> LibraryFootprint:
    root = parse(path.read_text())
    if root.head not in _ROOTS:
        raise ForgeError(f"{path}: not a footprint file (root is {root.head!r})")

    model_paths = tuple(m.atom() for m in root.all("model"))
    has_courtyard = bool(_layers(root) & _COURTYARD_LAYERS)

    return LibraryFootprint(
        path=path,
        name=root.atom(),
        legacy_format=root.head == "module",
        model_paths=model_paths,
        has_courtyard=has_courtyard,
        courtyard_box=_courtyard_box(root),
        pad_boxes=_pad_boxes(root),
    )


def find_footprint_libraries(repo: Path) -> list[Path]:
    return sorted(
        p
        for p in repo.rglob("*.pretty/*.kicad_mod")
        if not any(x in str(p) for x in EXCLUDE)
    )
