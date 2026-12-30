"""Pure-text .kicad_pcb reader. This is NOT board mutation - it never
writes, and it never imports pcbnew. Mutation lives in kforge/board/ (1b)."""

from __future__ import annotations

import json
import math
from pathlib import Path

from kforge import ForgeError
from kforge.model import (
    GRAPHIC_SAGITTA_MM,
    LCSC_KEYS,
    MANUFACTURER_KEYS,
    MPN_KEYS,
    BoardOutline,
    Design,
    EdgeArc,
    EdgeSegment,
    FilledZone,
    Graphic,
    Land,
    Model3d,
    PadDrawing,
    Part,
    Ply,
    RuleArea,
    Stackup,
    Track,
    Via,
    ZoneOutline,
    lcsc_number,
    pick,
)
from kforge.sexpr import Node, parse_file

_COPPER_TYPES = ("signal", "power", "mixed")
_EDGE_CUTS_GRAPHICS = ("gr_line", "gr_rect", "gr_arc", "gr_poly", "gr_circle")


# Design rules KiCad 11 renamed, by their KiCad 10 name. KiCad 11 moves the
# value across when it first opens an older project (design settings schema
# 3 to 4) and then holds every silk line to it, not only text strokes.
# kforge names the rule as KiCad 10 did, so a finding keyed on it keeps
# its key when a board moves to 11. A house's floor for text strokes is not
# written here but in the .kicad_dru (kforge.model.dru), which holds text only.
RENAMED_IN_KICAD_11 = {"min_text_thickness": "min_silk_line_width"}


def project_rule_name(design_settings: dict, rule: str) -> str:
    """The name `rule` (kforge's, KiCad 10's) has in this project's design
    settings: KiCad 11's when the project is saved by it (schema 4 and up)
    or already uses that name."""
    new = RENAMED_IN_KICAD_11.get(rule)
    if new is None:
        return rule
    meta = design_settings.get("meta")
    version = meta.get("version") if isinstance(meta, dict) else None
    rules = design_settings.get("rules")
    uses_new = isinstance(rules, dict) and new in rules
    if uses_new or (isinstance(version, int) and version >= 4):
        return new
    return rule


def load_project_rules(pro: Path) -> tuple[dict[str, float], dict[str, str]]:
    ds = json.loads(pro.read_text()).get("board", {}).get("design_settings", {})
    rules = {
        k: float(v)
        for k, v in ds.get("rules", {}).items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }
    for old, new in RENAMED_IN_KICAD_11.items():
        if new in rules and old not in rules:
            rules[old] = rules[new]
    sev = {k: str(v) for k, v in ds.get("rule_severities", {}).items()}
    return rules, sev


def _drill_mm(pad: Node) -> float:
    drill = pad.first("drill")
    if not drill:
        return 0.0
    # A round drill is `(drill 2.2)`; an oval one is
    # `(drill oval 0.6 1.2)` - skip the leading shape keyword and use
    # the first numeric atom (the drill's primary/X size).
    for a in drill.atoms():
        try:
            return float(a)
        except ValueError:
            continue
    return 0.0


# The oldest board file kforge reads: KiCad 9's. Before it a footprint kept
# its reference in (fp_text reference ...), so nothing here would find it.
_OLDEST_VERSION = 20241229


def _check_version(root: Node, path: Path) -> None:
    node = root.first("version")
    if node is None or not node.atoms() or not node.atom().isdigit():
        return
    if int(node.atom()) < _OLDEST_VERSION:
        raise ForgeError(
            f"{path} was saved by a KiCad older than 9 (file version "
            f"{node.atom()}). kforge reads KiCad 9, 10 or 11 boards: open it "
            "in one of those and save it"
        )


# From this board file version (KiCad 11) a footprint's zones are written in
# the footprint's own frame, as its drawings always were; before, on the
# board. Their fills stay on the board in both (KiCad's
# FIRST_FP_AFFINE_TRANSFORM, pcb_io_kicad_sexpr.h).
_FOOTPRINT_FRAME_ZONES = 20260616


def _zones_in_footprint_frame(root: Node) -> bool:
    node = root.first("version")
    if node is None or not node.atoms() or not node.atom().isdigit():
        return False
    return int(node.atom()) >= _FOOTPRINT_FRAME_ZONES


def _net_names(root: Node) -> dict[str, str]:
    """KiCad 9's net table, number -> name. KiCad 10 has none: it writes the
    name wherever a net is used."""
    table = {}
    for net in root.all("net"):
        atoms = net.atoms()
        if len(atoms) >= 2:
            table[atoms[0]] = atoms[1]
    return table


def _net(node: Node | None, names: dict[str, str]) -> str | None:
    """The net a pad or track is on, by name, or None when it is on none.

    KiCad 10 writes (net "GND"). KiCad 9 writes (net 2 "GND") on a pad and
    only (net 2) on a track or via, the number looked up in the board's net
    table. With no table the lone atom is the name, whatever it looks like.
    """
    if node is None or not node.atoms():
        return None
    atoms = node.atoms()
    name = atoms[1] if len(atoms) >= 2 else names.get(atoms[0], atoms[0])
    return name or None


def footprint_lands(fp: Node) -> tuple[Land, ...]:
    """A library footprint's pads, in its own frame and on no net."""
    return _lands(fp, {})


