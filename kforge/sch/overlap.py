"""Is a schematic sheet legible? Text boxes, symbol bodies and the frame.

Reads a .kicad_sch file on its own terms, so it checks any sheet, not just
one kforge drew. It answers two questions:

- `overlaps`: does any visible text overlap other text, or a symbol or sheet
  body? Do two bodies overlap each other?
- `outside_frame`: does anything spill past the drawing frame or into the
  title block?

Text extents are estimates from the font size, deliberately generous: a
character is taken as one font size wide, which is wider than KiCad's
stroke font draws even capitals. A box that is too big can only produce a
false alarm, never hide a real collision.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from kforge.sch.geometry import Box, to_sheet
from kforge.sch.symbols import _read
from kforge.sexpr import Node, parse

CHAR_W = 1.0  # times font size, per character
LINE_H = 1.25  # times font size
LOCAL_LABEL_RISE = 1.6  # times font size, wire to top of a local label

# Landscape paper, mm. KiCad draws its border 10 mm in from the edge.
PAPER = {
    "A5": (210.0, 148.0),
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A0": (1189.0, 841.0),
}
BORDER = 10.0
# The default title block, measured from the frame's bottom-right corner.
TITLE_BLOCK_W, TITLE_BLOCK_H = 112.0, 36.0


@dataclass(frozen=True)
class Item:
    what: str  # a human description, for the failure message
    box: Box
    owner: str  # the symbol or sheet it belongs to, or "" for free items


def _f(node: Node, i: int) -> float:
    return float(node.atom(i))


def _font(node: Node) -> float:
    eff = node.first("effects")
    font = eff.first("font") if eff is not None else None
    size = font.first("size") if font is not None else None
    return _f(size, 0) if size is not None else 1.27


def _justify(node: Node) -> set[str]:
    eff = node.first("effects")
    j = eff.first("justify") if eff is not None else None
    return set(j.atoms()) if j is not None else set()


def _hidden(node: Node) -> bool:
    h = node.first("hide")
    if h is not None and (not h.atoms() or h.atom() == "yes"):
        return True
    eff = node.first("effects")
    if eff is not None:
        h = eff.first("hide")
        if h is not None and (not h.atoms() or h.atom() == "yes"):
            return True
        if "hide" in eff.atoms():
            return True
    return False


def text_box(
    s: str, x: float, y: float, angle: int, size: float, justify: set[str]
) -> Box:
    """Box of a text item as KiCad places it: horizontal justification along
    the reading direction, vertical across it, centred unless told."""
    w = len(s) * size * CHAR_W
    h = size * LINE_H
    if "left" in justify:
        a0, a1 = 0.0, w
    elif "right" in justify:
        a0, a1 = -w, 0.0
    else:
        a0, a1 = -w / 2, w / 2
    if "bottom" in justify:
        c0, c1 = -h, 0.0
    elif "top" in justify:
        c0, c1 = 0.0, h
    else:
        c0, c1 = -h / 2, h / 2
    # Along/across axes in sheet coordinates (Y down). Vertical text reads
    # bottom to top, and its "above" is to the left.
    if angle % 180 == 0:
        return Box(x + a0, y + c0, x + a1, y + c1)
    return Box(x + c0, y - a1, x + c1, y - a0)


def label_box(kind: str, s: str, x: float, y: float, angle: int, size: float) -> Box:
    """A label's text, plus the flag outline for global and sheet labels.

    Local labels sit on the wire: text runs away from the anchor and sits
    above it, its glyphs reaching 1.5 font sizes above the wire (measured
    on a KiCad 10 PDF plot). Global and hierarchical labels are centred on
    the wire and carry a flag outline, measured at one font size either
    side and taken here as one font size at each end.
    """
    w = len(s) * size * CHAR_W
    if kind == "label":
        along0, along1 = 0.0, w
        across0, across1 = -size * LOCAL_LABEL_RISE, 0.0
    else:
        along0, along1 = 0.0, w + 2 * size
        across0, across1 = -size, size
    a = angle % 360
    if a == 0:
        return Box(x + along0, y + across0, x + along1, y + across1)
    if a == 180:
        return Box(x - along1, y + across0, x - along0, y + across1)
    if a == 90:
        return Box(x + across0, y - along1, x + across1, y - along0)
    return Box(x + across0, y + along0, x + across1, y + along1)


def _symbol_items(sym: Node, libs: dict[str, Node]) -> list[Item]:
    at = sym.first("at")
    x, y, angle = _f(at, 0), _f(at, 1), int(float(at.atom(2))) % 360
    mirror_node = sym.first("mirror")
    mirror = mirror_node.atom() if mirror_node is not None else None
    props = sym.properties()
    ref = props.get("Reference", "?")
    unit_node = sym.first("unit")
    unit = int(unit_node.atom()) if unit_node is not None else 1
    items = []
    lib = libs.get(sym.first("lib_id").atom())
    if lib is not None:
        pins, shapes, _ = _read(lib)
        boxes = shapes.get(0, []) + shapes.get(unit, [])
        for p in pins:
            if p.unit not in (0, unit):
                continue
            dx, dy = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[p.angle]
            boxes.append(
                Box.around([(p.x, p.y), (p.x + dx * p.length, p.y + dy * p.length)])
            )
        if boxes:
            lb = boxes[0]
            for b in boxes[1:]:
                lb = lb.union(b)
            corners = [
                to_sheet(cx, cy, x, y, angle, mirror)
                for cx in (lb.x0, lb.x1)
                for cy in (lb.y0, lb.y1)
            ]
            items.append(Item(f"body of {ref}", Box.around(corners), ref))
    for p in sym.all("property"):
        value = p.atom(1)
        if _hidden(p) or not value:
            continue
        pat = p.first("at")
        # KiCad turns a field's text with its symbol only a quarter at a
        # time: a symbol at 90 or 270 swaps horizontal and vertical text.
        fa = int(float(pat.atom(2))) % 180
        if angle in (90, 270):
            fa = 90 - fa
        box = text_box(value, _f(pat, 0), _f(pat, 1), fa, _font(p), _justify(p))
        items.append(Item(f"{p.atom(0)} {value!r} of {ref}", box, ref))
    return items


def _sheet_items(sheet: Node) -> list[Item]:
    at, size = sheet.first("at"), sheet.first("size")
    x, y = _f(at, 0), _f(at, 1)
    props = sheet.properties()
    name = props.get("Sheetname", "?")
    owner = f"sheet {name}"
    items = [
        Item(f"body of {owner}", Box(x, y, x + _f(size, 0), y + _f(size, 1)), owner)
    ]
    for p in sheet.all("property"):
        if _hidden(p):
            continue
        s = p.atom(1)
        if p.atom(0) == "Sheetfile":
            s = "File: " + s
        pat = p.first("at")
        box = text_box(
            s, _f(pat, 0), _f(pat, 1), int(float(pat.atom(2))), _font(p), _justify(p)
        )
        items.append(Item(f"{p.atom(0)} of {owner}", box, owner))
    for pin in sheet.all("pin"):
        pat = pin.first("at")
        px, py, pa = _f(pat, 0), _f(pat, 1), int(float(pat.atom(2)))
        # Sheet pin text sits inside the box, beside the pin's flag.
        size = _font(pin)
        inward = 0 if pa == 180 else 180
        box = label_box("hierarchical_label", pin.atom(0), px, py, inward, size)
        items.append(Item(f"sheet pin {pin.atom(0)} of {owner}", box, owner))
    return items


def sheet_items(path: Path) -> list[Item]:
    """Every visible text item and body on one sheet, in sheet coordinates."""
    root = parse(path.read_text())
    libs = {}
    lib_node = root.first("lib_symbols")
    if lib_node is not None:
        libs = {s.atom(): s for s in lib_node.all("symbol")}
    items: list[Item] = []
    for sym in root.all("symbol"):
        items += _symbol_items(sym, libs)
    for sheet in root.all("sheet"):
        items += _sheet_items(sheet)
    for kind in ("label", "global_label", "hierarchical_label"):
        for lab in root.all(kind):
            at = lab.first("at")
            box = label_box(
                kind,
                lab.atom(),
                _f(at, 0),
                _f(at, 1),
                int(float(at.atom(2))),
                _font(lab),
            )
            items.append(Item(f"{kind} {lab.atom()!r}", box, ""))
    for t in root.all("text"):
        at = t.first("at")
        lines = t.atom().split("\\n")
        size = _font(t)
        longest = max(lines, key=len)
        box = text_box(longest, _f(at, 0), _f(at, 1), 0, size, _justify(t))
        box = Box(box.x0, box.y0, box.x1, box.y0 + size * LINE_H * len(lines))
        items.append(Item(f"text {longest!r}", box, ""))
    return items


def _is_body(item: Item) -> bool:
    return item.what.startswith("body of ")


def overlaps(path: Path) -> list[str]:
    """Text on text, text on a body, or body on body. Empty means legible.

    The one designed exception: a sheet pin's name sits inside its own
    sheet's box.
    """
    items = sheet_items(path)
    found = []
    for i, a in enumerate(items):
        for b in items[i + 1 :]:
            if not a.box.overlaps(b.box):
                continue
            if _is_body(a) != _is_body(b):
                body, txt = (a, b) if _is_body(a) else (b, a)
                if txt.what.startswith("sheet pin") and txt.owner == body.owner:
                    continue
            found.append(f"{a.what} overlaps {b.what}")
    return found


def frame(path: Path) -> tuple[Box, Box]:
    """The drawing area inside the border, and the title block within it."""
    root = parse(path.read_text())
    paper = root.first("paper").atom()
    if paper not in PAPER:
        raise ValueError(f"{path.name}: paper {paper!r} is not one of {list(PAPER)}")
    w, h = PAPER[paper]
    inner = Box(BORDER, BORDER, w - BORDER, h - BORDER)
    title = Box(inner.x1 - TITLE_BLOCK_W, inner.y1 - TITLE_BLOCK_H, inner.x1, inner.y1)
    return inner, title


def outside_frame(path: Path) -> list[str]:
    """Anything drawn past the border or on top of the title block."""
    inner, title = frame(path)
    root = parse(path.read_text())
    boxes = [(i.what, i.box) for i in sheet_items(path)]
    for w in root.all("wire"):
        pts = [(_f(p, 0), _f(p, 1)) for p in w.first("pts").all("xy")]
        boxes.append((f"wire at {pts[0]}", Box.around(pts)))
    for nc in root.all("no_connect"):
        at = nc.first("at")
        boxes.append(
            (f"no-connect at {at.atoms()}", Box.around([(_f(at, 0), _f(at, 1))]))
        )
    found = []
    for what, b in boxes:
        if b.x0 < inner.x0 or b.y0 < inner.y0 or b.x1 > inner.x1 or b.y1 > inner.y1:
            found.append(f"{what} is outside the frame")
        elif b.overlaps(title):
            found.append(f"{what} is on the title block")
    return found
