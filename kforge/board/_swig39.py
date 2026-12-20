"""The SWIG pcbnew implementation of kforge.board's plans.

Runs under KiCad's bundled Python 3.9 only: python3.9 _swig39.py PLAN REPORT MODE.
No modern syntax, no kforge imports; the plan and the report are plain JSON.
This is the one file in kforge that imports pcbnew.
"""

import json
import math
import os
import sys
import zlib

import pcbnew

MM = pcbnew.FromMM


def _layer(board, name):
    lid = board.GetLayerID(name)
    if lid < 0:
        raise SystemExit("unknown layer " + name)
    return lid


def _new_board(e):
    board = pcbnew.CreateEmptyBoard()
    if e.get("copper_layers"):
        board.SetCopperLayerCount(int(e["copper_layers"]))
    if e.get("thickness_nm"):
        board.GetDesignSettings().SetBoardThickness(int(e["thickness_nm"]))
    return board


def _frame_origin(board, plan):
    """Where the drawing frame's origin is on this board: the frame a sync
    recorded for it (kforge.board.project), or on a board from before one
    was recorded, the Drill/Place origin, which is where it used to be
    kept."""
    kept = plan.get("kept_frame")
    if kept:
        return pcbnew.VECTOR2I(int(kept[0]), int(kept[1]))
    return board.GetDesignSettings().GetAuxOrigin()


def _xy(p):
    return pcbnew.VECTOR2I(int(p[0]), int(p[1]))


def _load(e):
    nick, name = e["footprint"].split(":", 1)
    fp = pcbnew.FootprintLoad(e["lib_dir"], name)
    if fp is None:
        raise SystemExit("cannot load " + e["footprint"])
    fp.SetFPID(pcbnew.LIB_ID(nick, name))
    return fp


def _open(path):
    """The board, or one sentence: pcbnew hands back nothing for a file it
    cannot read, and the next line then failed on None."""
    board = pcbnew.LoadBoard(path)
    if board is None:
        raise SystemExit(
            "KiCad could not open " + os.path.basename(path) + " as a board"
        )
    return board


def _describe(board, fp, d):
    """Set what kforge says of the part (kforge.board.edits.Describe)."""
    if d["no_model"]:
        fp.Models().clear()
    fp.SetReference(d["ref"])
    fp.SetValue(d["value"])
    # Which schematic symbol this is. KiCad's Update PCB from Schematic
    # matches on it and cross-probing follows it.
    if d["path"]:
        fp.SetPath(pcbnew.KIID_PATH(d["path"]))
        fp.SetSheetname(d["sheet"])
        fp.SetSheetfile(d["sheet_file"])
    for key, value in d["fields"]:
        fp.SetField(key, value)
        # pcbnew adds a new field visible on the silkscreen at the origin;
        # netlist fields are data, as KiCad's own Update PCB treats them.
        fp.GetField(key).SetVisible(False)
    fp.SetDNP(bool(d["dnp"]))
    fp.SetExcludedFromBOM(bool(d["out_of_bom"]))
    fp.SetExcludedFromPosFiles(bool(d["out_of_pos"]))
    nets = dict(d["pads"])
    for pad in fp.Pads():
        name = nets.get(pad.GetNumber())
        if name:
            net = board.FindNet(name)
            if net is None:
                raise SystemExit("no net " + name + " for pad " + pad.GetNumber())
            pad.SetNet(net)
        else:
            pad.SetNetCode(0)


def _place(fp, p):
    if fp.IsFlipped() != bool(p["back"]):
        fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
    fp.SetPosition(_xy((p["x"], p["y"])))
    fp.SetOrientation(pcbnew.EDA_ANGLE(float(p["rotation"]), pcbnew.DEGREES_T))