def _lands(fp: Node, names: dict[str, str]) -> tuple[Land, ...]:
    out = []
    for pad in fp.all("pad"):
        atoms = pad.atoms()
        at = pad.first("at")
        size = pad.first("size")
        net_node = pad.first("net")
        layers = pad.first("layers")
        rratio = pad.first("roundrect_rratio")
        out.append(
            Land(
                number=atoms[0] if atoms else "",
                x_mm=float(at.atom(0)) if at else 0.0,
                y_mm=float(at.atom(1)) if at else 0.0,
                size_x_mm=float(size.atom(0)) if size else 0.0,
                size_y_mm=float(size.atom(1)) if size else 0.0,
                shape=atoms[2] if len(atoms) > 2 else "",
                pad_type=atoms[1] if len(atoms) > 1 else "",
                drill_mm=_drill_mm(pad),
                net=_net(net_node, names),
                layers=tuple(layers.atoms()) if layers else (),
                rotation_deg=float(at.atom(2)) if at and len(at.atoms()) > 2 else 0.0,
                roundrect_rratio=float(rratio.atom(0))
                if rratio and rratio.atoms()
                else 0.0,
                heatsink=any(
                    p.atoms() and p.atom(0) == "pad_prop_heatsink"
                    for p in pad.all("property")
                ),
                clearance_mm=float(own.atom(0))
                if (own := pad.first("clearance")) and own.atoms()
                else 0.0,
                pin_function=fn.atom(0)
                if (fn := pad.first("pinfunction")) and fn.atoms()
                else "",
                mask_margin_mm=_mask_margin(pad),
                drawn=_pad_drawings(pad),
            )
        )
    return tuple(out)


def _pad_drawings(pad: Node) -> tuple[PadDrawing, ...]:
    """The shapes in a custom pad's (primitives ...), in the pad's frame."""
    prims = pad.first("primitives")
    out = []
    for node in prims.items if prims else []:
        if not isinstance(node, Node) or not node.head.startswith("gr_"):
            continue
        if node.head == "gr_curve":
            points = _bezier_points(node)
        else:
            points = _drawing_points(node, GRAPHIC_SAGITTA_MM)
        if not points:
            continue
        fill = node.first("fill")
        width = _stroke_width(node)
        closed = node.head in ("gr_poly", "gr_rect", "gr_circle")
        # A closed shape that says nothing of its fill and has no line to
        # draw is a filled one: older files wrote a disc so.
        filled = (
            fill.atom() in ("yes", "solid") if fill and fill.atoms() else width == 0
        )
        out.append(PadDrawing(tuple(points), width, closed and filled))
    return tuple(out)


def _bezier_points(node: Node, steps: int = 16) -> list[tuple[float, float]]:
    """A (gr_curve ...), a cubic Bezier's four points, as `steps` lines."""
    pts = node.first("pts")
    corners = [
        (float(xy.atom(0)), float(xy.atom(1)))
        for xy in (pts.all("xy") if pts else [])
        if len(xy.atoms()) >= 2
    ]
    if len(corners) != 4:
        return []
    out = []
    for i in range(steps + 1):
        t = i / steps
        w = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3)
        out.append(
            (
                sum(k * p[0] for k, p in zip(w, corners, strict=True)),
                sum(k * p[1] for k, p in zip(w, corners, strict=True)),
            )
        )
    return out


def _mask_margin(node: Node) -> float | None:
    """A pad's or footprint's own (solder_mask_margin ...), or None when it
    sets none. KiCad takes the pad's, then its footprint's, then the
    board's (pad_to_mask_clearance ...), as pcbnew's
    PAD.GetSolderMaskExpansion does."""
    own = node.first("solder_mask_margin")
    return float(own.atom(0)) if own and own.atoms() else None


_SHAPES = ("line", "arc", "circle", "rect", "poly")


def _graphic(node: Node, ref: str, fp: Node | None = None) -> Graphic | None:
    """One gr_* or fp_* shape; `fp` is the footprint that draws it, whose
    frame its points are in."""
    layer = node.first("layer")
    if not layer or not layer.atoms():
        return None
    fill = node.first("fill")
    pts = _drawing_points(node, GRAPHIC_SAGITTA_MM)
    if fp is not None:
        pts = [_board_point(fp, x, y) for x, y in pts]
    return Graphic(
        layer=layer.atom(),
        kind=node.head.split("_", 1)[1],
        # KiCad 10 writes (fill yes); KiCad 7 and 8 wrote (fill solid).
        filled=bool(fill and fill.atoms() and fill.atom() in ("yes", "solid")),
        ref=ref,
        points=tuple(pts),
        width_mm=_stroke_width(node),
    )


def _stroke_width(node: Node) -> float:
    """A drawing's line width: (stroke (width W) ...), or the bare
    (width W) older files wrote."""
    stroke = node.first("stroke")
    width = (stroke.first("width") if stroke else None) or node.first("width")
    return float(width.atom(0)) if width and width.atoms() else 0.0


def _graphics(root: Node) -> tuple[Graphic, ...]:
    """Every drawn shape, the board's own and each footprint's."""
    out = [_graphic(n, "") for kind in _SHAPES for n in root.all(f"gr_{kind}")]
    for fp in root.all("footprint"):
        ref = fp.properties().get("Reference", "")
        out += [_graphic(n, ref, fp) for kind in _SHAPES for n in fp.all(f"fp_{kind}")]
    return tuple(g for g in out if g)


_COURTYARD_LAYERS = ("F.CrtYd", "B.CrtYd")
# A flattened arc may sit this far inside the true curve (chord sagitta).
_COURTYARD_SAGITTA_MM = 0.002


