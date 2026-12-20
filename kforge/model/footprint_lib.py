"""Standalone .kicad_mod footprint LIBRARY files (a .pretty/ directory's
contents) - distinct from a placed footprint instance on a board
(kforge.model.from_pcb). KiCad 6 to 10 files root on (footprint ...);
anything pre-KiCad-6 roots on (module ...) instead, with the same child
node shapes underneath (fp_line, pad, model, ...) - so a single tree walk
handles both, and legacy_format is a separate flag rather than a reason
to skip the rest of the checks. KiCad 11 saves the (footprint ...) inside
a (kicad_footprint_lib (version ...) (generator ...) ...) that carries the
file's version; it still reads the bare form, which its own stock library
ships in, and KiCad 10 reads only the bare form.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.config import COPIES
from kforge.model.from_pcb import _arc_extremes
from kforge.sexpr import Node, parse_file

_ROOTS = ("footprint", "module")
_CONTAINER = "kicad_footprint_lib"  # KiCad 11's wrapper round the footprint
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
    # The courtyard's closed outlines (_courtyard_outlines), or None when
    # its lines close none and only the box can be tested.
    courtyard_outlines: list | None = None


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


def _courtyard_outlines(root: Node):
    """Each closed shape the courtyard draws: a polygon as its corners, or a
    circle as ((cx, cy), r). Lines are chained end to end into polygons,
    per layer.

    None when there is no such shape to test a pad against: an arc, a
    polygon with arcs in it, or lines that do not close into outlines (an
    end met by no other line, or by more than one). The caller falls back
    to the courtyard's bounding box then. Text on a courtyard layer is not
    a shape and is skipped.
    """
    shapes: list = []
    lines: dict[str, list] = {}
    for node in root.items:
        if not isinstance(node, Node) or not node.head.startswith("fp_"):
            continue
        layer = node.first("layer")
        if layer is None or not layer.atoms() or layer.atom() not in _COURTYARD_LAYERS:
            continue
        if node.head == "fp_line":
            a, b = _xy(node, "start"), _xy(node, "end")
            if a and b and a != b:
                lines.setdefault(layer.atom(), []).append((a, b))
        elif node.head == "fp_rect":
            a, b = _xy(node, "start"), _xy(node, "end")
            if not (a and b):
                return None
            shapes.append([a, (b[0], a[1]), b, (a[0], b[1])])
        elif node.head == "fp_circle":
            c, e = _xy(node, "center"), _xy(node, "end")
            if not (c and e):
                return None
            shapes.append((c, math.hypot(e[0] - c[0], e[1] - c[1])))
        elif node.head == "fp_poly":
            pts = node.first("pts")
            if pts is None or pts.first("arc") is not None:
                return None
            shapes.append([(float(p.atom(0)), float(p.atom(1))) for p in pts.all("xy")])
        elif node.head in ("fp_text", "fp_text_box"):
            continue  # not a shape: it bounds nothing
        else:
            return None  # an arc or curve: kforge does not chain curves
    for segs in lines.values():
        loops = _chain(segs)
        if loops is None:
            return None
        shapes += loops
    return shapes


_CHAIN_EPS = 0.001  # mm: segment ends this close are one point


def _chain(segs):
    """The closed polygons segs form end to end, or None when an end is met
    by no other segment or by more than one. Ends within _CHAIN_EPS of each
    other, by distance, are one point."""
    points: list[tuple[float, float]] = []

    def key(p):
        for i, q in enumerate(points):
            if math.hypot(p[0] - q[0], p[1] - q[1]) <= _CHAIN_EPS:
                return i
        points.append(p)
        return len(points) - 1

    ends_of = [(key(a), key(b)) for a, b in segs]
    ends: dict[int, list[int]] = {}
    for i, (ka, kb) in enumerate(ends_of):
        ends.setdefault(ka, []).append(i)
        ends.setdefault(kb, []).append(i)
    if any(len(v) != 2 for v in ends.values()):
        return None
    loops, used = [], set()
    for first in range(len(segs)):
        if first in used:
            continue
        poly, i, at = [], first, ends_of[first][0]
        while i not in used:
            used.add(i)
            ka, kb = ends_of[i]
            poly.append(points[at])
            at = kb if ka == at else ka
            i = next(j for j in ends[at] if j != i)
        loops.append(poly)
    return loops


def _crosses(a, b, box) -> bool:
    """Whether segment a-b passes through the open box (x0, y0, x1, y1);
    running along its edge does not count (Liang-Barsky clipping)."""
    x0, y0, x1, y1 = box
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if p == 0:
            if q < 0:
                return False
        elif p < 0:
            t0 = max(t0, q / p)
        else:
            t1 = min(t1, q / p)
    if t0 >= t1:
        return False
    t = (t0 + t1) / 2
    return x0 < a[0] + dx * t < x1 and y0 < a[1] + dy * t < y1


def _inside(p, poly) -> bool:
    """Whether point p is inside polygon poly (even-odd ray cast)."""
    x, y = p
    inside = False
    for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def pad_covered(pad, box, outlines, tol: float = 0.005) -> bool:
    """Whether a pad's box lies inside the courtyard, `tol` mm allowed.

    With outlines (_courtyard_outlines), the pad must lie wholly inside one
    of them: no outline edge may pass through it, and its centre must be
    inside. Without (None: no closed outline to test), it is tested against
    the courtyard's bounding box `box`, which passes a pad a notched
    outline cuts through.
    """
    if outlines is None:
        return (
            pad[0] >= box[0] - tol and pad[1] >= box[1] - tol
            and pad[2] <= box[2] + tol and pad[3] <= box[3] + tol
        )  # fmt: skip
    cx, cy = (pad[0] + pad[2]) / 2, (pad[1] + pad[3]) / 2
    inner = (
        min(pad[0] + tol, cx), min(pad[1] + tol, cy),
        max(pad[2] - tol, cx), max(pad[3] - tol, cy),
    )  # fmt: skip
    corners = [
        (inner[0], inner[1]),
        (inner[2], inner[1]),
        (inner[2], inner[3]),
        (inner[0], inner[3]),
    ]
    for shape in outlines:
        if isinstance(shape, tuple):  # a circle
            (ox, oy), r = shape
            if all(math.hypot(x - ox, y - oy) <= r for x, y in corners):
                return True
        elif _inside((cx, cy), shape) and not any(
            _crosses(a, b, inner) for a, b in zip(shape, shape[1:] + shape[:1])
        ):
            return True
    return False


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


def footprint_node(root: Node, where: object = "footprint file") -> Node:
    """The (footprint ...) or (module ...) node of a parsed .kicad_mod,
    bare or inside KiCad 11's (kicad_footprint_lib ...)."""
    if root.head == _CONTAINER:
        inner = [n for n in root.items if isinstance(n, Node) and n.head in _ROOTS]
        if len(inner) != 1:
            raise ForgeError(
                f"{where}: a {_CONTAINER} holding {len(inner)} footprints; "
                "kforge reads one footprint to a file"
            )
        return inner[0]
    if root.head not in _ROOTS:
        raise ForgeError(f"{where}: not a footprint file (root is {root.head!r})")
    return root


def load_footprint(path: Path) -> LibraryFootprint:
    root = footprint_node(parse_file(path), path)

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
        courtyard_outlines=_courtyard_outlines(root),
    )


def own_exclusions(path: Path) -> tuple[bool, bool]:
    """What a library footprint says of itself: (out of the BOM, out of the
    position files), as KiCad reads its (attr ...). A test pad or a net tie
    excludes itself. A file from before KiCad 6 says (attr virtual) for
    both, which KiCad still reads that way."""
    attr = footprint_node(parse_file(path), path).first("attr")
    words = set(attr.atoms()) if attr is not None else set()
    virtual = "virtual" in words
    return (
        virtual or "exclude_from_bom" in words,
        virtual or "exclude_from_pos_files" in words,
    )


def find_footprint_libraries(repo: Path) -> list[Path]:
    return sorted(
        p
        for p in repo.rglob("*.pretty/*.kicad_mod")
        if not any(x in str(p) for x in EXCLUDE)
    )
