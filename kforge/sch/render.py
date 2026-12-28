"""Netlist to schematic: a readable, reviewable .kicad_sch from a netlist.

SKiDL writes a correct netlist and an unreadable schematic. This draws the
schematic instead, in the house convention: every used pin gets a 2.54 mm
wire stub ending in a net label, nets join by label name, unused pins get a
no-connect flag. Nothing is routed, so nothing can be mis-routed.

Which label a net gets decides what KiCad will call it, and the name must
come back unchanged:

- "/sheet/NAME", used only on that sheet: a local label NAME.
- "/sheet/NAME", reaching into sheets below it: a local label on its own
  sheet, hierarchical labels below, and sheet pins joining them, which is
  how KiCad itself names such a net.
- "NAME" with no path: a global label on every sheet it touches.
- A made-up name (KiCad's Net-(...), SKiDL's N$1) on one sheet: a local
  label. Its name is not kept; its connectivity is.

One sheet is drawn per sheet path in the netlist. Placement is deterministic:
parts are grouped around the connector or IC they share most nets with,
connectors first, and the smallest paper that fits is chosen.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from kforge import ForgeError
from kforge.sch import write as w
from kforge.sch.geometry import GRID, Box, pin_outward, to_sheet
from kforge.sch.layout import Block, Drawing, column, fit_page, row
from kforge.sch.netlist import Component, Netlist, NetlistNet, load_netlist_file
from kforge.sch.overlap import LINE_H, label_box, text_box
from kforge.sch.symbols import Symbol, SymbolLibraries
from kforge.sexpr import dump

STUB = 2 * GRID  # pin end to label
# The one power symbol drawn as a part: it names no net, it only tells ERC the
# net it sits on is driven. KiCad leaves it out of the netlist it exports.
PWR_FLAG = "power:PWR_FLAG"
FONT = w.FONT
TEXT_GAP = 0.6  # clear space between a field and what it is next to
_DIRECTION_ANGLE = {(1, 0): 0, (-1, 0): 180, (0, -1): 90, (0, 1): 270}


# ---------------------------------------------------------------- planning


@dataclass(frozen=True)
class Tag:
    """What a pin's stub ends in, on one sheet."""

    kind: str  # label | global_label | hierarchical_label
    text: str
    net: str


@dataclass
class SheetInfo:
    path: str
    name: str
    file: str
    parent: str | None
    uuid: w.Quoted
    page: int
    instance_path: str  # KiCad's path of sheet-symbol uuids, for its symbols