def _arc_points(
    cx: float,
    cy: float,
    r: float,
    start: float,
    sweep: float,
    sagitta: float = _COURTYARD_SAGITTA_MM,
) -> list[tuple[float, float]]:
    """Points on a circle from `start` through `sweep` radians (signed),
    each chord within `sagitta` of the curve."""
    step = 2 * math.acos(max(0.0, 1 - sagitta / r)) if r > 0 else 1.0
    n = max(2, math.ceil(abs(sweep) / max(step, 1e-3)))
    return [
        (
            cx + r * math.cos(start + sweep * i / n),
            cy + r * math.sin(start + sweep * i / n),
        )
        for i in range(n + 1)
    ]


def _drawing_points(node: Node, sagitta: float) -> list[tuple[float, float]]:
    """The line a gr_* or fp_* drawing follows, in the frame its file gives
    it: a closed shape repeats its first point, a curve is flattened to
    within `sagitta` of itself. Empty when the drawing gives no points."""
    kind = node.head.split("_", 1)[-1]
    pts: list[tuple[float, float]] = []
    if kind == "line":
        a, b = _xy(node, "start"), _xy(node, "end")
        pts = [a, b] if a and b else []
    elif kind == "rect":
        a, b = _xy(node, "start"), _xy(node, "end")
        if a and b:
            pts = [a, (b[0], a[1]), b, (a[0], b[1]), a]
    elif kind == "poly":
        p = node.first("pts")
        pts = [
            (float(xy.atom(0)), float(xy.atom(1)))
            for xy in (p.all("xy") if p else [])
            if len(xy.atoms()) >= 2
        ]
        if len(pts) > 2:
            pts.append(pts[0])
    elif kind == "circle":
        c, e = _xy(node, "center"), _xy(node, "end")
        if c and e:
            r = math.hypot(e[0] - c[0], e[1] - c[1])
            pts = _arc_points(c[0], c[1], r, 0.0, 2 * math.pi, sagitta)
    elif kind == "arc":
        s, m, e = _xy(node, "start"), _xy(node, "mid"), _xy(node, "end")
        arc = _arc_from_three_points(s, m, e) if s and m and e else None
        if arc is not None:
            two_pi = 2 * math.pi
            if arc.counter_clockwise:
                sweep = (arc.end_rad - arc.start_rad) % two_pi
            else:
                sweep = -((arc.start_rad - arc.end_rad) % two_pi)
            pts = _arc_points(
                arc.cx_mm, arc.cy_mm, arc.r_mm, arc.start_rad, sweep, sagitta
            )
        elif s and e:
            pts = [s, e]
    return pts


def _courtyard(fp: Node) -> tuple[tuple[tuple[float, float], ...], ...]:
    """The footprint's courtyard as polylines, in its own frame."""
    out: list[tuple[tuple[float, float], ...]] = []
    for head in ("fp_line", "fp_rect", "fp_poly", "fp_circle", "fp_arc"):
        for node in fp.all(head):
            layer = node.first("layer")
            if not layer or not layer.atoms() or layer.atom() not in _COURTYARD_LAYERS:
                continue
            pts = _drawing_points(node, _COURTYARD_SAGITTA_MM)
            if len(pts) >= 2:
                out.append(tuple(pts))
    return tuple(out)


_MARK_LAYERS = ("F.SilkS", "B.SilkS", "F.Fab", "B.Fab")
# A dot, not a drawn outline: a round body or a mounting ring is larger.
MAX_MARK_RADIUS_MM = 0.5


def _marks(fp: Node) -> tuple[tuple[float, float], ...]:
    """The centres of the footprint's small circles on its silkscreen and
    fab layers, in its own frame: where it marks pin 1 or its polarity."""
    out = []
    for node in fp.all("fp_circle"):
        layer = node.first("layer")
        if not layer or not layer.atoms() or layer.atom() not in _MARK_LAYERS:
            continue
        c, e = _xy(node, "center"), _xy(node, "end")
        if c and e and math.hypot(e[0] - c[0], e[1] - c[1]) <= MAX_MARK_RADIUS_MM:
            out.append(c)
    return tuple(out)


def placement(fp: Node) -> tuple[float, float, float] | None:
    """Where a board's footprint sits: (x, y, rotation in degrees), or None
    when the file does not say.

    KiCad 9 and 10 write (at X Y R), R left out when it is 0. KiCad 11
    writes (transform (translate X Y) (rotate R) (scale SX SY)), and the
    side stays in (layer ...): a part flipped to the back still has
    (scale 1 1). A footprint scaled any other way is drawn at a size no
    reader here computes, so it is refused, not measured wrong."""
    at = fp.first("at")
    if at is not None:
        atoms = at.atoms()
        if len(atoms) < 2:
            return None
        rot = float(atoms[2]) if len(atoms) > 2 else 0.0
        return float(atoms[0]), float(atoms[1]), rot
    transform = fp.first("transform")
    if transform is None:
        return None
    scale = transform.first("scale")
    if scale is not None and any(float(a) != 1.0 for a in scale.atoms()):
        ref = fp.properties().get("Reference") or (fp.atom() if fp.atoms() else "?")
        raise ForgeError(
            f"footprint {ref} is scaled ({' '.join(scale.atoms())}); kforge reads "
            "only footprints at their own size (scale 1 1)"
        )
    translate = transform.first("translate")
    rotate = transform.first("rotate")
    xy = translate.atoms() if translate is not None else []
    if len(xy) < 2:
        return None
    turn = rotate.atoms() if rotate is not None else []
    return float(xy[0]), float(xy[1]), float(turn[0]) if turn else 0.0


