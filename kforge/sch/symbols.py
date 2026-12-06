"""Library symbols: find them, flatten them, and embed them correctly.

A schematic carries its own copy of every symbol it uses in `lib_symbols`.
The copy must follow the SCH-SUBUNIT rule found on 2026-08-14: the parent is
`(symbol "Lib:Name")` and the sub-units stay `(symbol "Name_0_1")` with no
library prefix. Prefixing the sub-units makes the file fail to load; leaving
the parent bare loads cleanly and silently drops every pin.

KiCad's libraries also define many parts as `(extends "Parent")`, carrying
only their own properties. A schematic's cache never holds the short form:
the parent's drawing and pins are copied in under the child's name. That is
what `flatten` does.
"""

from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.config import env
from kforge.kicad import stock_library_dir
from kforge.sch.geometry import Box
from kforge.sexpr import Node, Quoted, parse

BUNDLED_SYMBOLS = Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols")

_SUB_UNIT = re.compile(r"^(?P<base>.+)_(?P<unit>\d+)_(?P<style>\d+)$")


def system_symbol_dir() -> Path:
    named = env("KICAD_SYMBOLS") or os.environ.get("KICAD10_SYMBOL_DIR")
    if named:
        return Path(named)
    return stock_library_dir("symbols") or BUNDLED_SYMBOLS


@dataclass(frozen=True)
class Pin:
    """One pin, in library coordinates (Y up).

    x, y is the connection point, where a wire attaches. angle is the way
    the pin points from there in towards the body.
    """

    number: str
    name: str
    x: float
    y: float
    angle: int
    length: float
    etype: str
    hidden: bool
    unit: int


@dataclass
class Symbol:
    lib_id: str
    node: Node  # flattened, ready to embed: parent prefixed, sub-units bare
    units: int
    is_power: bool
    pins: list[Pin]
    shapes: dict[int, list[Box]]  # unit -> drawing extents, unit 0 is shared

    def unit_pins(self, unit: int) -> list[Pin]:
        """Pins drawn on this unit: its own plus the ones every unit shares."""
        return [p for p in self.pins if p.unit in (0, unit)]

    def body(self, unit: int) -> Box:
        """Extent of the drawing and pin lines for one unit, library frame."""
        boxes = self.shapes.get(0, []) + self.shapes.get(unit, [])
        for p in self.unit_pins(unit):
            dx, dy = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[p.angle]
            boxes.append(
                Box.around([(p.x, p.y), (p.x + dx * p.length, p.y + dy * p.length)])
            )
        if not boxes:
            return Box(-1.27, -1.27, 1.27, 1.27)
        out = boxes[0]
        for b in boxes[1:]:
            out = out.union(b)
        return out


def _f(node: Node, i: int) -> float:
    return float(node.atom(i))


def _is_hidden(node: Node) -> bool:
    """KiCad 10 writes (hide yes); older libraries wrote a bare `hide`."""
    h = node.first("hide")
    if h is not None:
        return not h.atoms() or h.atom() == "yes"
    return "hide" in node.atoms()


def _shape_box(shape: Node) -> Box | None:
    if shape.head == "rectangle":
        s, e = shape.first("start"), shape.first("end")
        return Box.around([(_f(s, 0), _f(s, 1)), (_f(e, 0), _f(e, 1))])
    if shape.head in ("polyline", "bezier"):
        pts = [(_f(p, 0), _f(p, 1)) for p in shape.first("pts").all("xy")]
        return Box.around(pts) if pts else None
    if shape.head == "circle":
        c, r = shape.first("center"), _f(shape.first("radius"), 0)
        return Box(_f(c, 0) - r, _f(c, 1) - r, _f(c, 0) + r, _f(c, 1) + r)
    if shape.head == "arc":
        pts = [
            (_f(shape.first(k), 0), _f(shape.first(k), 1))
            for k in ("start", "mid", "end")
            if shape.first(k) is not None
        ]
        return Box.around(pts) if pts else None
    if shape.head == "text_box":
        at, size = shape.first("at"), shape.first("size")
        x, y = _f(at, 0), _f(at, 1)
        return Box.around([(x, y), (x + _f(size, 0), y - _f(size, 1))])
    return None