def _keep_label(fp, old):
    """Put the new copy's reference label where the old one's was. Where a
    label sits is decided on the board, by kforge board labels or by hand,
    like where the part sits: the library's own spot put it back on its
    neighbours' pads (MRBP v3, 2026-10-17). Called once the new footprint
    stands where the old one does, since a label's place is kept relative
    to its footprint."""
    was, ref = old.Reference(), fp.Reference()
    ref.SetLayer(was.GetLayer())
    ref.SetVisible(was.IsVisible())
    ref.SetTextSize(was.GetTextSize())
    ref.SetTextThickness(was.GetTextThickness())
    ref.SetHorizJustify(was.GetHorizJustify())
    ref.SetVertJustify(was.GetVertJustify())
    ref.SetTextAngle(was.GetTextAngle())
    ref.SetPosition(was.GetPosition())


def _park(board, footprints, origin):
    """Put new parts that have no placement below the board outline, in
    rows, each clear of the last. They used to go to the frame's corner,
    all on one spot, and KiCad's DRC, which caps its findings per type,
    then had no room left to report the placed parts' own overlaps (MRBP
    v3, 2026-10-15). Off the board they are plainly not placed yet."""
    if not footprints:
        return
    edges = board.GetBoardEdgesBoundingBox()
    if edges.GetWidth() > 0:
        left, top, width = edges.GetLeft(), edges.GetBottom() + MM(5), edges.GetWidth()
    else:
        left, top, width = origin.x, origin.y + MM(5), 0
    width = max(width, MM(50))
    gap = MM(1)
    x, y, row = left, top, 0
    for fp in footprints:
        box = fp.GetBoundingBox(False)
        w, h = box.GetWidth(), box.GetHeight()
        if x > left and x + w > left + width:
            x, y, row = left, y + row + gap, 0
        at = fp.GetPosition()
        fp.SetPosition(
            pcbnew.VECTOR2I(x + at.x - box.GetLeft(), y + at.y - box.GetTop())
        )
        x += w + gap
        row = max(row, h)


def _add_footprint(board, e, by_uuid, doomed):
    """Load a footprint and put it on the board. On the board before
    anything else: pcbnew segfaults flipping a footprint that belongs to
    no board. Then flip, then place and orient."""
    fp = _load(e)
    board.Add(fp)
    old = by_uuid[e["replaces"]] if e["replaces"] else None
    if old is not None:
        if old.IsFlipped():
            fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        fp.SetPosition(old.GetPosition())
        fp.SetOrientation(old.GetOrientation())
        fp.SetLocked(old.IsLocked())  # a new copy of a part that stays
        fp.SetPath(old.GetPath())  # and is still the same symbol
        fp.SetSheetname(old.GetSheetname())
        fp.SetSheetfile(old.GetSheetfile())
        _keep_label(fp, old)
        doomed.append(old)
    else:
        fp.SetPosition(_xy(e["at"]))
    _describe(board, fp, e["describe"])
    if e["place"]:
        _place(fp, e["place"])
    return fp


def _add_shape(board, s):
    shape = pcbnew.PCB_SHAPE(board)
    shape.SetLayer(_layer(board, s["layer"]))
    shape.SetWidth(int(s["width"]))
    pts = [_xy(p) for p in s["points"]]
    if s["kind"] == "line":
        shape.SetShape(pcbnew.SHAPE_T_SEGMENT)
        shape.SetStart(pts[0])
        shape.SetEnd(pts[1])
    elif s["kind"] == "circle":
        shape.SetShape(pcbnew.SHAPE_T_CIRCLE)
        shape.SetCenter(pts[0])
        shape.SetEnd(pts[1])
    else:
        shape.SetShape(pcbnew.SHAPE_T_ARC)
        shape.SetArcGeometry(*pts)
    board.Add(shape)


def _layer_set(board, names):
    lset = pcbnew.LSET()
    for name in names:
        lset.AddLayer(_layer(board, name))
    return lset