def _part(fp: Node, names: dict[str, str]) -> Part | None:
    props = fp.properties()
    ref = props.get("Reference")
    if not ref:
        return None
    at = placement(fp)
    layer = fp.first("layer")
    attr = fp.first("attr")
    attrs = attr.atoms() if attr else []
    return Part(
        ref=ref,
        value=props.get("Value"),
        mpn=pick(props, MPN_KEYS),
        lcsc=lcsc_number(pick(props, LCSC_KEYS), ref),
        manufacturer=pick(props, MANUFACTURER_KEYS),
        footprint=fp.atom() if fp.atoms() else None,
        x_mm=at[0] if at else 0.0,
        y_mm=at[1] if at else 0.0,
        rotation_deg=at[2] if at else 0.0,
        side={"F.Cu": "F", "B.Cu": "B"}.get(layer.atom() if layer else ""),
        in_bom="exclude_from_bom" not in attrs and "board_only" not in attrs,
        exclude_from_pos="exclude_from_pos_files" in attrs,
        dnp="dnp" in attrs,
        locked=(lock := fp.first("locked")) is not None and lock.atoms() == ["yes"],
        lands=_lands(fp, names),
        models=tuple(_model(m) for m in fp.all("model") if m.atoms()),
        courtyard=_courtyard(fp),
        marks=_marks(fp),
        mask_margin_mm=_mask_margin(fp),
    )


def _fitted(part: Part) -> bool:
    """Bought or placed: a line in the BOM or in the placement file."""
    return part.in_bom or not part.exclude_from_pos


def _parts(root: Node, path: Path) -> dict[str, Part]:
    """Every footprint, by reference.

    References must be one to one for anything bought or placed: two
    footprints both called R1 would leave one BOM line and one placement
    line where the board has two parts, and nothing downstream could tell.
    So that is refused here, where every command reads the board, not left
    to a gate that may not have been run.

    Footprints that are neither bought nor placed may share a reference:
    real boards carry mounting holes and test pads all still called REF**.
    Each is kept, the repeats under REF**#2 and so on, so their holes and
    pads still reach the checks that measure them.
    """
    names = _net_names(root)
    seen: dict[str, list[Part]] = {}
    for fp in root.all("footprint"):
        part = _part(fp, names)
        if part is None:
            if fp.first("pad") is None:
                continue  # a drawing: nothing to buy, place or measure
            at = placement(fp)
            where = f"({at[0]:g}, {at[1]:g})" if at else "an unknown place"
            raise ForgeError(
                f"{path}: footprint {fp.atom() if fp.atoms() else '?'} at {where} "
                "has pads and no reference; give it one in KiCad"
            )
        seen.setdefault(part.ref, []).append(part)

    parts: dict[str, Part] = {}
    for ref, same in seen.items():
        if len(same) > 1 and any(_fitted(p) for p in same):
            at = " and ".join(f"({p.x_mm:g}, {p.y_mm:g})" for p in same)
            raise ForgeError(
                f"{path}: {len(same)} footprints are both {ref}, at {at}. The BOM "
                "and placement file can hold one part per reference; annotate "
                "the board so each has its own"
            )
        for n, part in enumerate(same, start=1):
            parts[ref if n == 1 else f"{ref}#{n}"] = part
    return parts


def _xyz(parent: Node | None, default: float) -> tuple[float, float, float]:
    """A model's (scale (xyz X Y Z)) or (offset (xyz X Y Z)), or `default` on
    all three axes when the model has none."""
    xyz = parent.first("xyz") if parent else None
    if xyz is None:
        return (default, default, default)
    atoms = xyz.atoms()[:3]
    if len(atoms) != 3:
        raise ForgeError(
            f"a 3D model's ({parent.head if parent else ''} (xyz ...)) is not X Y Z"
        )
    x, y, z = (float(v) for v in atoms)
    return (x, y, z)


def _model(node: Node) -> Model3d:
    factors = _xyz(node.first("scale"), 1.0)
    moved = _xyz(node.first("offset"), 0.0)
    return Model3d(path=node.atom(), scale=factors, offset=moved)


def _copper_layers(root: Node) -> tuple[str, ...]:
    layers = root.first("layers")
    if layers is None:
        return ()
    copper = []
    for entry in layers.items:
        if not isinstance(entry, Node):
            continue
        # Real KiCad output: `(0 "F.Cu" signal)` / `(4 "In1.Cu" power "GND")`.
        # The leading numeric layer index is parsed as the node's head, so
        # `.atoms()` yields [name, type, ...net-name-for-power-planes...].
        a = entry.atoms()
        if len(a) >= 2 and a[1] in _COPPER_TYPES:
            copper.append(a[0])
    return tuple(copper)


def _layer_names(root: Node) -> dict[str, str]:
    """Each copper layer KiCad shows by a name of its own, by its standard
    name: `(0 "F.Cu" signal "Top")` is {"F.Cu": "Top"}."""
    layers = root.first("layers")
    if layers is None:
        return {}
    out = {}
    for entry in layers.items:
        if isinstance(entry, Node):
            a = entry.atoms()
            if len(a) >= 3 and a[1] in _COPPER_TYPES and a[2] != a[0]:
                out[a[0]] = a[2]
    return out


def _copper_finish(root: Node) -> str | None:
    setup = root.first("setup")
    stackup = setup.first("stackup") if setup else None
    finish = stackup.first("copper_finish") if stackup else None
    return finish.atom() if finish and finish.atoms() else None