def _read(node: Node) -> tuple[list[Pin], dict[int, list[Box]], int]:
    pins: list[Pin] = []
    shapes: dict[int, list[Box]] = {}
    units = 1
    for sub in node.all("symbol"):
        m = _SUB_UNIT.match(sub.atom())
        if m is None:
            raise ForgeError(f"{node.atom()}: sub-unit {sub.atom()!r} is not NAME_U_S")
        unit, style = int(m["unit"]), int(m["style"])
        units = max(units, unit)
        if style > 1:
            continue  # De Morgan alternates are never placed
        for item in sub.items:
            if not isinstance(item, Node):
                continue
            if item.head == "pin":
                at = item.first("at")
                pins.append(
                    Pin(
                        number=item.first("number").atom(),
                        name=item.first("name").atom(),
                        x=_f(at, 0),
                        y=_f(at, 1),
                        angle=int(float(at.atom(2))) % 360,
                        length=_f(item.first("length"), 0),
                        etype=item.atom(0),
                        hidden=_is_hidden(item),
                        unit=unit,
                    )
                )
            else:
                box = _shape_box(item)
                if box is not None:
                    shapes.setdefault(unit, []).append(box)
    return pins, shapes, units


def _rename(node: Node, old: str, new: str) -> Node:
    """Copy a symbol under a new parent name; sub-units follow, unprefixed."""
    out = copy.deepcopy(node)
    out.items[0] = Quoted(new)
    bare = new.split(":", 1)[-1]
    for sub in out.all("symbol"):
        m = _SUB_UNIT.match(sub.atom())
        if m and m["base"] == old:
            sub.items[0] = Quoted(f"{bare}_{m['unit']}_{m['style']}")
    return out


class SymbolLibraries:
    """Looks symbols up by library nickname, project libraries first.

    `extra` maps a nickname to a .kicad_sym path and wins over a system
    library of the same name, the way a project sym-lib-table does.
    """

    def __init__(
        self, extra: dict[str, Path] | None = None, system: Path | None = None
    ):
        self.extra = {k: Path(v) for k, v in (extra or {}).items()}
        self.system = system or system_symbol_dir()
        self._files: dict[str, dict[str, Node]] = {}
        self._symbols: dict[str, Symbol] = {}

    def _library(self, lib: str) -> dict[str, Node]:
        if lib not in self._files:
            path = self.extra.get(lib) or self.system / f"{lib}.kicad_sym"
            if not path.exists():
                raise ForgeError(
                    f"symbol library {lib!r} not found at {path}; "
                    f"pass --sym-lib {lib}=PATH"
                )
            root = parse(path.read_text())
            self._files[lib] = {s.atom(): s for s in root.all("symbol")}
        return self._files[lib]

    def _flatten(self, lib: str, name: str, seen: tuple[str, ...] = ()) -> Node:
        symbols = self._library(lib)
        if name not in symbols:
            raise ForgeError(f"symbol {name!r} not found in library {lib!r}")
        if name in seen:
            raise ForgeError(f"{lib}:{name}: extends loop through {seen}")
        node = symbols[name]
        ext = node.first("extends")
        if ext is None:
            return node
        parent = self._flatten(lib, ext.atom(), (*seen, name))
        flat = _rename(parent, parent.atom(), name)
        # The child's own properties replace the parent's, name by name.
        own = {p.atom(0): p for p in node.all("property")}
        items = []
        for item in flat.items:
            if isinstance(item, Node) and item.head == "property":
                key = item.atom(0)
                items.append(own.pop(key, item))
            else:
                items.append(item)
        # Properties only the child has go after the parent's.
        at = max(
            i
            for i, it in enumerate(items)
            if isinstance(it, Node) and it.head == "property"
        )
        items[at + 1 : at + 1] = list(own.values())
        flat.items = items
        return flat

    def get(self, lib: str, name: str) -> Symbol:
        lib_id = f"{lib}:{name}"
        if lib == "NO_LIB":
            # SKiDL's placeholder when it could not open the library the
            # part named, usually because its KICAD<n>_SYMBOL_DIR is unset
            raise ForgeError(
                f"{name!r} has library NO_LIB in the netlist: SKiDL could not "
                f"open the library it names (see SKiDL's log). Usually "
                f"KICAD<n>_SYMBOL_DIR is unset where the netlist was built; "
                f"set it and rebuild the netlist"
            )
        if lib_id not in self._symbols:
            flat = self._flatten(lib, name)
            node = _rename(flat, name, lib_id)
            pins, shapes, units = _read(node)
            self._symbols[lib_id] = Symbol(
                lib_id=lib_id,
                node=node,
                units=units,
                is_power=node.first("power") is not None,
                pins=pins,
                shapes=shapes,
            )
        return self._symbols[lib_id]


def parse_sym_lib_args(values: list[str]) -> dict[str, Path]:
    """--sym-lib NAME=PATH, repeated."""
    out = {}
    for v in values or []:
        name, sep, path = v.partition("=")
        if not sep or not name or not path:
            raise ForgeError(f"--sym-lib expects NAME=PATH, got {v!r}")
        out[name] = Path(path)
    return out