def _add_zone(board, z):
    zone = pcbnew.ZONE(board)
    outline = zone.Outline()
    outline.NewOutline()
    for x, y in z["points"]:
        outline.Append(int(x), int(y))
    zone.SetZoneName(z["name"])
    if z["rule_area"]:
        forbid = set(z["forbid"])
        zone.SetIsRuleArea(True)
        zone.SetLayerSet(_layer_set(board, z["layers"]))
        zone.SetDoNotAllowTracks("tracks" in forbid)
        zone.SetDoNotAllowVias("vias" in forbid)
        zone.SetDoNotAllowPads("pads" in forbid)
        zone.SetDoNotAllowZoneFills("zones" in forbid)
        zone.SetDoNotAllowFootprints("footprints" in forbid)
    else:
        if z["priority"]:
            zone.SetAssignedPriority(int(z["priority"]))
        if z["full_pads"]:
            zone.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
        if len(z["layers"]) == 1:
            zone.SetLayer(_layer(board, z["layers"][0]))
        else:
            zone.SetLayerSet(_layer_set(board, z["layers"]))
        net = board.FindNet(z["net"])
        if net is None:
            raise SystemExit("no net " + z["net"] + " for " + z["name"])
        zone.SetNet(net)
        zone.SetLocalClearance(int(z["clearance"]))
        zone.SetThermalReliefGap(int(z["thermal_gap"]))
        zone.SetThermalReliefSpokeWidth(int(z["spoke"]))
    board.Add(zone)


def export_dsn(plan_path, report_path):
    """Write the board's Specctra DSN for the router, as KiCad exports it.
    Nothing on the board changes and nothing is saved: board route hands
    this a copy it has already prepared."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    if not pcbnew.ExportSpecctraDSN(board, plan["dsn"]):
        raise SystemExit("Specctra DSN export failed")
    with open(report_path, "w") as f:
        json.dump({}, f)


def import_ses(plan_path, report_path):
    """Apply the router's session to the board and save it: KiCad deletes
    the unlocked tracks and vias and adds the session's, and keeps locked
    ones as they are."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    if not pcbnew.ImportSpecctraSES(board, plan["ses"]):
        raise SystemExit("Specctra SES import failed")
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump({}, f)


def _around(center, start, stop):
    """Spots round center, nearest first: rings 0.05 mm apart, each tried
    every 0.05 mm of its length, so no spot is more than about 0.035 mm
    from one tried. Sixteen angles a ring, 0.1 mm apart, stepped over a
    clear pocket 0.2 by 0.14 mm beside a pad (dyad.ink, 2026-12-13)."""
    step = MM(0.05)
    d = start
    while d <= stop:
        n = max(16, math.ceil(2 * math.pi * d / step))
        for k in range(n):
            a = 2 * math.pi * k / n
            yield pcbnew.VECTOR2I(
                int(center.x + d * math.cos(a)), int(center.y + d * math.sin(a))
            )
        d += step


