"""Builders for the items of a KiCad 10 .kicad_sch file.

Each function returns a `Node`; `kforge.sexpr.dump` writes it. Strings that
KiCad expects quoted are wrapped in `Quoted`, numbers and keywords are left
bare, so the file reads back exactly as KiCad's own writer would lay it out.

UUIDs are derived from a stable key rather than drawn at random, so the
same netlist renders to the same bytes and a re-render diffs cleanly.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from kforge.sexpr import Node, Quoted

SCH_VERSION = "20260306"  # KiCad 10.0
FONT = 1.27
_NS = uuid.UUID("5b0d0c1e-6f0a-4c35-9d42-6b1f0f6d0a11")


def uid(*key: str) -> Quoted:
    return Quoted(str(uuid.uuid5(_NS, "\x1f".join(key))))


def num(v: float) -> str:
    """A coordinate as KiCad writes it: no trailing zeros, no -0."""
    s = f"{round(v, 4):.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def n(head: str, *items) -> Node:
    """Build a node. Floats and ints become bare numbers; strs stay as given
    (wrap in Quoted to force quotes); None is dropped."""
    out = []
    for i in items:
        if i is None:
            continue
        if isinstance(i, bool):
            out.append("yes" if i else "no")
        elif isinstance(i, (int, float)):
            out.append(num(i))
        else:
            out.append(i)
    return Node(head, out)


def q(s: str) -> Quoted:
    return Quoted(s)


def effects(justify: str | None = None, hide: bool = False) -> Node:
    eff = n("effects", n("font", n("size", FONT, FONT)))
    if justify:
        eff.items.append(n("justify", *justify.split()))
    if hide:
        eff.items.insert(0, n("hide", True))
    return eff


def prop(
    name: str,
    value: str,
    x: float,
    y: float,
    angle: int = 0,
    hide: bool = False,
    justify: str | None = None,
) -> Node:
    node = n("property", q(name), q(value), n("at", x, y, angle))
    if hide:
        node.items.append(n("hide", True))
    node.items += [
        n("show_name", False),
        n("do_not_autoplace", True),
        effects(justify),
    ]
    return node


def wire(x0: float, y0: float, x1: float, y1: float, key: str) -> Node:
    return n(
        "wire",
        n("pts", n("xy", x0, y0), n("xy", x1, y1)),
        n("stroke", n("width", 0), n("type", "default")),
        n("uuid", uid("wire", key)),
    )


def label(text: str, x: float, y: float, angle: int, key: str) -> Node:
    """A local label. KiCad justifies by spin: text runs right at 0 and up
    at 90 from the anchor (left bottom), left at 180 and down at 270 (right
    bottom)."""
    just = "left bottom" if angle in (0, 90) else "right bottom"
    return n(
        "label",
        q(text),
        n("at", x, y, angle),
        effects(just),
        n("uuid", uid("label", key)),
    )


def global_label(text: str, x: float, y: float, angle: int, key: str) -> Node:
    just = "left" if angle in (0, 90) else "right"
    return n(
        "global_label",
        q(text),
        n("shape", "passive"),
        n("at", x, y, angle),
        effects(just),
        n("uuid", uid("global_label", key)),
        prop("Intersheetrefs", "${INTERSHEET_REFS}", x, y, angle, hide=True),
    )


def hier_label(text: str, x: float, y: float, angle: int, key: str) -> Node:
    just = "left" if angle in (0, 90) else "right"
    return n(
        "hierarchical_label",
        q(text),
        n("shape", "passive"),
        n("at", x, y, angle),
        effects(just),
        n("uuid", uid("hierarchical_label", key)),
    )


def no_connect(x: float, y: float, key: str) -> Node:
    return n("no_connect", n("at", x, y), n("uuid", uid("no_connect", key)))


def text(body: str, x: float, y: float, key: str) -> Node:
    return n(
        "text",
        q(body),
        n("exclude_from_sim", False),
        n("at", x, y, 0),
        effects("left top"),
        n("uuid", uid("text", key)),
    )


def title_block(title: str, comments: list[str]) -> Node:
    tb = n("title_block", n("title", q(title)))
    for i, c in enumerate(comments, start=1):
        tb.items.append(n("comment", i, q(c)))
    return tb


def schematic(
    sheet_uuid: Quoted,
    paper: str,
    title: Node,
    lib_symbols: list[Node],
    body: list[Node],
    root: bool,
) -> Node:
    items = [
        n("version", SCH_VERSION),
        n("generator", q("kforge")),
        n("generator_version", q("10.0")),
        n("uuid", sheet_uuid),
        n("paper", q(paper)),
        title,
        n("lib_symbols", *lib_symbols),
        *body,
    ]
    if root:
        items.append(n("sheet_instances", n("path", q("/"), n("page", q("1")))))
    items.append(n("embedded_fonts", False))
    return n("kicad_sch", *items)


def symbol(
    lib_id: str,
    x: float,
    y: float,
    angle: int,
    unit: int,
    props: list[Node],
    pin_numbers: list[str],
    instance_path: str,
    project: str,
    ref: str,
    key: str,
    in_bom: bool = True,
    on_board: bool = True,
    dnp: bool = False,
) -> Node:
    return n(
        "symbol",
        n("lib_id", q(lib_id)),
        n("at", x, y, angle),
        n("unit", unit),
        n("body_style", 1),
        n("exclude_from_sim", False),
        n("in_bom", in_bom),
        n("on_board", on_board),
        n("in_pos_files", on_board),
        n("dnp", dnp),
        n("uuid", uid("symbol", key)),
        *props,
        *(n("pin", q(p), n("uuid", uid("pin", key, p))) for p in pin_numbers),
        n(
            "instances",
            n(
                "project",
                q(project),
                n("path", q(instance_path), n("reference", q(ref)), n("unit", unit)),
            ),
        ),
    )


def sheet(
    x: float,
    y: float,
    w: float,
    h: float,
    name: str,
    file: str,
    sheet_uuid: Quoted,
    parent_path: str,
    project: str,
    page: str,
    pins: Sequence[Node] = (),
) -> Node:
    return n(
        "sheet",
        n("at", x, y),
        n("size", w, h),
        n("exclude_from_sim", False),
        n("in_bom", True),
        n("on_board", True),
        n("dnp", False),
        n("stroke", n("width", 0.1524), n("type", "solid")),
        n("fill", n("color", 0, 0, 0, 0)),
        n("uuid", sheet_uuid),
        prop("Sheetname", name, x, y - 0.7, justify="left bottom"),
        prop("Sheetfile", file, x, y + h + 0.6, justify="left top"),
        *pins,
        n(
            "instances",
            n("project", q(project), n("path", q(parent_path), n("page", q(page)))),
        ),
    )


def sheet_pin(name: str, x: float, y: float, angle: int, key: str) -> Node:
    just = "left" if angle == 180 else "right"
    return n(
        "pin",
        q(name),
        "passive",
        n("at", x, y, angle),
        n("uuid", uid("sheet_pin", key)),
        effects(just),
    )