def _copper_thickness(root: Node) -> dict[str, float]:
    setup = root.first("setup")
    stackup = setup.first("stackup") if setup else None
    if stackup is None:
        return {}
    out = {}
    for layer in stackup.all("layer"):
        kind = layer.first("type")
        thickness = layer.first("thickness")
        if not layer.atoms() or not kind or not kind.atoms():
            continue
        if kind.atom() != "copper" or not thickness or not thickness.atoms():
            continue
        out[layer.atom()] = float(thickness.atom())
    return out


def _gaps(root: Node) -> tuple[tuple[Ply, ...], ...]:
    """The dielectric between each pair of neighbouring copper layers. A
    dielectric's further sublayers follow a bare `addsublayer` word, each
    with its own thickness and Er, and share the layer's type."""
    setup = root.first("setup")
    stackup = setup.first("stackup") if setup else None
    if stackup is None:
        return ()
    gaps: list[list[Ply]] = []
    for layer in stackup.all("layer"):
        kind_node = layer.first("type")
        kind = kind_node.atom() if kind_node and kind_node.atoms() else ""
        if kind == "copper":
            gaps.append([])
            continue
        if kind not in ("core", "prepreg") or not gaps:
            continue
        sheets: list[list[Node]] = [[]]
        for item in layer.items:
            if item == "addsublayer":
                sheets.append([])
            elif isinstance(item, Node):
                sheets[-1].append(item)
        for sheet in sheets:
            t = next((n for n in sheet if n.head == "thickness" and n.atoms()), None)
            er = next((n for n in sheet if n.head == "epsilon_r" and n.atoms()), None)
            if t is not None:
                gaps[-1].append(
                    Ply(kind, float(t.atom()), float(er.atom()) if er else None)
                )
    # The last copper layer opens no gap.
    return tuple(tuple(g) for g in gaps[:-1])


def _board_thickness(root: Node) -> float | None:
    general = root.first("general")
    thickness = general.first("thickness") if general else None
    return float(thickness.atom()) if thickness and thickness.atoms() else None


def _is_edge_cuts(node: Node) -> bool:
    layer = node.first("layer")
    return bool(layer and layer.atoms() and layer.atom() == "Edge.Cuts")


def _board_point(fp: Node, x: float, y: float) -> tuple[float, float]:
    """A point of a footprint's own frame on the board, moved the way
    kforge.model.vias.absolute_point moves a pad."""
    x0, y0, rot = placement(fp) or (0.0, 0.0, 0.0)
    rad = math.radians(-rot)
    cos_r, sin_r = math.cos(rad), math.sin(rad)
    return x0 + x * cos_r - y * sin_r, y0 + x * sin_r + y * cos_r


def _to_board(fp: Node, x: float, y: float) -> Node:
    """A point of a footprint's own frame as a board-frame (xy X Y) node."""
    bx, by = _board_point(fp, x, y)
    return Node("xy", [repr(bx), repr(by)])


def _footprint_drawing(fp: Node, node: Node, head: str) -> Node:
    """A footprint's fp_* drawing as the board's gr_* `head`, every point
    moved to the board frame. A rectangle becomes a gr_poly: turned with
    its footprint, it need not be square to the board any more."""
    if node.head == "fp_rect":
        a, b = _xy(node, "start"), _xy(node, "end")
        corners = [a, (b[0], a[1]), b, (a[0], b[1])] if a and b else []
        pts = Node("pts", [_to_board(fp, *c) for c in corners])
        return Node("gr_poly", [pts, Node("layer", ["Edge.Cuts"])])
    items: list = []
    for child in node.items:
        if isinstance(child, Node) and child.head in ("start", "mid", "end", "center"):
            xy = _xy(node, child.head)
            items.append(Node(child.head, _to_board(fp, *xy).items) if xy else child)
        elif isinstance(child, Node) and child.head == "pts":
            points = [xy for xy in child.all("xy") if len(xy.atoms()) >= 2]
            items.append(
                Node(
                    "pts",
                    [
                        _to_board(fp, float(xy.atom(0)), float(xy.atom(1)))
                        for xy in points
                    ],
                )
            )
        else:
            items.append(child)
    return Node(head, items)


def _edge_drawings(root: Node, head: str) -> list[Node]:
    """Every Edge.Cuts drawing of one kind ("gr_line", ...) in board
    coordinates: the board's own, and those drawn inside footprints. A
    board's outline, a slot or a cutout is often a mechanical footprint,
    and read as nothing it left PCB-OUTLINE with no outline at all and the
    edge-distance checks blind to it. A footprint's rectangles are read
    with gr_poly (_footprint_drawing)."""
    out = [n for n in root.all(head) if _is_edge_cuts(n)]
    if head == "gr_rect":
        return out
    own = ("fp_poly", "fp_rect") if head == "gr_poly" else ("fp_" + head[3:],)
    for fp in root.all("footprint"):
        for h in own:
            out += [
                _footprint_drawing(fp, n, head) for n in fp.all(h) if _is_edge_cuts(n)
            ]
    return out


def _circle_bbox_points(node: Node) -> list[tuple[float, float]]:
    center, end = node.first("center"), node.first("end")
    if not center or not end or len(center.atoms()) < 2 or len(end.atoms()) < 2:
        return []
    cx, cy = float(center.atom(0)), float(center.atom(1))
    ex, ey = float(end.atom(0)), float(end.atom(1))
    r = ((ex - cx) ** 2 + (ey - cy) ** 2) ** 0.5
    return [(cx - r, cy - r), (cx + r, cy + r)]