def apply(plan_path, report_path):
    """Carry out kforge.board.edits' primitives, in order, in one save.
    Every item an edit names is looked up before any is changed, so a
    missing one leaves the board as it was. Footprints are removed last:
    removing one corrupts SWIG's type registry for the rest of the
    process, and the next SetText on any field fails."""
    with open(plan_path) as f:
        plan = json.load(f)
    edits = plan["edits"]
    if edits and edits[0]["op"] == "new_board":
        board, edits = _new_board(edits[0]), edits[1:]
    else:
        board = _open(plan["pcb"])
    by_uuid = {}
    footprints = set()
    for fp in board.GetFootprints():
        by_uuid[fp.m_Uuid.AsString()] = fp
        footprints.add(fp.m_Uuid.AsString())
    for item in (
        list(board.GetTracks()) + list(board.Zones()) + list(board.GetDrawings())
    ):
        by_uuid[item.m_Uuid.AsString()] = item
    for e in edits:
        if e["op"] not in _APPLY:
            raise SystemExit("kforge cannot apply an edit of kind " + e["op"])
        named = list(e.get("uuids", []))
        if e["op"] in ("update_footprint", "set_track", "set_via"):
            named.append(e["uuid"])
        if e["op"] == "add_footprint" and e["replaces"]:
            named.append(e["replaces"])
        for u in named:
            if u not in by_uuid:
                raise SystemExit("no track, via or zone " + u + " on the board")
    applied, doomed, made, parts = 0, [], {}, False
    for e in edits:
        op = e["op"]
        if op == "remove":
            for u in e["uuids"]:
                item = by_uuid.pop(u)
                if u in footprints:
                    doomed.append(item)
                else:
                    board.Delete(item)
        elif op == "lock":
            for u in e["uuids"]:
                by_uuid[u].SetLocked(e["locked"])
        elif op == "set_origin":
            ds = board.GetDesignSettings()
            ds.SetAuxOrigin(_xy((e["x"], e["y"])))
            ds.SetGridOrigin(_xy((e["x"], e["y"])))
        elif op == "set_layer_type":
            if e["kind"] != "power":
                raise SystemExit("kforge cannot type a layer " + e["kind"])
            board.SetLayerType(_layer(board, e["layer"]), pcbnew.LT_POWER)
        elif op == "enable_layers":
            on = board.GetEnabledLayers()
            for name in e["layers"]:
                on.AddLayer(_layer(board, name))
            board.SetEnabledLayers(on)
        elif op == "add_nets":
            for name in e["names"]:
                if board.FindNet(name) is None:
                    board.Add(pcbnew.NETINFO_ITEM(board, name))
        elif op == "add_footprint":
            made[e["describe"]["ref"]] = _add_footprint(board, e, by_uuid, doomed)
            parts = True
        elif op == "update_footprint":
            fp = by_uuid[e["uuid"]]
            _describe(board, fp, e["describe"])
            if e["place"]:
                _place(fp, e["place"])
            parts = True
        elif op == "park":
            _park(board, [made[r] for r in e["refs"]], _xy(e["origin"]))
        elif op == "add_shape":
            _add_shape(board, e)
        elif op == "add_zone":
            _add_zone(board, e)
        elif op == "add_track":
            _add_track(board, e)
        elif op == "add_via":
            _add_via(board, e)
        elif op == "set_track":
            t = by_uuid[e["uuid"]]
            if t.GetClass() != "PCB_TRACK":
                raise SystemExit(e["uuid"] + " is not a straight track")
            t.SetStart(_xy(e["start"]))
            t.SetEnd(_xy(e["end"]))
            t.SetWidth(int(e["width"]))
        elif op == "set_via":
            v = by_uuid[e["uuid"]]
            if v.GetClass() != "PCB_VIA":
                raise SystemExit(e["uuid"] + " is not a via")
            v.SetPosition(_xy(e["at"]))
            v.SetWidth(int(e["width"]))
            v.SetDrill(int(e["drill"]))
        applied += 1
    for fp in doomed:
        board.Remove(fp)
    if parts or doomed:
        board.BuildConnectivity()
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump({"applied": applied}, f)


_APPLY = (
    "remove", "lock", "set_origin", "set_layer_type", "enable_layers",
    "add_nets", "add_footprint", "update_footprint", "park", "add_shape",
    "add_zone", "add_track", "set_track", "set_via", "add_via",
)  # fmt: skip


def _add_track(board, e):
    """A straight track. board.Add puts it first among the tracks, as every
    step that added tracks did, so the ids it is given follow as they did."""
    net = board.FindNet(e["net"])
    if net is None:
        raise SystemExit("no net " + e["net"] + " on the board")
    t = pcbnew.PCB_TRACK(board)
    t.SetStart(_xy(e["start"]))
    t.SetEnd(_xy(e["end"]))
    t.SetWidth(int(e["width"]))
    t.SetLayer(_layer(board, e["layer"]))
    t.SetNet(net)
    t.SetLocked(bool(e.get("locked")))
    board.Add(t)