def _natural(ref: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", ref)]


def _parent(path: str) -> str | None:
    if path == "/":
        return None
    return path.rstrip("/").rsplit("/", 1)[0] + "/"


def _file_stem(path: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", path.strip("/").replace("/", "_"))
    return stem or "sheet"


def _sheets(netlist: Netlist, root_stem: str) -> dict[str, SheetInfo]:
    out: dict[str, SheetInfo] = {}
    for page, path in enumerate(netlist.sheets(), start=1):
        parent = _parent(path)
        uid = w.uid("sheet", path)
        if parent is None:
            file, name, inst = f"{root_stem}.kicad_sch", root_stem, f"/{uid}"
        else:
            file = f"{_file_stem(path)}.kicad_sch"
            name = path.rstrip("/").rsplit("/", 1)[-1]
            inst = f"{out[parent].instance_path}/{uid}"
        if any(s.file == file for s in out.values()):
            raise ForgeError(f"sheets {path} and another both map to {file}")
        out[path] = SheetInfo(path, name, file, parent, uid, page, inst)
    return out


def _is_under(path: str, top: str) -> bool:
    return path.startswith(top)


def _chain(top: str, path: str) -> list[str]:
    """Sheets from just below top down to path, inclusive."""
    out = []
    while path != top:
        out.append(path)
        parent = _parent(path)
        if parent is None:
            raise ForgeError(f"sheet {path} is not under {top}")
        path = parent
    return list(reversed(out))


@dataclass
class Plan:
    tags: dict[tuple[str, str], Tag]  # (ref, pin) -> tag on its own sheet
    # sheet path -> ordered pin names its sheet symbol needs, with the tag the
    # stub outside it (on the parent sheet) ends in
    sheet_pins: dict[str, list[Tag]]


def _plan_nets(netlist: Netlist) -> Plan:
    comps = netlist.components
    tags: dict[tuple[str, str], Tag] = {}
    sheet_pins: dict[str, list[Tag]] = defaultdict(list)
    for net in sorted(netlist.nets, key=lambda n: n.name):
        if net.is_unconnected:
            continue
        sheets = {comps[ref].sheet for ref, _ in net.nodes}
        _check_name(net)
        if net.name.startswith("/"):
            top = net.name[: net.name.rfind("/") + 1]
            leaf = net.leaf
            outside = [s for s in sheets if not _is_under(s, top)]
            if outside and not net.is_named:
                _global(net, leaf, tags)
                continue
            if outside:
                raise ForgeError(
                    f"net {net.name} reaches sheets outside {top}: "
                    f"{sorted(outside)}; KiCad cannot name a net that way"
                )
            needs = set()
            for s in sheets:
                needs.update(_chain(top, s))
            for ref, pin in net.nodes:
                s = comps[ref].sheet
                kind = "label" if s == top else "hierarchical_label"
                tags[(ref, pin)] = Tag(kind, leaf, net.name)
            for s in sorted(needs):
                outer = "label" if _parent(s) == top else "hierarchical_label"
                sheet_pins[s].append(Tag(outer, leaf, net.name))
        elif not net.is_named and len(sheets) == 1:
            for node in net.nodes:
                tags[node] = Tag("label", net.leaf, net.name)
        else:
            _global(net, net.name, tags)
    _check_collisions(tags, sheet_pins, comps)
    return Plan(tags=tags, sheet_pins=dict(sheet_pins))


def _global(net: NetlistNet, text: str, tags: dict) -> None:
    """A global label on every pin: the name comes back exactly as written."""
    for node in net.nodes:
        tags[node] = Tag("global_label", text, net.name)


def _check_name(net: NetlistNet) -> None:
    body = net.name.removeprefix("/")
    if not net.name.startswith("/") and "/" in body:
        raise ForgeError(
            f"net {net.name!r}: a '/' inside a global name cannot be drawn as a "
            "label; KiCad would rename it"
        )


def _check_collisions(tags, sheet_pins, comps) -> None:
    """Labels join by text within a sheet, local and hierarchical alike, so
    one text must never stand for two nets on one sheet."""
    seen: dict[tuple[str, str, str], str] = {}

    def claim(sheet, tag):
        scope = "global" if tag.kind == "global_label" else "sheet"
        key = (sheet if scope == "sheet" else "", scope, tag.text)
        other = seen.setdefault(key, tag.net)
        if other != tag.net:
            raise ForgeError(
                f"label {tag.text!r} would join nets {other} and {tag.net} "
                f"on sheet {sheet}"
            )

    for (ref, _), tag in tags.items():
        claim(comps[ref].sheet, tag)
    for path, pins in sheet_pins.items():
        for tag in pins:
            claim(_parent(path), tag)
            claim(path, Tag("hierarchical_label", tag.text, tag.net))


# ---------------------------------------------------------------- drawing


def _rotation(sym: Symbol) -> int:
    """One- and two-pin parts drawn upright in the library are laid on their
    side, so their labels read left to right like everything else."""
    pins = sym.pins
    if len(pins) in (1, 2) and all(p.angle in (90, 270) for p in pins):
        return 90
    return 0


def _stub_box(x0, y0, x1, y1) -> Box:
    return Box.around([(x0, y0), (x1, y1)]).grown(0.3)


def _field_boxes(value: str, x: float, y: float) -> Box:
    return text_box(value, x, y, 0, FONT, set())


def _place_fields(
    ref_text: str, value: str, body: Box, obstacles: list[Box], extent: Box
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Centres for Reference and Value: above and below the body if that is
    clear, otherwise above and below everything the part draws."""
    h = FONT * LINE_H
    candidates = [
        ((body.x0 + body.x1) / 2, body.y0 - TEXT_GAP - h / 2),
        ((body.x0 + body.x1) / 2, body.y1 + TEXT_GAP + h / 2),
        ((extent.x0 + extent.x1) / 2, extent.y0 - TEXT_GAP - h / 2),
        ((extent.x0 + extent.x1) / 2, extent.y1 + TEXT_GAP + h / 2),
        ((extent.x0 + extent.x1) / 2, extent.y0 - TEXT_GAP - 1.5 * h - TEXT_GAP),
        ((extent.x0 + extent.x1) / 2, extent.y1 + TEXT_GAP + 1.5 * h + TEXT_GAP),
    ]
    chosen = []
    taken = list(obstacles)
    for text, order in ((ref_text, (0, 2, 4, 1, 3, 5)), (value, (1, 3, 5, 0, 2, 4))):
        for i in order:
            x, y = candidates[i]
            box = _field_boxes(text, x, y)
            if not any(box.overlaps(o) for o in taken):
                break
        chosen.append((x, y))
        taken.append(box)
    return chosen[0], chosen[1]


def _unit_drawing(
    comp: Component,
    sym: Symbol,
    unit: int,
    tags: dict[tuple[str, str], Tag],
    sheet: SheetInfo,
    project: str,
) -> Drawing:
    angle = _rotation(sym)
    items: list[tuple] = []  # (kind, args) in local coordinates
    obstacles: list[Box] = []
    corners = [
        to_sheet(cx, cy, 0, 0, angle)
        for cx in (sym.body(unit).x0, sym.body(unit).x1)
        for cy in (sym.body(unit).y0, sym.body(unit).y1)
    ]
    body = Box.around(corners)
    obstacles.append(body)
    drawn: set[tuple[float, float]] = set()
    labels: list[Box] = []
    pins = sym.unit_pins(unit)
    for p in pins:
        px, py = to_sheet(p.x, p.y, 0, 0, angle)
        if (px, py) in drawn:
            continue  # stacked pins share one connection point
        drawn.add((px, py))
        tag = tags.get((comp.ref, p.number))
        if tag is None:
            items.append(("nc", px, py, p.number))
            obstacles.append(Box(px - 0.7, py - 0.7, px + 0.7, py + 0.7))
            continue
        dx, dy = pin_outward(p.angle, angle)
        la = _DIRECTION_ANGLE[(dx, dy)]
        # A label that would touch its neighbour's (a local label beside a
        # global one, on 2.54 mm pins) moves out a grid step at a time.
        stub = STUB
        while True:
            ex, ey = round(px + dx * stub, 4), round(py + dy * stub, 4)
            lbox = label_box(tag.kind, tag.text, ex, ey, la, FONT)
            if not any(lbox.overlaps(o) for o in labels + [body]):
                break
            stub += STUB
        labels.append(lbox)
        items.append(("wire", px, py, ex, ey, p.number))
        items.append(("tag", tag, ex, ey, la, p.number))
        obstacles.append(_stub_box(px, py, ex, ey))
        obstacles.append(lbox)

    extent = obstacles[0]
    for o in obstacles[1:]:
        extent = extent.union(o)
    ref_shown = comp.ref + (chr(ord("A") + unit - 1) if sym.units > 1 else "")
    (rx, ry), (vx, vy) = _place_fields(ref_shown, comp.value, body, obstacles, extent)
    box = extent.union(_field_boxes(ref_shown, rx, ry)).union(
        _field_boxes(comp.value, vx, vy)
    )
    field_angle = 90 if angle in (90, 270) else 0
    key = f"{comp.ref}/{unit}"

    def emit(ox: float, oy: float) -> list:
        out = []
        for it in items:
            if it[0] == "nc":
                _, px, py, num = it
                out.append(w.no_connect(ox + px, oy + py, f"{key}/{num}"))
            elif it[0] == "wire":
                _, x0, y0, x1, y1, num = it
                out.append(w.wire(ox + x0, oy + y0, ox + x1, oy + y1, f"{key}/{num}"))
            else:
                _, tag, x, y, la, num = it
                maker = {
                    "label": w.label,
                    "global_label": w.global_label,
                    "hierarchical_label": w.hier_label,
                }[tag.kind]
                out.append(maker(tag.text, ox + x, oy + y, la, f"{key}/{num}"))
        props = [
            w.prop("Reference", comp.ref, ox + rx, oy + ry, field_angle),
            w.prop("Value", comp.value, ox + vx, oy + vy, field_angle),
            w.prop("Footprint", comp.footprint, ox, oy, hide=True),
            w.prop("Datasheet", comp.datasheet, ox, oy, hide=True),
            w.prop("Description", comp.description, ox, oy, hide=True),
            *(w.prop(k, v, ox, oy, hide=True) for k, v in comp.fields),
        ]
        out.append(
            w.symbol(
                sym.lib_id,
                ox,
                oy,
                angle,
                unit,
                props,
                sorted({p.number for p in pins}, key=_natural),
                sheet.instance_path,
                project,
                comp.ref,
                key,
                in_bom=not comp.exclude_from_bom,
                on_board=not comp.exclude_from_board,
                dnp=comp.dnp,
            )
        )
        return out

    return Drawing(key=key, box=box, emit=emit)


def _sheet_drawing(
    child: SheetInfo, pins: list[Tag], project: str, parent: SheetInfo
) -> Drawing:
    longest = max([len(t.text) for t in pins] + [0])
    width = max(25.4, round((longest * FONT + 6 * GRID) / GRID) * GRID)
    height = max(4 * GRID, (len(pins) + 1) * 2 * GRID)
    obstacles = [Box(0, 0, width, height)]
    stubs = []
    for i, tag in enumerate(pins):
        y = (i + 1) * 2 * GRID
        stubs.append((tag, y))
        obstacles.append(_stub_box(-STUB, y, 0, y))
        obstacles.append(label_box(tag.kind, tag.text, -STUB, y, 180, FONT))
    name_box = text_box(child.name, 0, -0.7, 0, FONT, {"left", "bottom"})
    file_box = text_box(
        "File: " + child.file, 0, height + 0.6, 0, FONT, {"left", "top"}
    )
    box = name_box.union(file_box)
    for o in obstacles:
        box = box.union(o)

    def emit(ox: float, oy: float) -> list:
        out = []
        sheet_pins = []
        for tag, y in stubs:
            k = f"{child.path}/{tag.text}"
            sheet_pins.append(w.sheet_pin(tag.text, ox, oy + y, 180, k))
            out.append(w.wire(ox - STUB, oy + y, ox, oy + y, k))
            maker = w.label if tag.kind == "label" else w.hier_label
            out.append(maker(tag.text, ox - STUB, oy + y, 180, k))
        out.append(
            w.sheet(
                ox,
                oy,
                width,
                height,
                child.name,
                child.file,
                child.uuid,
                parent.instance_path,
                project,
                str(child.page),
                sheet_pins,
            )
        )
        return out

    return Drawing(key=f"sheet:{child.path}", box=box, emit=emit)


# ---------------------------------------------------------------- grouping


def _is_anchor(comp: Component, sym: Symbol) -> bool:
    n = len({p.number for p in sym.pins})
    return n >= 4 or (comp.lib.startswith("Connector") and n >= 2)


def _is_connector(comp: Component) -> bool:
    return comp.lib.startswith("Connector") or comp.ref.startswith(("J", "P"))


def _affinity(refs: list[str], tags: dict[tuple[str, str], Tag]) -> dict:
    """Pairwise closeness: sharing a small net counts for more than sharing
    GND with twenty others."""
    members: dict[str, set[str]] = defaultdict(set)
    for (ref, _), tag in tags.items():
        if ref in refs:
            members[tag.net].add(ref)
    aff: dict[tuple[str, str], float] = defaultdict(float)
    for net_refs in members.values():
        if len(net_refs) < 2:
            continue
        weight = 1.0 / (len(net_refs) - 1)
        for a in net_refs:
            for b in net_refs:
                if a != b:
                    aff[(a, b)] += weight
    return aff


def _groups(refs: list[str], comps, syms, tags) -> list[tuple[str | None, list[str]]]:
    """Each anchor (connector or IC) with the small parts closest to it.

    A small part joins the group it shares most with; parts are taken in
    order of how strongly they belong somewhere, so a chain such as
    inductor, switch, diode gathers around one anchor rather than scattering.
    """
    aff = _affinity(refs, tags)
    anchors = sorted(
        (r for r in refs if _is_anchor(comps[r], syms[r])),
        key=lambda r: (not _is_connector(comps[r]), -len(syms[r].pins), _natural(r)),
    )
    groups: dict[str | None, list[str]] = {a: [a] for a in anchors}
    rest = sorted((r for r in refs if r not in groups), key=_natural)
    if not anchors:
        groups[None] = []
    while rest:
        score, r, g = max(
            (
                (sum(aff.get((r, m), 0.0) for m in members), r, g)
                for r in rest
                for g, members in groups.items()
            ),
            key=lambda t: t[0],
        )
        if score == 0.0 and None not in groups:
            groups[None] = []
        target = g if score > 0.0 else None
        groups[target].append(r)
        rest.remove(r)
    ordered: list[tuple[str | None, list[str]]] = [(g, groups[g]) for g in anchors]
    if groups.get(None):
        ordered.append((None, groups[None]))
    return ordered


# ---------------------------------------------------------------- sheets


def _component_block(comp, sym, tags, sheet, project) -> Block:
    units = [
        _unit_drawing(comp, sym, u, tags, sheet, project)
        for u in range(1, sym.units + 1)
    ]
    return column(units, max_height=1e9)


def _render_sheet(
    sheet: SheetInfo,
    netlist: Netlist,
    syms: dict[str, Symbol],
    plan: Plan,
    sheets: dict[str, SheetInfo],
    project: str,
    source: str,
) -> str:
    comps = netlist.components
    refs = sorted((r for r, c in comps.items() if c.sheet == sheet.path), key=_natural)
    blocks: list[Block] = []
    for anchor, members in _groups(refs, comps, syms, plan.tags):
        parts = {
            r: _component_block(comps[r], syms[r], plan.tags, sheet, project)
            for r in members
        }
        if anchor is None:
            blocks.append(column(list(parts.values()), max_height=120.0))
            continue
        head = parts[anchor]
        sats = [parts[r] for r in members if r != anchor]
        height = max(head.box.height, 60.0)
        blocks.append(row([head, column(sats, height)]) if sats else row([head]))
    children = [s for s in sheets.values() if s.parent == sheet.path]
    if children:
        drawings = [
            _sheet_drawing(c, plan.sheet_pins.get(c.path, []), project, sheet)
            for c in children
        ]
        blocks.append(column(drawings, max_height=150.0))
    try:
        paper, offsets = fit_page(blocks)
    except ValueError as e:
        raise ForgeError(f"sheet {sheet.path}: {e}") from e
    body = []
    for blk, (dx, dy) in zip(blocks, offsets, strict=True):
        body += blk.emit(dx, dy)
    used = {syms[r].lib_id: syms[r].node for r in refs}
    title = w.title_block(
        sheet.name if sheet.parent else Path(source).stem,
        [
            f"Drawn by kforge sch render from {source}",
            "Generated: change the netlist and re-render, not this sheet",
        ],
    )
    doc = w.schematic(
        sheet.uuid,
        paper,
        title,
        [used[k] for k in sorted(used)],
        body,
        root=sheet.parent is None,
    )
    return dump(doc) + "\n"


# ---------------------------------------------------------------- entry


def _load_symbols(netlist: Netlist, libs: SymbolLibraries) -> dict[str, Symbol]:
    syms = {}
    for ref, comp in sorted(netlist.components.items()):
        sym = libs.get(comp.lib, comp.part)
        if sym.is_power and sym.lib_id != PWR_FLAG:
            raise ForgeError(
                f"{ref} is a power symbol ({sym.lib_id}); power symbols are "
                "not parts - name the net instead"
            )
        hidden = [p for p in sym.pins if p.hidden and p.etype == "power_in"]
        if hidden:
            raise ForgeError(
                f"{ref} ({sym.lib_id}) has hidden power pins "
                f"{[p.number for p in hidden]}, which KiCad joins to a global net "
                "by name behind the netlist's back"
            )
        syms[ref] = sym
    return syms


def _check_nodes(netlist: Netlist, syms: dict[str, Symbol]) -> None:
    owner: dict[tuple[str, str], str] = {}
    for net in netlist.nets:
        for ref, pin in net.nodes:
            if ref not in syms:
                raise ForgeError(
                    f"net {net.name} names {ref}, which is not a component"
                )
            if pin not in {p.number for p in syms[ref].pins}:
                raise ForgeError(
                    f"{ref} has no pin {pin} in {syms[ref].lib_id} (net {net.name})"
                )
            other = owner.setdefault((ref, pin), net.name)
            if other != net.name:
                raise ForgeError(f"{ref}:{pin} is on both {other} and {net.name}")


@dataclass(frozen=True)
class Rendered:
    root: Path  # the root sheet
    # Sheets an earlier render of this netlist drew and this one did not,
    # deleted so nothing opens or gates a sheet the circuit no longer has.
    removed: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Sheets:
    """What a render writes, before it is written: each sheet's text by
    file name. The text does not depend on the folder it goes to."""

    sheets: dict[str, str]
    root: str  # the root sheet's file name
    source: str  # the netlist's own name for itself, as each sheet records it


def draw(
    netlist_path: Path,
    sym_libs: dict[str, Path] | None = None,
    name: str | None = None,
) -> Sheets:
    """Draw the netlist as sheets, in memory. Raises ForgeError on input it
    cannot draw faithfully."""
    netlist = load_netlist_file(Path(netlist_path))
    stem = name or Path(netlist_path).stem
    libs = SymbolLibraries(extra=sym_libs)
    syms = _load_symbols(netlist, libs)
    _check_nodes(netlist, syms)
    plan = _plan_nets(netlist)
    sheets = _sheets(netlist, stem)
    texts = {
        s.file: _render_sheet(s, netlist, syms, plan, sheets, stem, netlist.source)
        for s in sheets.values()
    }
    return Sheets(sheets=texts, root=sheets["/"].file, source=netlist.source)


def render(
    netlist_path: Path,
    out_dir: Path,
    sym_libs: dict[str, Path] | None = None,
    name: str | None = None,
) -> Rendered:
    """Draw the netlist as one or more .kicad_sch files in out_dir, and
    delete the sheets an earlier render of the same netlist left behind.

    Raises ForgeError, before writing or deleting anything, on input it
    cannot draw faithfully.
    """
    drawing = draw(netlist_path, sym_libs=sym_libs, name=name)
    out_dir = Path(out_dir)
    for file in drawing.sheets:
        _refuse_to_clobber(out_dir / file)
    stale = _stale_sheets(out_dir, set(drawing.sheets), drawing.source)
    out_dir.mkdir(parents=True, exist_ok=True)
    for file, text in drawing.sheets.items():
        (out_dir / file).write_text(text)
    for sheet in stale:
        sheet.unlink()
    return Rendered(root=out_dir / drawing.root, removed=tuple(stale))


def out_of_date(drawing: Sheets, out_dir: Path) -> list[str]:
    """How the sheets in out_dir differ from `drawing`, one line per sheet:
    one missing, one whose text differs in any byte, and one an earlier
    render of this netlist drew that the circuit no longer has. Empty means
    a render would leave out_dir as it is. Reads only; changes nothing."""
    out_dir = Path(out_dir)
    said = []
    for file, text in sorted(drawing.sheets.items()):
        path = out_dir / file
        if not path.is_file():
            said.append(f"{path}: missing")
        elif path.read_bytes() != text.encode():
            said.append(f"{path}: not what the circuit draws now")
    for path in _stale_sheets(out_dir, set(drawing.sheets), drawing.source):
        said.append(f"{path}: the circuit no longer has this sheet")
    return said


# "forge" is what sheets drawn before the command was renamed carry.
_GENERATED = re.compile(r'\(generator "k?forge"\)')
_DRAWN_FROM = re.compile(r'"Drawn by k?forge sch render from ([^"]*)"')


def _head(path: Path) -> str:
    """The start of a sheet: its generator and title block, not its body."""
    with path.open(errors="replace") as f:
        return f.read(2000)


def _refuse_to_clobber(path: Path) -> None:
    """A re-render may replace its own output, never a hand-drawn sheet."""
    if not path.exists():
        return
    if not _GENERATED.search(_head(path)):
        raise ForgeError(
            f"{path} exists and was not drawn by kforge; refusing to overwrite it"
        )


def _stale_sheets(out_dir: Path, drawn: set[str], source: str) -> list[Path]:
    """Sheets in out_dir that kforge drew from this same netlist and that
    this render does not draw: a sheet renamed or dropped in the circuit.

    Both marks must be there. A hand-drawn sheet has no generator mark, and
    another board rendered into the same folder names another netlist, so
    neither is ever touched. A link is left alone too: what it points at is
    not this folder's to delete.
    """
    stale = []
    for path in sorted(out_dir.glob("*.kicad_sch")):
        if path.name in drawn or path.is_symlink() or not path.is_file():
            continue
        head = _head(path)
        m = _DRAWN_FROM.search(head)
        if _GENERATED.search(head) and m and m.group(1) == source:
            stale.append(path)
    return stale


def verify(netlist_path: Path, root: Path) -> list[str]:
    """Export the rendered schematic's netlist with kicad-cli and compare it
    with the input. Empty means the drawing is connected exactly as asked."""
    import tempfile

    from kforge.kicad import export_netlist
    from kforge.sch.netlist import compare

    with tempfile.TemporaryDirectory() as td:
        back = Path(td) / "rendered.net"
        export_netlist(root, back)
        return compare(
            _without_power_flags(load_netlist_file(Path(netlist_path))),
            load_netlist_file(back),
        )


def _without_power_flags(netlist: Netlist) -> Netlist:
    """The netlist as KiCad would export it: no PWR_FLAG parts or nodes."""
    flags = {
        ref for ref, c in netlist.components.items() if f"{c.lib}:{c.part}" == PWR_FLAG
    }
    if not flags:
        return netlist
    comps = {r: c for r, c in netlist.components.items() if r not in flags}
    nets = []
    for n in netlist.nets:
        nodes = [nd for nd in n.nodes if nd[0] not in flags]
        if nodes:
            nets.append(replace(n, nodes=tuple(nodes)))
    return replace(netlist, components=comps, nets=nets)