def _arc_extremes(node: Node) -> list[tuple[float, float]]:
    """The points of an arc's circle due east, north, west and south that
    lie on the arc itself: its start, mid and end alone can all miss the
    furthest point, and on a round board that cut 1.6 mm off the outline's
    bounding box."""
    s, m, e = _xy(node, "start"), _xy(node, "mid"), _xy(node, "end")
    arc = _arc_from_three_points(s, m, e) if s and m and e else None
    if arc is None:
        return []
    turn = 2 * math.pi
    out = []
    for k in range(4):
        t = k * math.pi / 2
        if arc.counter_clockwise:
            on_arc = (t - arc.start_rad) % turn <= (arc.end_rad - arc.start_rad) % turn
        else:
            on_arc = (arc.start_rad - t) % turn <= (arc.start_rad - arc.end_rad) % turn
        if on_arc:
            out.append(
                (arc.cx_mm + arc.r_mm * math.cos(t), arc.cy_mm + arc.r_mm * math.sin(t))
            )
    return out


def _outline_points(node: Node) -> list[tuple[float, float]]:
    if node.head == "gr_circle":
        return _circle_bbox_points(node)
    out = _arc_extremes(node) if node.head == "gr_arc" else []
    for child_head in ("start", "end", "mid"):
        c = node.first(child_head)
        if c and len(c.atoms()) >= 2:
            out.append((float(c.atom(0)), float(c.atom(1))))
    pts = node.first("pts")
    if pts:
        for xy in pts.all("xy"):
            if len(xy.atoms()) >= 2:
                out.append((float(xy.atom(0)), float(xy.atom(1))))
    return out


def _xy(node: Node, head: str) -> tuple[float, float] | None:
    c = node.first(head)
    if not c or len(c.atoms()) < 2:
        return None
    return float(c.atom(0)), float(c.atom(1))


def _arc_from_three_points(
    s: tuple[float, float], m: tuple[float, float], e: tuple[float, float]
) -> EdgeArc | None:
    """KiCad stores an arc as start/mid/end. Everything a distance query needs
    - centre, radius, which way it sweeps - is the circumcircle of those three
    points. Collinear points have no circumcircle and are returned as None for
    the caller to treat as a straight segment."""
    (x1, y1), (x2, y2), (x3, y3) = s, m, e
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return None
    ux = (
        (x1 * x1 + y1 * y1) * (y2 - y3)
        + (x2 * x2 + y2 * y2) * (y3 - y1)
        + (x3 * x3 + y3 * y3) * (y1 - y2)
    ) / d
    uy = (
        (x1 * x1 + y1 * y1) * (x3 - x2)
        + (x2 * x2 + y2 * y2) * (x1 - x3)
        + (x3 * x3 + y3 * y3) * (x2 - x1)
    ) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a_s = math.atan2(y1 - uy, x1 - ux)
    a_m = math.atan2(y2 - uy, x2 - ux)
    a_e = math.atan2(y3 - uy, x3 - ux)
    two_pi = 2 * math.pi
    ccw = ((a_m - a_s) % two_pi) <= ((a_e - a_s) % two_pi)
    return EdgeArc(ux, uy, r, a_s, a_e, ccw)


def _edge_geometry(root: Node) -> tuple[tuple, tuple]:
    """Every Edge.Cuts drawing as segments and arcs, kept as drawn.

    BoardOutline collapses all of this to a bounding box, which is fine for
    "is this part on the board" and useless for "how far is it from the edge"
    - on a panel of circular boards the box is a different shape entirely.
    """
    segments: list[EdgeSegment] = []
    arcs: list[EdgeArc] = []
    for node in _edge_drawings(root, "gr_line"):
        if _is_edge_cuts(node):
            a, b = _xy(node, "start"), _xy(node, "end")
            if a and b:
                segments.append(EdgeSegment(a[0], a[1], b[0], b[1]))
    for node in _edge_drawings(root, "gr_arc"):
        if not _is_edge_cuts(node):
            continue
        a, m, b = _xy(node, "start"), _xy(node, "mid"), _xy(node, "end")
        if not (a and m and b):
            continue
        arc = _arc_from_three_points(a, m, b)
        if arc is None:  # collinear: a straight line wearing an arc's clothes
            segments.append(EdgeSegment(a[0], a[1], b[0], b[1]))
        else:
            arcs.append(arc)
    for node in _edge_drawings(root, "gr_circle"):
        if not _is_edge_cuts(node):
            continue
        c, e = _xy(node, "center"), _xy(node, "end")
        if c and e:
            r = math.hypot(e[0] - c[0], e[1] - c[1])
            arcs.append(EdgeArc(c[0], c[1], r, 0.0, 0.0, True, full=True))
    for node in _edge_drawings(root, "gr_rect"):
        if not _is_edge_cuts(node):
            continue
        a, b = _xy(node, "start"), _xy(node, "end")
        if a and b:
            xs, ys = (a[0], b[0]), (a[1], b[1])
            corners = [
                (min(xs), min(ys)),
                (max(xs), min(ys)),
                (max(xs), max(ys)),
                (min(xs), max(ys)),
            ]
            for i in range(4):
                p, q = corners[i], corners[(i + 1) % 4]
                segments.append(EdgeSegment(p[0], p[1], q[0], q[1]))
    for node in _edge_drawings(root, "gr_poly"):
        if not _is_edge_cuts(node):
            continue
        pts = _outline_points(node)
        for i in range(len(pts) - 1):
            segments.append(
                EdgeSegment(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1])
            )
        if len(pts) > 2:
            segments.append(EdgeSegment(pts[-1][0], pts[-1][1], pts[0][0], pts[0][1]))
    return tuple(segments), tuple(arcs)