def _add_via(board, e):
    """A through via, its one ring on every copper layer. board.Add puts
    it first among the tracks, as _add_track does."""
    net = board.FindNet(e["net"])
    if net is None:
        raise SystemExit("no net " + e["net"] + " on the board")
    v = pcbnew.PCB_VIA(board)
    v.SetViaType(pcbnew.VIATYPE_THROUGH)
    v.SetPosition(_xy(e["at"]))
    v.SetDrill(int(e["drill"]))
    v.SetWidth(int(e["width"]))
    v.SetNet(net)
    v.SetLocked(bool(e.get("locked")))
    board.Add(v)


def _label_spots(box, lw, lh, gap):
    """Centres to try for a label lw by lh beside a part's box: above, below,
    left and right, sliding along each side, then one and two steps out."""
    cx, cy = box.Centre().x, box.Centre().y
    step = MM(0.5)
    for ring in range(3):
        out = gap + ring * step
        top = box.GetTop() - out - lh // 2
        bottom = box.GetBottom() + out + lh // 2
        left = box.GetLeft() - out - lw // 2
        right = box.GetRight() + out + lw // 2
        span_x = max(box.GetWidth() // 2, step)
        span_y = max(box.GetHeight() // 2, step)
        for k in range(5):
            for sign in (1, -1) if k else (1,):
                dx = sign * k * step
                if abs(dx) <= span_x + lw // 2:
                    yield cx + dx, top
                    yield cx + dx, bottom
                if abs(dx) <= span_y + lh // 2:
                    yield left, cy + dx
                    yield right, cy + dx


def copper(plan_path, report_path):
    """Each requested net's copper on one layer, merged and fractured as
    KiCad's connection-width DRC builds it (zone fill, tracks, vias and pads
    flashed there; kforge.model.necks), plus the board's DRC epsilon and
    arc error, which set how narrow a neck KiCad flags."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    ds = board.GetDesignSettings()
    arc = 5000  # ARC_HIGH_DEF: 0.005 mm, as the DRC converts each item
    sets = []
    for want in plan["sets"]:
        layer = board.GetLayerID(want["layer"])
        net = want["net"]
        poly = pcbnew.SHAPE_POLY_SET()
        # Footprint zones too, as the DRC's m_DRCCopperZones has them.
        zones = list(board.Zones())
        zones += [z for fp in board.GetFootprints() for z in fp.Zones()]
        items = [z for z in zones if not z.GetIsRuleArea() and z.IsOnLayer(layer)]
        for t in board.GetTracks():
            if t.GetClass() == "PCB_VIA":
                if t.FlashLayer(layer):
                    items.append(t)
            elif t.IsOnLayer(layer):
                items.append(t)
        items += [p for fp in board.GetFootprints() for p in fp.Pads()
                  if p.FlashLayer(layer)]  # fmt: skip
        for item in items:
            if item.GetNetname() == net:
                item.TransformShapeToPolygon(poly, layer, 0, arc, pcbnew.ERROR_OUTSIDE)
        poly.Fracture()
        chains = []
        for k in range(poly.OutlineCount()):
            o = poly.COutline(k)
            chains.append(
                [[o.CPoint(i).x, o.CPoint(i).y] for i in range(o.PointCount())]
            )
        sets.append({"net": net, "layer": want["layer"], "chains": chains})
    with open(report_path, "w") as f:
        json.dump(
            {"epsilon": ds.GetDRCEpsilon(), "max_error": ds.m_MaxError, "sets": sets}, f
        )


def layer_copper(plan_path, report_path):
    """All copper on each requested layer, merged as KiCad's copper-sliver
    DRC builds it (drc_test_provider_sliver_checker.cpp): every zone's fill,
    and every other item on the layer at ARC_LOW_DEF, error inside, then
    simplified. Only the outer outlines, which are all that check reads
    (kforge.model.slivers)."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    arc = 20000  # ARC_LOW_DEF: 0.02 mm
    footprints = list(board.GetFootprints())
    out = {}
    for name in plan["layers"]:
        layer = board.GetLayerID(name)
        poly = pcbnew.SHAPE_POLY_SET()
        zones = list(board.Zones()) + [z for fp in footprints for z in fp.Zones()]
        for z in zones:
            if not z.GetIsRuleArea() and z.IsOnLayer(layer):
                fill = z.GetFill(layer)
                if fill is not None:
                    poly.Append(fill)
        items = list(board.GetTracks()) + list(board.GetDrawings())
        for fp in footprints:
            items += list(fp.Pads()) + list(fp.GraphicalItems())
            items += [t for t in fp.GetFields() if t.IsVisible()]
        for item in items:
            if item.IsOnLayer(layer):
                item.TransformShapeToPolygon(poly, layer, 0, arc, pcbnew.ERROR_INSIDE)
        poly.Simplify()
        chains = []
        for k in range(poly.OutlineCount()):
            o = poly.COutline(k)
            chains.append(
                [[o.CPoint(i).x, o.CPoint(i).y] for i in range(o.PointCount())]
            )
        out[name] = chains
    with open(report_path, "w") as f:
        json.dump({"layers": out}, f)


def labels(plan_path, report_path):
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    height = MM(plan["height_mm"])
    gap = MM(plan["gap_mm"])
    edge = MM(plan["edge_mm"])
    outline = pcbnew.SHAPE_POLY_SET()
    board.GetBoardPolygonOutlines(outline, False)
    if outline.OutlineCount() == 0:
        # COutline(0) on an empty set takes pcbnew down with it.
        raise SystemExit(
            os.path.basename(plan["pcb"])
            + " has no closed outline on Edge.Cuts, and a label is kept inside"
            " the outline. Draw it first: kforge board sync --outline"
        )
    rim = outline.COutline(0)
    mask = board.GetDesignSettings().m_SolderMaskExpansion

    def area(fp):
        b = fp.GetBoundingBox(False)
        return b.GetWidth() * b.GetHeight()

    # Parts nobody fits (a fiducial, a test pad) take what room is left: the
    # label of a part someone has to find on the board comes first.
    footprints = sorted(
        board.GetFootprints(),
        key=lambda fp: (fp.IsExcludedFromBOM(), -area(fp), fp.GetReference()),
    )
    sides = {}
    for back in (False, True):
        silk = pcbnew.B_SilkS if back else pcbnew.F_SilkS
        cu = pcbnew.B_Cu if back else pcbnew.F_Cu
        pads = [
            p.GetEffectiveShape(cu)
            for fp in footprints for p in fp.Pads() if p.IsOnLayer(cu)
        ]  # fmt: skip
        art = [
            it.GetEffectiveShape()
            for fp in footprints for it in fp.GraphicalItems()
            if it.GetLayer() == silk and not (hasattr(it, "IsVisible") and not it.IsVisible())
        ] + [
            d.GetEffectiveShape() for d in board.GetDrawings() if d.GetLayer() == silk
        ]  # fmt: skip
        # Every pad on this side with the part it belongs to: a label must
        # end up nearer its own part's pads than anyone else's.
        owned = [
            (fp.GetReference(), p.GetBoundingBox())
            for fp in footprints for p in fp.Pads() if p.IsOnLayer(cu)
        ]  # fmt: skip
        sides[back] = {
            "silk": silk, "pads": pads, "art": art, "labels": [], "owned": owned,
        }  # fmt: skip

    def away(box, x, y):
        """How far a point is from a box; 0 inside it."""
        dx = max(box.GetLeft() - x, 0, x - box.GetRight())
        dy = max(box.GetTop() - y, 0, y - box.GetBottom())
        return math.hypot(dx, dy)

    def its_own(box, ref, side):
        """Is this label nearer its own part's pads than any other part's?
        One that is not names the wrong pad to whoever reads the board. A
        part with no pad on this side has nothing to be nearer to."""
        x, y = box.Centre().x, box.Centre().y
        own = [away(b, x, y) for r, b in side["owned"] if r == ref]
        if not own:
            return True
        nearest = min(own)
        return all(away(b, x, y) >= nearest for r, b in side["owned"] if r != ref)

    def inside(box):
        x0, y0, x1, y1 = box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom()
        n = 4
        for i in range(n + 1):
            for x, y in (
                (x0 + (x1 - x0) * i // n, y0), (x0 + (x1 - x0) * i // n, y1),
                (x0, y0 + (y1 - y0) * i // n), (x1, y0 + (y1 - y0) * i // n),
            ):  # fmt: skip
                q = pcbnew.VECTOR2I(int(x), int(y))
                if (
                    not outline.Contains(q)
                    or rim.SquaredDistance(q, True) < edge * edge
                ):
                    return False
        return True

    def clear(box, side):
        rect = pcbnew.SHAPE_RECT(box)
        if not inside(box):
            return False
        if any(sh.Collide(rect, gap + mask) for sh in side["pads"]):
            return False
        if any(sh.Collide(rect, gap) for sh in side["art"]):
            return False
        grown = pcbnew.BOX2I(box.GetPosition(), box.GetSize())
        grown.Inflate(gap)
        return not any(grown.Intersects(b) for b in side["labels"])

    placed, fab = 0, []
    for fp in footprints:
        ref = fp.Reference()
        back = fp.IsFlipped()
        side = sides[back]
        ref.SetVisible(True)
        ref.SetLayer(side["silk"])
        ref.SetTextSize(pcbnew.VECTOR2I(height, height))
        ref.SetTextThickness(MM(plan["thickness_mm"]))
        ref.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_CENTER)
        ref.SetVertJustify(pcbnew.GR_TEXT_V_ALIGN_CENTER)
        body = fp.GetBoundingBox(False)
        done = False
        for deg in (0.0, 90.0):
            ref.SetTextAngle(pcbnew.EDA_ANGLE(deg, pcbnew.DEGREES_T))
            ref.SetPosition(body.Centre())
            size = ref.GetBoundingBox()
            lw, lh = size.GetWidth(), size.GetHeight()
            for x, y in _label_spots(body, lw, lh, gap):
                ref.SetPosition(pcbnew.VECTOR2I(int(x), int(y)))
                box = ref.GetBoundingBox()
                if clear(box, side) and its_own(box, fp.GetReference(), side):
                    side["labels"].append(box)
                    placed += 1
                    done = True
                    break
            if done:
                break
        if not done:
            ref.SetTextAngle(pcbnew.EDA_ANGLE(0.0, pcbnew.DEGREES_T))
            ref.SetPosition(body.Centre())
            ref.SetLayer(pcbnew.B_Fab if back else pcbnew.F_Fab)
            fab.append(fp.GetReference())
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump({"placed": placed, "fab": sorted(fab)}, f)


def _nearest_axis(fp, ux, uy):
    """The unit vector along one of fp's own four axis directions that
    points most nearly along (ux, uy)."""
    a = math.radians(fp.GetOrientationDegrees())
    # KiCad's y runs down, so a part turned by +a has its x axis at -a.
    c, s = math.cos(a), -math.sin(a)
    axes = [(c, s), (-s, c), (-c, -s), (s, -c)]
    best = max(axes, key=lambda v: v[0] * ux + v[1] * uy)
    return (round(best[0], 12), round(best[1], 12))


def join(plan_path, report_path):
    """Pad n of src to pad n (or N+1-n) of dst: out, across, in."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    src = board.FindFootprintByReference(plan["src"])
    dst = board.FindFootprintByReference(plan["dst"])
    report = {"vias": 0, "tracks": 0, "unplaced": [], "error": ""}

    def numbered(fp):
        return {int(p.GetNumber()): p for p in fp.Pads() if p.GetNumber().isdigit()}

    a, b = numbered(src), numbered(dst)
    if sorted(a) != sorted(b):
        report["error"] = (
            f"{plan['src']} and {plan['dst']} have different numbered pads"
        )
    wanted = sorted(a)
    if plan.get("pads") and not report["error"]:
        wanted = [int(n) for n in plan["pads"]]
        missing = [n for n in wanted if n not in a]
        if missing:
            report["error"] = f"{plan['src']} has no pad {missing[0]}"
    pairs = []
    for n in wanted:
        if report["error"]:
            break
        m = max(a) + 1 - n if plan["mirror"] else n
        pa, pb = a[n], b[m]
        if pa.GetNetname() != pb.GetNetname():
            report["error"] = (
                f"{plan['src']}:{n} is on {pa.GetNetname()} but "
                f"{plan['dst']}:{m} is on {pb.GetNetname()}"
            )
        pairs.append((pa, pb))
    if not report["error"]:
        layer = board.GetLayerID(plan["layer"])
        lead, width = MM(plan["lead_mm"]), MM(plan["width_mm"])
        sa, sb = src.GetPosition(), dst.GetPosition()
        dx, dy = sb.x - sa.x, sb.y - sa.y
        d = math.hypot(dx, dy)
        if d == 0:
            raise SystemExit(
                plan["src"] + " and " + plan["dst"] + " are on the same spot,"
                " so there is no way from one to the other. Place them first"
            )
        ux, uy = dx / d, dy / d
        # Each lead leaves along its own part's axis nearest the way to the
        # other part, so it runs straight out of the pad; only the middle
        # run crosses any offset. Aimed at the other part's origin, a lead
        # sloped with any offset between the two (dyad.ink Rev B's hinge
        # flex, a 1.5 mm jog, 2026-12-14).
        ax, ay = _nearest_axis(src, ux, uy)
        bx, by = _nearest_axis(dst, -ux, -uy)
        for pa, pb in pairs:
            ca, cb = pa.GetPosition(), pb.GetPosition()
            la = pcbnew.VECTOR2I(round(ca.x + ax * lead), round(ca.y + ay * lead))
            lb = pcbnew.VECTOR2I(round(cb.x + bx * lead), round(cb.y + by * lead))
            for start, end in ((ca, la), (la, lb), (lb, cb)):
                t = pcbnew.PCB_TRACK(board)
                t.SetStart(start)
                t.SetEnd(end)
                t.SetWidth(width)
                t.SetLayer(layer)
                t.SetNet(pa.GetNet())
                board.Add(t)
                report["tracks"] += 1
        pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump(report, f)


MODES = {
    "export_dsn": export_dsn,
    "import_ses": import_ses,
    "apply": apply,
    "labels": labels,
    "join": join,
    "copper": copper,
    "layer_copper": layer_copper,
}


def _seed(plan_path, mode):
    """Make the ids KiCad gives new items follow from what the run starts
    from: the board as it is on disk, and the step.

    KiCad draws each new item's id at random, writes items in id order and
    exports them to the router in that order, so two syncs of the same
    netlist gave two boards that routed differently (MRBP v3, 2026-10-15).
    Freerouting itself repeats exactly given the same input. Seeding from
    the board's own bytes keeps the new ids clear of the ones it holds,
    which a fixed seed would hand out again on the next run.

    A step run on a copy it has prepared names the board it started from
    and its own name (seed_pcb, seed_step): board route imports the
    router's session into a copy, and its tracks get the ids they got when
    one pcbnew run did the whole import from the board itself."""
    with open(plan_path) as f:
        plan = json.load(f)
    pcb = plan.get("seed_pcb") or plan.get("pcb")
    seed = zlib.crc32(plan.get("seed_step", mode).encode())
    if pcb and os.path.exists(pcb):
        with open(pcb, "rb") as f:
            seed = zlib.crc32(f.read(), seed)
    pcbnew.KIID.SeedGenerator(seed)


if __name__ == "__main__":
    _mode = sys.argv[3]
    _seed(sys.argv[1], _mode)
    MODES[_mode](sys.argv[1], sys.argv[2])
    # Everything is saved and reported. pcbnew can segfault destroying a board
    # that carries filled zones at interpreter exit, so skip the teardown.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