def _board_outline(root: Node) -> BoardOutline | None:
    points: list[tuple[float, float]] = []
    for head in _EDGE_CUTS_GRAPHICS:
        for node in _edge_drawings(root, head):
            points.extend(_outline_points(node))
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return BoardOutline(min(xs), min(ys), max(xs), max(ys))


def _vias(root: Node) -> tuple[Via, ...]:
    names = _net_names(root)
    out = []
    for v in root.all("via"):
        tent_front, tent_back = _via_tenting(v.first("tenting"))
        at, drill = v.first("at"), v.first("drill")
        if not at or len(at.atoms()) < 2:
            continue
        # KiCad 10 writes the type as a bare word after the head - `(via micro`,
        # `(via blind`, `(via buried` - and nothing at all for a through via.
        kind = v.atom() if v.atoms() else "through"
        layers, size = v.first("layers"), v.first("size")
        span = layers.atoms() if layers else []
        out.append(
            Via(
                x_mm=float(at.atom(0)),
                y_mm=float(at.atom(1)),
                drill_mm=float(drill.atom(0)) if drill and drill.atoms() else 0.0,
                kind=kind,
                top_layer=span[0] if span else "F.Cu",
                bottom_layer=span[-1] if span else "B.Cu",
                size_mm=float(size.atom(0)) if size and size.atoms() else 0.0,
                net=_net(v.first("net"), names),
                tented_front=tent_front,
                tented_back=tent_back,
            )
        )
    return tuple(out)


def _side_says(node: Node, side: str) -> bool | None:
    """(front yes), (front no) or (front none): tented, not, or not said."""
    said = node.first(side)
    if said is None or not said.atoms():
        return None
    return {"yes": True, "no": False}.get(said.atom())


def _via_tenting(node: Node | None) -> tuple[bool | None, bool | None]:
    """A via's own (tenting ...) as (front, back), None where it takes the
    board's. KiCad 10 writes (tenting (front yes) (back none)). KiCad 9
    listed the sides it tents, (tenting front), and pcbnew 10 reads a side
    it leaves out as the board's, not as untented (checked by loading one)."""
    if node is None:
        return None, None
    words = node.atoms()
    if words:
        return ("front" in words) or None, ("back" in words) or None
    return _side_says(node, "front"), _side_says(node, "back")


def _board_tenting(root: Node) -> tuple[bool, bool]:
    """The board's (setup (tenting ...)) as (front, back). KiCad 9 listed
    the sides it tents, (tenting front back), and a side left out is not
    tented; KiCad 10 writes (tenting (front yes) (back yes)). With neither,
    both faces are tented, KiCad's own default."""
    setup = root.first("setup")
    node = setup.first("tenting") if setup else None
    if node is None:
        return True, True
    words = node.atoms()
    if words:
        return "front" in words, "back" in words
    front, back = _side_says(node, "front"), _side_says(node, "back")
    return front is not False, back is not False


def _mask_expansion(root: Node) -> float:
    """The board's (setup (pad_to_mask_clearance ...)), 0.0 without one."""
    setup = root.first("setup")
    node = setup.first("pad_to_mask_clearance") if setup else None
    return float(node.atom(0)) if node and node.atoms() else 0.0


def _tracks(root: Node) -> tuple[Track, ...]:
    """Every track, straight and curved, in file order of each kind. A
    curved one used to be skipped, so the narrowest track
    on a board could be one no gate had seen."""
    names = _net_names(root)
    out = []
    for seg in [*root.all("segment"), *root.all("arc")]:
        start, end, mid = seg.first("start"), seg.first("end"), seg.first("mid")
        width, layer, net_node = (
            seg.first("width"),
            seg.first("layer"),
            seg.first("net"),
        )
        if not start or not end or not width or not layer:
            continue
        if len(start.atoms()) < 2 or len(end.atoms()) < 2:
            continue
        if not width.atoms() or not layer.atoms():
            continue
        curved = seg.head == "arc" and mid is not None and len(mid.atoms()) >= 2
        out.append(
            Track(
                start_x_mm=float(start.atom(0)),
                start_y_mm=float(start.atom(1)),
                end_x_mm=float(end.atom(0)),
                end_y_mm=float(end.atom(1)),
                width_mm=float(width.atom()),
                layer=layer.atom(),
                net=_net(net_node, names),
                mid_x_mm=float(mid.atom(0)) if curved else None,
                mid_y_mm=float(mid.atom(1)) if curved else None,
            )
        )
    return tuple(out)


def _yes(node: Node | None) -> bool:
    return bool(node and node.atoms() and node.atom() == "yes")


def _via_protection_declared(root: Node) -> bool:
    setup = root.first("setup")
    if setup is None:
        return False
    plugging = setup.first("plugging")
    capping = setup.first("capping")
    if plugging is None or capping is None:
        return False
    return (
        _yes(plugging.first("front")) and _yes(plugging.first("back")) and _yes(capping)
    )


def _zone_net(zone: Node) -> str | None:
    """A zone's net NAME. KiCad 8+ writes `(net "/GND")`, but KiCad 7 and
    earlier write the net ordinal there - `(net 2)` - and carry the name in
    a separate `(net_name "/GND")`. Net numbers are reassigned on every
    netlist import, so a finding keyed on one silently stops matching (or
    starts matching a different net), and "zone 2 was never poured" tells
    the reader nothing. Prefer the name wherever the file carries one."""
    name_node = zone.first("net_name")
    if name_node and name_node.atoms():
        return name_node.atom()
    net_node = zone.first("net")
    return net_node.atom() if net_node and net_node.atoms() else None


def _zones(root: Node) -> tuple[FilledZone, ...]:
    """One FilledZone per `(filled_polygon ...)` block, read straight off
    its own `(layer ...)` child rather than the parent zone's `(layer)`/
    `(layers)` declaration - simpler, and correct for both the
    single-layer and multi-layer zone shapes without needing to
    cross-reference them. A zone with `(fill ...)` and no filled_polygon
    children (legitimately unfilled - see the design doc) contributes
    nothing, not an error."""
    out = []
    for zone in root.all("zone"):
        net = _zone_net(zone)
        for fp in zone.all("filled_polygon"):
            layer_node = fp.first("layer")
            pts_node = fp.first("pts")
            if not layer_node or not layer_node.atoms() or not pts_node:
                continue
            points = tuple(
                (float(xy.atom(0)), float(xy.atom(1)))
                for xy in pts_node.all("xy")
                if len(xy.atoms()) >= 2
            )
            if len(points) < 3:
                continue
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            out.append(
                FilledZone(
                    net=net,
                    layer=layer_node.atom(),
                    points=points,
                    min_x_mm=min(xs),
                    min_y_mm=min(ys),
                    max_x_mm=max(xs),
                    max_y_mm=max(ys),
                )
            )
    return tuple(out)


def _zone_outlines(root: Node) -> tuple[ZoneOutline, ...]:
    """One ZoneOutline per `(zone ...)`, read from what the zone DECLARES -
    its layer set, whether its fill is switched on, whether it is a rule
    area - rather than from what was poured into it. _zones() answers "what
    copper is there"; this answers "what copper was asked for", and the gap
    between the two is a board that was never poured."""
    out = []
    for zone in root.all("zone"):
        layers_node = zone.first("layers") or zone.first("layer")
        layers = tuple(layers_node.atoms()) if layers_node else ()
        filled = frozenset(
            layer.atom()
            for fp in zone.all("filled_polygon")
            if (layer := fp.first("layer")) and layer.atoms()
        )
        uuid_node = zone.first("uuid") or zone.first("tstamp")
        name = zone.first("name")
        out.append(
            ZoneOutline(
                net=_zone_net(zone),
                layers=layers,
                is_filled=_yes(zone.first("fill")),
                is_keepout=zone.first("keepout") is not None,
                filled_layers=filled,
                uuid=uuid_node.atom() if uuid_node and uuid_node.atoms() else "",
                name=name.atom() if name and name.atoms() else "",
                outline=tuple(
                    tuple(
                        (float(xy.atom(0)), float(xy.atom(1)))
                        for xy in pts.all("xy")
                        if len(xy.atoms()) >= 2
                    )
                    for polygon in zone.all("polygon")
                    if (pts := polygon.first("pts")) is not None
                ),
                forbids=_forbids(zone),
            )
        )
    return tuple(out)


def _forbids(zone: Node) -> frozenset[str]:
    keepout = zone.first("keepout")
    if keepout is None:
        return frozenset()
    return frozenset(
        name
        for name in ("tracks", "vias", "pads", "copperpour", "footprints")
        if (n := keepout.first(name)) is not None
        and n.atoms()
        and n.atom() == "not_allowed"
    )


def _rule_areas(root: Node) -> tuple[RuleArea, ...]:
    """Every rule area that forbids something, the board's own and those
    drawn inside footprints (a card socket's "card path")."""
    owners = [("", None, z) for z in root.all("zone")]
    # A footprint's own, moved onto the board when the file has them in
    # the footprint's frame.
    moved = _zones_in_footprint_frame(root)
    for fp in root.all("footprint"):
        ref = fp.properties().get("Reference", "")
        owners += [(ref, fp if moved else None, z) for z in fp.all("zone")]
    out = []
    for ref, frame, zone in owners:
        forbids = _forbids(zone)
        if not forbids:
            continue
        layers_node = zone.first("layers") or zone.first("layer")
        polygon = zone.first("polygon")
        pts = polygon.first("pts") if polygon else None
        if pts is None:
            continue
        points = tuple(
            (float(xy.atoms()[0]), float(xy.atoms()[1])) for xy in pts.all("xy")
        )
        if frame is not None:
            points = tuple(_board_point(frame, x, y) for x, y in points)
        if len(points) >= 3:
            layers = tuple(layers_node.atoms()) if layers_node else ()
            out.append(RuleArea(ref=ref, layers=layers, points=points, forbids=forbids))
    return tuple(out)


def load_pcb(path: Path) -> Design:
    root = parse_file(path)
    _check_version(root, path)
    d = Design(source=path, kind="pcb")
    d.stackup = Stackup(
        copper_layers=_copper_layers(root),
        copper_finish=_copper_finish(root),
        copper_thickness_mm=_copper_thickness(root),
        board_thickness_mm=_board_thickness(root),
        gaps=_gaps(root),
        layer_names=_layer_names(root),
    )
    d.outline = _board_outline(root)
    d.edge_segments, d.edge_arcs = _edge_geometry(root)
    d.vias = _vias(root)
    d.via_protection_declared = _via_protection_declared(root)
    d.tent_front, d.tent_back = _board_tenting(root)
    d.mask_expansion_mm = _mask_expansion(root)
    d.zones = _zones(root)
    d.zone_outlines = _zone_outlines(root)
    d.rule_areas = _rule_areas(root)
    d.tracks = _tracks(root)
    d.graphics = _graphics(root)
    d.parts = _parts(root, path)
    pro = path.with_suffix(".kicad_pro")
    if pro.exists():
        d.rules, d.severities = load_project_rules(pro)
    return d
