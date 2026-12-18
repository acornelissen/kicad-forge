"""The SWIG pcbnew implementation of kforge.board's plans.

Runs under KiCad's bundled Python 3.9 only: python3.9 _swig39.py PLAN REPORT.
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


def _new_board(create):
    board = pcbnew.CreateEmptyBoard()
    if create.get("copper_layers"):
        board.SetCopperLayerCount(int(create["copper_layers"]))
    if create.get("thickness_mm"):
        board.GetDesignSettings().SetBoardThickness(MM(float(create["thickness_mm"])))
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


def _frame(board, plan, created):
    """The drawing frame's origin in KiCad coordinates.

    It was kept in the Drill/Place origin alone, which is a setting of the
    person's: fab guides tell them to move it before exporting, and the
    next sync then redrew the outline and re-placed every part in the new
    frame while the tracks stayed. The origin is still set when the frame
    is first made, so drill and placement files start from the drawing's
    corner; after that it is theirs to move, and the frame is the one
    recorded."""
    ds = board.GetDesignSettings()
    origin = _frame_origin(board, plan)
    if created or (not plan.get("kept_frame") and origin.x == 0 and origin.y == 0):
        origin = pcbnew.VECTOR2I(MM(plan["frame"]["x0_mm"]), MM(plan["frame"]["y0_mm"]))
        ds.SetAuxOrigin(origin)
        ds.SetGridOrigin(origin)
    return origin


def _pt(origin, x, y):
    return pcbnew.VECTOR2I(origin.x + MM(x), origin.y - MM(y))


def _load(comp):
    nick, name = comp["footprint"].split(":", 1)
    fp = pcbnew.FootprintLoad(comp["lib_dir"], name)
    if fp is None:
        raise SystemExit("cannot load " + comp["footprint"])
    fp.SetFPID(pcbnew.LIB_ID(nick, name))
    return fp


def _own_exclusions(comp, cache):
    """What a part's library footprint says of itself: (out of the BOM, out
    of the position files). A test pad or a net tie excludes itself.

    Read from the library, not from the footprint on the board: that one
    carries whatever an earlier sync set, and telling the two apart is the
    point. One load per footprint name; the loaded footprint is kept alive
    in the cache because pcbnew misbehaves when one is freed mid-run.
    """
    key = comp["footprint"]
    if key not in cache:
        fp = _load(comp)
        cache[key] = (fp.IsExcludedFromBOM(), fp.IsExcludedFromPosFiles(), fp)
    return cache[key][:2]


def _open(path):
    """The board, or one sentence: pcbnew hands back nothing for a file it
    cannot read, and the next line then failed on None."""
    board = pcbnew.LoadBoard(path)
    if board is None:
        raise SystemExit(
            "KiCad could not open " + os.path.basename(path) + " as a board"
        )
    return board


def _describe(fp, comp, own):
    fp.SetReference(comp["ref"])
    fp.SetValue(comp["value"])
    # Which schematic symbol this is. KiCad's Update PCB from Schematic
    # matches on it and cross-probing follows it; without it every footprint
    # is unlinked. Only a netlist KiCad wrote can say, so any other leaves
    # the footprint pointing where it did.
    if comp.get("path"):
        fp.SetPath(pcbnew.KIID_PATH(comp["path"]))
        fp.SetSheetname(comp["sheet"])
        fp.SetSheetfile(comp["sheet_file"])
    for key, value in sorted(comp["fields"].items()):
        fp.SetField(key, value)
        # pcbnew adds a new field visible on the silkscreen at the origin;
        # netlist fields are data, as KiCad's own Update PCB treats them.
        fp.GetField(key).SetVisible(False)
    # Each exclusion is the library footprint's own (a test pad, a net tie)
    # or the netlist's, set both ways on every sync: only ever switching
    # them on left a part fitted again out of the position files for good.
    # A DNP part stays in the BOM, marked DNP, as KiCad's parity check
    # expects, but is not placed, so it is kept out of the position files.
    # A part out of the BOM is not bought, so it is not placed either:
    # KiCad's fiducial footprint excludes itself from the BOM alone, which
    # left it in the position files for PCB-CPL to refuse.
    own_bom, own_pos = own
    out_of_bom = bool(own_bom or comp["exclude_from_bom"])
    fp.SetDNP(bool(comp["dnp"]))
    fp.SetExcludedFromBOM(out_of_bom)
    fp.SetExcludedFromPosFiles(bool(own_pos or comp["dnp"] or out_of_bom))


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


def _nets(board, plan):
    names = sorted({n for pads in plan["pads"].values() for n in pads.values()})
    nets = {}
    for name in names:
        net = board.FindNet(name)
        if net is None:
            net = pcbnew.NETINFO_ITEM(board, name)
            board.Add(net)
        nets[name] = net
    return nets


def _shapes(board, plan, origin):
    targets = sorted({s["target"] for s in plan["shapes"]})
    for d in list(board.GetDrawings()):
        if d.GetLayerName() in targets:
            board.Remove(d)
    for s in plan["shapes"]:
        shape = pcbnew.PCB_SHAPE(board)
        shape.SetLayer(_layer(board, s["target"]))
        shape.SetWidth(MM(0.05) if s["target"] == "Edge.Cuts" else MM(0.1))
        if s["kind"] == "line":
            shape.SetShape(pcbnew.SHAPE_T_SEGMENT)
            shape.SetStart(_pt(origin, s["x1"], s["y1"]))
            shape.SetEnd(_pt(origin, s["x2"], s["y2"]))
        elif s["kind"] == "circle":
            shape.SetShape(pcbnew.SHAPE_T_CIRCLE)
            shape.SetCenter(_pt(origin, s["cx"], s["cy"]))
            shape.SetEnd(_pt(origin, s["cx"] + s["r"], s["cy"]))
        else:
            a0, a1 = math.radians(s["start_deg"]), math.radians(s["end_deg"])
            if a1 < a0:
                a1 += 2 * math.pi
            am = (a0 + a1) / 2
            cx, cy, r = s["cx"], s["cy"], s["r"]
            pts = [
                _pt(origin, cx + r * math.cos(a), cy + r * math.sin(a))
                for a in (a0, am, a1)
            ]
            shape.SetShape(pcbnew.SHAPE_T_ARC)
            shape.SetArcGeometry(*pts)
        board.Add(shape)


def _areas(board, plan, origin):
    """kforge's zones carry a kforge: name, so a re-sync replaces exactly them.
    Boards synced while the command was `forge` carry forge: names."""
    for z in list(board.Zones()):
        if z.GetZoneName().startswith(("kforge:", "forge:")):
            board.Delete(z)
    copper = pcbnew.LSET.AllCuMask(board.GetCopperLayerCount())
    fills = []
    for a in plan["areas"]:
        x0, y0, x1, y1 = a["box"]
        zone = pcbnew.ZONE(board)
        outline = zone.Outline()
        outline.NewOutline()
        # A loop drawn as a polygon (a parts keep-out) keeps its shape;
        # anything else is the box round it.
        corners = a.get("points") or ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        for x, y in corners:
            p = _pt(origin, x, y)
            outline.Append(p.x, p.y)
        if a["kind"] in ("plane", "pour"):
            zone.SetZoneName("kforge:" + a["kind"] + ":" + a["net"])
            if a["kind"] == "pour":
                # Over the planes, and pads joined whole, not by spokes: a
                # pour is there to carry current.
                zone.SetAssignedPriority(1)
                zone.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
            layers = [_layer(board, name) for name in a["layer"].split(",")]
            if len(layers) == 1:
                zone.SetLayer(layers[0])
            else:
                lset = pcbnew.LSET()
                for lid in layers:
                    lset.AddLayer(lid)
                zone.SetLayerSet(lset)
            net = board.FindNet(a["net"])
            if net is None:
                raise SystemExit("no net " + a["net"] + " for a " + a["kind"])
            zone.SetNet(net)
            zone.SetLocalClearance(MM(a["clearance_mm"]))
            zone.SetThermalReliefGap(MM(a["thermal_gap_mm"]))
            zone.SetThermalReliefSpokeWidth(MM(a["spoke_mm"]))
            fills.append(zone)
        elif a["kind"] == "parts":
            # Footprints out, copper in: tracks may run under an FPC.
            zone.SetZoneName("kforge:parts-keepout:" + a["name"])
            zone.SetIsRuleArea(True)
            outer = pcbnew.LSET()
            outer.AddLayer(pcbnew.F_Cu)
            outer.AddLayer(pcbnew.B_Cu)
            zone.SetLayerSet(outer)
            zone.SetDoNotAllowTracks(False)
            zone.SetDoNotAllowVias(False)
            zone.SetDoNotAllowPads(False)
            zone.SetDoNotAllowZoneFills(False)
            zone.SetDoNotAllowFootprints(True)
        else:
            zone.SetZoneName("kforge:keepout:" + a["name"])
            zone.SetIsRuleArea(True)
            zone.SetLayerSet(copper)
            zone.SetDoNotAllowTracks(True)
            zone.SetDoNotAllowVias(True)
            zone.SetDoNotAllowPads(True)
            zone.SetDoNotAllowZoneFills(True)
            zone.SetDoNotAllowFootprints(False)
        board.Add(zone)
    if fills:
        # The filler needs the board's connectivity; without it, it crashes.
        board.BuildConnectivity()
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())


def main(plan_path, report_path):
    with open(plan_path) as f:
        plan = json.load(f)
    path = plan["pcb"]
    created = not os.path.exists(path)
    board = _new_board(plan["create"]) if created else _open(path)
    origin = _frame(board, plan, created)
    report = {"added": [], "replaced": [], "removed": [], "placed": [], "parked": []}
    report["frame"] = [origin.x, origin.y]

    wanted = {c["ref"]: c for c in plan["components"]}
    on_board = {fp.GetReference(): fp for fp in board.GetFootprints()}
    # Removing a footprint corrupts SWIG's type registry for the rest of the
    # process: the next SetText on any field fails. So nothing is removed
    # until every other change is made; see the end of this function.
    doomed = []
    for ref in sorted(set(on_board) - set(wanted)):
        doomed.append(on_board.pop(ref))
        report["removed"].append(ref)

    # A lock is someone saying "do not move this". Checked before anything is
    # changed: a placement that would move a locked part stops the sync. One
    # that puts it where it already is passes, since the same placement file
    # is replayed on every sync.
    held = []
    for ref, (x, y, rot, side) in sorted(plan["placements"].items()):
        fp = on_board.get(ref)
        if fp is None or not fp.IsLocked():
            continue
        at, to = fp.GetPosition(), _pt(origin, x, y)
        turn = (fp.GetOrientationDegrees() - float(rot)) % 360.0
        stays = (
            abs(at.x - to.x) <= MM(0.001)
            and abs(at.y - to.y) <= MM(0.001)
            and min(turn, 360.0 - turn) < 0.01
            and fp.IsFlipped() == (side == "B")
        )
        if not stays:
            held.append(ref)
    if held:
        raise SystemExit(
            ", ".join(held)
            + (" is" if len(held) == 1 else " are")
            + " locked on the board and the placements would move "
            + ("it" if len(held) == 1 else "them")
            + ". Unlock in KiCad, or take the part out of the placement file"
        )

    nets = _nets(board, plan)
    current = {}
    library = {}
    for ref in sorted(wanted):
        comp = wanted[ref]
        old = on_board.get(ref)
        if (
            old is not None
            and old.GetFPIDAsString() == comp["footprint"]
            and not plan["refresh"]
        ):
            fp = old
        else:
            fp = _load(comp)
            # On the board before anything else: pcbnew segfaults flipping a
            # footprint that belongs to no board. Then flip, then place and
            # orient, the same order as the placement loop below.
            board.Add(fp)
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
                report["replaced"].append(ref)
            else:
                fp.SetPosition(origin)
                report["added"].append(ref)
        current[ref] = fp
        if comp.get("no_model"):
            fp.Models().clear()
        _describe(fp, comp, _own_exclusions(comp, library))
        pads = plan["pads"].get(ref, {})
        for pad in fp.Pads():
            name = pads.get(pad.GetNumber())
            if name:
                pad.SetNet(nets[name])
            else:
                pad.SetNetCode(0)

    for ref, (x, y, rot, side) in sorted(plan["placements"].items()):
        # Not FindFootprintByReference: a replaced part's doomed old footprint
        # shares its reference until the removals at the end.
        fp = current[ref]
        want_back = side == "B"
        if fp.IsFlipped() != want_back:
            fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        fp.SetPosition(_pt(origin, x, y))
        fp.SetOrientation(pcbnew.EDA_ANGLE(float(rot), pcbnew.DEGREES_T))
        report["placed"].append(ref)

    report["parked"] = sorted(r for r in report["added"] if r not in plan["placements"])
    _park(board, [current[r] for r in report["parked"]], origin)

    for name in plan.get("power_layers", []):
        board.SetLayerType(_layer(board, name), pcbnew.LT_POWER)
    if plan["shapes"]:
        _shapes(board, plan, origin)

    for fp in doomed:
        board.Remove(fp)
    board.BuildConnectivity()
    pcbnew.SaveBoard(path, board)

    with open(report_path, "w") as f:
        json.dump(report, f)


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


def pour(plan_path, report_path):
    """Second pass, in a fresh process: redraw kforge's zones on the board as
    saved. The filler reads net-class clearances from the project, which a
    board built in memory lacks (it segfaults), and pcbnew will not load a
    second board in one process."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    _areas(board, plan, _frame(board, plan, False))
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump({}, f)


def _strip_loose_routing(board):
    """Start from bare pads: Freerouting keeps every wire in the DSN, and
    wires left from before a placement change are wrong, not a head start.
    Locked fanout is kept."""
    for t in list(board.GetTracks()):
        if not t.IsLocked():
            board.Delete(t)


def dsn(plan_path, report_path):
    """Export the board for the router. Nothing is saved: with fresh, the
    loose routing is dropped from the copy in memory only. It used to be
    saved here, so a router that then failed, hung or was missing left the
    board on disk with no routing."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    if plan.get("fresh"):
        _strip_loose_routing(board)
    # Read before the outer pours go: a route of named nets drops them, and
    # the router got no keep-out (dyad.ink Rev B main, 2026-12-13).
    pours = _pour_outlines(board)
    if plan.get("nets"):
        _hold_all_but(board, plan["nets"])
        _drop_outer_pours(board)
    _drop_part_only_areas(board)
    if not pcbnew.ExportSpecctraDSN(board, plan["dsn"]):
        raise SystemExit("Specctra DSN export failed")
    with open(report_path, "w") as f:
        json.dump(
            {
                "keep_clear": _keep_clear_pads(board),
                "pours": pours,
                "own_clearance": _own_clearance_pins(board),
            },
            f,
        )


def _hold_all_but(board, nets):
    """For a route of `nets` alone: take out their tracks and vias, locked
    or not, and lock every other track and via, which KiCad exports as
    fixed and the router does not move. Returns the ids of what it locked
    that was not locked before, so the caller can let it go again."""
    nets = set(nets)
    held = []
    for t in list(board.GetTracks()):
        if t.GetNetname() in nets:
            board.Delete(t)
        elif not t.IsLocked():
            t.SetLocked(True)
            held.append(t.m_Uuid.AsString())
    return held


def _drop_outer_pours(board):
    """Take the pours on the outer layers out of the copy in memory. Filled,
    they leave the router no room for a net added late, and they refill
    round its tracks afterwards (dyad.ink main, 2026-10-03: the outer GND
    pours blocked a re-route of two nets outright)."""
    for zone in list(board.Zones()):
        if zone.GetIsRuleArea():
            continue
        layers = zone.GetLayerSet()
        if layers.Contains(pcbnew.F_Cu) or layers.Contains(pcbnew.B_Cu):
            board.Delete(zone)


def _drop_part_only_areas(board):
    """Take out of the copy in memory each rule area that lets tracks and
    vias through: a parts keep-out over an FPC corridor, say. KiCad's
    export writes every rule area as a copper keep-out, so the router
    would not run where copper is allowed (MRBP v3, 2026-10-15)."""
    for zone in list(board.Zones()):
        if (
            zone.GetIsRuleArea()
            and not zone.GetDoNotAllowTracks()
            and not zone.GetDoNotAllowVias()
        ):
            board.Delete(zone)


def _own_clearance_pins(board):
    """Pads on a net with a clearance of their own, by part and pad number,
    in micrometres. KiCad's Specctra export drops it, and the router cannot
    be kept off a pad it must reach; it takes a clearance class per pin
    instead. A pad whose number its part repeats is left out: the export
    names those pins apart, and which one is which is not known here."""
    out = []
    for fp in sorted(board.GetFootprints(), key=lambda f: f.GetReference()):
        numbers = [pad.GetNumber() for pad in fp.Pads()]
        for pad in fp.Pads():
            own = pad.GetLocalClearance()
            if not own or pad.GetNetCode() <= 0:
                continue
            if numbers.count(pad.GetNumber()) > 1:
                continue
            out.append(
                {
                    "ref": fp.GetReference(),
                    "pin": pad.GetNumber(),
                    "clearance_um": round(own / 1000.0),
                }
            )
    return out


POUR_EDGE_NM = 600_000  # the open strip inside a pour's outline


def _pour_outlines(board):
    """Each kforge:pour zone's outline on its layers, in the DSN's frame
    (micrometres, y up). The router does not treat a pour as an obstacle:
    on dyad.ink Rev B main it ran other nets across the VBAT pour on F.Cu
    and cut it in three (2026-12-12), so it is kept clear of, like a
    fiducial's ring."""
    out = []
    for zone in board.Zones():
        if not zone.GetZoneName().startswith("kforge:pour:"):
            continue
        # Inset, so a strip along the edge is left open: there the router
        # can bring the pour's own net onto it (KiCad hands the router the
        # pour as that net's plane copper), and another net there only
        # trims the fill's edge.
        inset = zone.Outline().CloneDropTriangulation()
        inset.Inflate(-POUR_EDGE_NM, pcbnew.CORNER_STRATEGY_CHAMFER_ALL_CORNERS, 5000)
        # An L or a T can come apart into several pieces when inset: each
        # is kept clear of. Keeping only the first left a column of dyad.ink
        # Rev B's SYS pour open, and the router cut it (2026-12-13).
        for k in range(inset.OutlineCount()):
            poly = inset.Outline(k)
            pts = [poly.CPoint(i) for i in range(poly.PointCount())]
            out.append(
                {
                    "layers": [
                        board.GetLayerName(l) for l in zone.GetLayerSet().CuStack()
                    ],
                    "points_um": [
                        [round(p.x / 1000.0), round(-p.y / 1000.0)] for p in pts
                    ],
                }
            )
    return out


def _keep_clear_pads(board):
    """Pads with no net and a clearance of their own (a fiducial, a bare
    mounting pad), as circles in the DSN's frame: micrometres, y up. KiCad's
    Specctra export drops a pad's own clearance, so the router ran tracks
    through a fiducial's bare ring. Nothing is routed to a pad with no net,
    so a keepout over it costs nothing; a pad on a net cannot have one, the
    router must reach it."""
    out = []
    for fp in sorted(board.GetFootprints(), key=lambda f: f.GetReference()):
        for pad in fp.Pads():
            own = pad.GetLocalClearance()
            if not own or pad.GetNetCode() > 0:
                continue
            box = pad.GetBoundingBox()
            at = pad.GetPosition()
            out.append(
                {
                    "layers": [
                        board.GetLayerName(layer)
                        for layer in pad.GetLayerSet().CuStack()
                    ],
                    "x_um": round(at.x / 1000.0),
                    "y_um": round(-at.y / 1000.0),
                    "diameter_um": round(
                        (max(box.GetWidth(), box.GetHeight()) + 2 * own) / 1000.0
                    ),
                }
            )
    return out


def ses(plan_path, report_path):
    """Replace the board's routing with the router's session, then refill
    the zones so the planes clear the new copper."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    if plan.get("fresh"):
        # The same board the router was given. This is the one save, and it
        # happens only once the router has answered.
        _strip_loose_routing(board)
    nets = set(plan.get("nets") or [])
    held = set(_hold_all_but(board, nets)) if nets else set()
    before = {t.m_Uuid.AsString() for t in board.GetTracks()}
    if not pcbnew.ImportSpecctraSES(board, plan["ses"]):
        raise SystemExit("Specctra SES import failed")
    dropped = set()
    if nets:
        # KiCad keeps locked copper through the import, as the same items:
        # let go what was held for the router, and keep of the router's own
        # copper only the nets asked for.
        for t in list(board.GetTracks()):
            uid = t.m_Uuid.AsString()
            if uid in held:
                t.SetLocked(False)
            elif uid not in before and t.GetNetname() not in nets:
                dropped.add(t.GetNetname())
                board.Delete(t)
    board.BuildConnectivity()
    if board.Zones():
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    pcbnew.SaveBoard(plan["pcb"], board)
    tracks = [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK"]
    vias = [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]
    with open(report_path, "w") as f:
        json.dump(
            {"tracks": len(tracks), "vias": len(vias), "dropped": sorted(dropped)}, f
        )


def _copper_items(board):
    """Every piece of copper a new via or track must clear: pads, tracks,
    vias, and copper drawn as shapes, such as a net tie's polygon."""
    items = []
    for fp in board.GetFootprints():
        items.extend(fp.Pads())
        items.extend(g for g in fp.GraphicalItems() if g.IsOnCopperLayer())
    items.extend(board.GetTracks())
    items.extend(d for d in board.GetDrawings() if d.IsOnCopperLayer())
    return items


def _copper_layers(board):
    return [
        lid
        for lid in range(pcbnew.PCB_LAYER_ID_COUNT)
        if board.IsLayerEnabled(lid) and pcbnew.IsCopperLayer(lid)
    ]


HOLE_TO_HOLE = MM(0.25)


def _reaches(pad, pos, reach):
    """A pad's exact copper within reach of pos. PAD.HitTest measures the
    pad's polygon, which cuts a roundrect's straight edges by a few um:
    on dyad.ink main it called a via ring that lapped C4 by 5 um clear,
    where PCB-VIAPAD, measuring the true shape, refused it."""
    layer = pcbnew.F_Cu if pad.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
    return pad.GetEffectiveShape(layer).Collide(pcbnew.VECTOR2I(pos), reach)


def _what(item):
    """An item of copper as a reader would name it: a pad as "R1:2", a via
    or a track by its net."""
    cls = item.GetClass()
    if cls == "PAD":
        fp = item.GetParentFootprint()
        ref = fp.GetReference() if fp is not None else "?"
        return ref + ":" + item.GetNumber()
    net = item.GetNetname() or "no net"
    if cls == "PCB_VIA":
        return "via of " + net
    if cls in ("PCB_TRACK", "PCB_ARC"):
        return "track of " + net
    return "copper of " + net


def _blocked_by(seen):
    """The things that stopped a pad's every try, most often first, as the
    rest of a sentence: "blocked by R1:2, via of GND"."""
    if not seen:
        return ""
    order = sorted(seen, key=lambda w: (-seen[w], w))
    return " (blocked by " + ", ".join(order[:3]) + ")"


class _Placer:
    """Adds vias and tracks where they clear every other net's copper, every
    hole (whatever its net), the board edge and no-via rule areas, and
    records each group it adds so a DRC check can take one out again."""

    def __init__(self, board, plan):
        self.board = board
        self.clr = MM(plan["clearance_mm"])
        self.drill = MM(plan["via_drill_mm"])
        self.vr = MM(plan["via_pad_mm"]) // 2
        self.pad_mm = plan["via_pad_mm"]
        self.copper = _copper_layers(board)
        self.outline = pcbnew.SHAPE_POLY_SET()
        board.GetBoardPolygonOutlines(self.outline, False)
        self.edges = [
            d for d in board.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts
        ]
        self.rules = [
            z for z in board.Zones() if z.GetIsRuleArea() and z.GetDoNotAllowVias()
        ]
        # A pour is copper of its net: another net's via or track stays out
        # of it, or the pour is cut (dyad.ink Rev B main, 2026-12-12).
        self.pours = [
            z for z in board.Zones() if z.GetZoneName().startswith("kforge:pour:")
        ]
        # A board built with plugged, capped vias may take a via in a pad
        # of its own net, as a last resort (PCB-VIAPAD checks the same
        # declaration).
        ds = board.GetDesignSettings()
        self.via_in_pad = bool(
            ds.m_PlugViasFront and ds.m_PlugViasBack and ds.m_CapVias
        )
        self.groups = []
        self.refresh()

    def refresh(self):
        self.items = _copper_items(self.board)
        self.smd = _smd_pads(self.board)
        self.holes = []
        for fp in self.board.GetFootprints():
            for pad in fp.Pads():
                if pad.GetDrillSize().x > 0:
                    self.holes.append(
                        (
                            pad.GetPosition(),
                            max(pad.GetDrillSize().x, pad.GetDrillSize().y) // 2,
                            _what(pad) + " hole",
                        )
                    )
        for t in self.board.GetTracks():
            if t.GetClass() == "PCB_VIA":
                self.holes.append((t.GetPosition(), t.GetDrillValue() // 2, _what(t)))

    def ok(self, pos, radius, net, layers, hole=0, rules=None, items=None):
        """rules: the rule areas pos must stay out of (no-via areas unless
        given); items: the copper to check against (all of it unless given)."""
        return self.blocker(pos, radius, net, layers, hole, rules, items) is None

    def blocker(self, pos, radius, net, layers, hole=0, rules=None, items=None):
        """What stops copper of `net` at pos, as a reader would name it
        ("R1:2", "track of GND", "the board edge"), or None when nothing
        does. The arguments are ok's."""
        if not self.outline.Contains(pos):
            return "outside the board"
        for e in self.edges:
            if e.HitTest(pos, radius + MM(0.5)):
                return "the board edge"
        for z in self.rules if rules is None else rules:
            if z.Outline().Contains(pos):
                return "rule area " + (z.GetZoneName() or "(unnamed)")
        for z in self.pours:
            if z.GetNetname() == net or not any(z.IsOnLayer(lid) for lid in layers):
                continue
            if z.Outline().Collide(pos, radius + self.clr):
                return "pour of " + z.GetNetname()
        if hole:
            for hp, hr, what in self.holes:
                if math.hypot(hp.x - pos.x, hp.y - pos.y) < hole + hr + HOLE_TO_HOLE:
                    return what + " (hole spacing)"
        acc = radius + self.clr
        for it in self.items if items is None else items:
            if it.GetNetname() == net:
                continue
            if not any(it.IsOnLayer(lid) for lid in layers):
                continue
            if it.HitTest(pos, acc):
                return _what(it)
        return None

    def via_size(self, pad_mm, drill_mm):
        """The via to check and add from here on: one net's class via."""
        self.drill = MM(drill_mm)
        self.vr = MM(pad_mm) // 2
        self.pad_mm = pad_mm

    def via_ok(self, pos, net, in_pad=False):
        return self.via_blocker(pos, net, in_pad) is None

    def via_blocker(self, pos, net, in_pad=False):
        """What stops a via of `net` at pos (blocker), or None."""
        # Also keep the ring off every SMD pad, own net included: a via in a
        # pad's mask aperture wicks paste, and a ring lapping into one leaves
        # the hole under a sliver of mask (PCB-VIAPAD). in_pad lets it sit in
        # a pad of its own net, on a board declared for via-in-pad.
        own = in_pad and self.via_in_pad
        reach = max(self.vr, self.drill // 2 + MM(0.05))
        for p in self.smd:
            if _reaches(p, pos, reach) and not (own and p.GetNetname() == net):
                return _what(p)
        return self.blocker(pos, self.vr, net, self.copper, hole=self.drill // 2)

    def segment_ok(self, a, b, width, net, layer, skip):
        return self.segment_blocker(a, b, width, net, layer, skip) is None

    def segment_blocker(self, a, b, width, net, layer, skip):
        """What stops the track from a to b, sampled and skipping its first
        `skip` (in the pad), or None."""
        length = math.hypot(b.x - a.x, b.y - a.y)
        steps = max(1, int(length / MM(0.05)))
        for i in range(steps + 1):
            t = float(i) / steps
            if t * length < skip:
                continue
            p = pcbnew.VECTOR2I(int(a.x + (b.x - a.x) * t), int(a.y + (b.y - a.y) * t))
            what = self.blocker(p, width // 2, net, [layer])
            if what is not None:
                return what
        return None

    def add(self, net, via=None, track=None, locked=False):
        group = {"label": "", "via": None, "track": None}
        netinfo = self.board.FindNet(net)
        if track is not None:
            a, b, width, layer = track
            t = pcbnew.PCB_TRACK(self.board)
            t.SetStart(a)
            t.SetEnd(b)
            t.SetWidth(width)
            t.SetLayer(layer)
            t.SetNet(netinfo)
            t.SetLocked(locked)
            self.board.Add(t)
            group["track"] = [a.x, a.y, b.x, b.y]
        if via is not None:
            v = pcbnew.PCB_VIA(self.board)
            v.SetViaType(pcbnew.VIATYPE_THROUGH)
            v.SetPosition(via)
            v.SetDrill(self.drill)
            v.SetWidth(MM(self.pad_mm))
            v.SetNet(netinfo)
            v.SetLocked(locked)
            self.board.Add(v)
            group["via"] = [via.x, via.y]
        self.groups.append(group)
        self.refresh()
        return group

    def report(self, unplaced):
        return {
            "vias": sum(1 for g in self.groups if g["via"]),
            "tracks": sum(1 for g in self.groups if g["track"]),
            "unplaced": unplaced,
            "added": self.groups,
        }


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


def _island(board, net, layer, start):
    """Every pad and track end joined to `start` by `net`'s copper on `layer`,
    as (point, half pad size) pairs: a track end's half size is 0."""
    tracks = [
        t for t in board.GetTracks()
        if t.GetClass() == "PCB_TRACK" and t.GetNetname() == net
        and t.GetLayer() == layer
    ]  # fmt: skip
    pads = [
        p for fp in board.GetFootprints() for p in fp.Pads()
        if p.GetNetname() == net and p.IsOnLayer(layer)
    ]  # fmt: skip
    todo, out, seen = [start], [], set()
    while todo and len(out) < 64:
        q = todo.pop()
        for t in tracks:
            if id(t) not in seen and t.HitTest(q, MM(0.05)):
                seen.add(id(t))
                for e in (t.GetStart(), t.GetEnd()):
                    todo.append(e)
                    out.append((e, 0))
        for p in pads:
            if id(p) not in seen and p.HitTest(q, MM(0.05)):
                seen.add(id(p))
                out.append((p.GetPosition(), max(p.GetSize().x, p.GetSize().y) // 2))
                todo.extend(
                    e for t in tracks for e in (t.GetStart(), t.GetEnd())
                    if p.HitTest(e, 0)
                )  # fmt: skip
    return out


def _refill(board):
    board.BuildConnectivity()
    if board.Zones():
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())


def _stitch_named(board, pl, target, plan, width, unplaced):
    """A via for a pad named on the command line, which DRC has no reason to
    name: beside every pad with that number (near_pad), or at the centre of
    each (in_pad, a plugged and capped build only)."""
    label = target["ref"] + ":" + target["pad"]
    fp = board.FindFootprintByReference(target["ref"])
    pads = [p for p in fp.Pads() if p.GetNumber() == target["pad"]] if fp else []
    if not pads:
        unplaced.append(label + " (no such pad)")
        return

    def own_vias(net):
        return [
            t.GetPosition() for t in board.GetTracks()
            if t.GetClass() == "PCB_VIA" and t.GetNetname() == net
        ]  # fmt: skip

    if target["kind"] == "in_pad":
        for pad in pads:
            net = pad.GetNetname()
            if any(pad.HitTest(v) for v in own_vias(net)):
                continue
            if pl.via_ok(pad.GetPosition(), net, in_pad=True):
                pl.add(net, via=pad.GetPosition())["label"] = label + " (in pad)"
            else:
                unplaced.append(label + " (in pad)")
        return

    # Every pad with that number: a coaxial receptacle's two ground pads
    # share one, and each needs its own via.
    for pad in pads:
        net = pad.GetNetname()
        center = pad.GetPosition()
        half = max(pad.GetSize().x, pad.GetSize().y) // 2
        have = MM(plan.get("have_mm", 1.0))
        box = pad.GetBoundingBox()
        box.Inflate(have)
        if have > 0 and any(box.Contains(v) for v in own_vias(net)):
            continue
        layer = pcbnew.F_Cu if pad.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
        reach = MM(plan.get("search_mm", 3.0))
        for pos in _around(center, half + pl.vr + MM(0.05), half + reach):
            if pl.via_ok(pos, net) and pl.segment_ok(
                center, pos, width, net, layer, half
            ):
                pl.add(net, via=pos, track=(center, pos, width, layer))["label"] = label
                break
        else:
            unplaced.append(label)


def stitch(plan_path, report_path):
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    pl = _Placer(board, plan)
    width = MM(plan["track_mm"])
    unplaced = []

    for target in plan["targets"]:
        if target["kind"] in ("near_pad", "in_pad"):
            _stitch_named(board, pl, target, plan, width, unplaced)
            continue
        net = target["net"]
        if target["kind"] == "pad":
            fp = board.FindFootprintByReference(target["ref"])
            pads = (
                [p for p in fp.Pads() if p.GetNumber() == target["pad"]] if fp else []
            )
            if not pads:
                unplaced.append(target["ref"] + ":" + target["pad"])
                continue
            pad = pads[0]
            center = pad.GetPosition()
            half = max(pad.GetSize().x, pad.GetSize().y) // 2
            layer = pcbnew.F_Cu if pad.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
            label = target["ref"] + ":" + target["pad"]
        else:
            center = pcbnew.VECTOR2I(MM(target["x"]), MM(target["y"]))
            half = 0
            layer = pcbnew.F_Cu
            for t in board.GetTracks():
                if t.GetNetname() == net and t.HitTest(center, MM(0.05)):
                    layer = t.GetLayer()
                    break
            label = f"{net}@{target['x']:.2f},{target['y']:.2f}"
        # DRC names one end of a stranded island; that end may be boxed in
        # (a pad row) while another end has room. Search from every pad and
        # track end of the island, the named one first.
        anchors = [(center, half)] + [
            a for a in _island(board, net, layer, center) if a[0] != center
        ]
        members = {(a.x, a.y) for a, _ in anchors}
        reach = MM(plan.get("search_mm", 3.0))

        # Same-net copper already close by, a via or another SMD pad: a
        # straight track to it, when clear.
        near = [
            t.GetPosition() for t in board.GetTracks()
            if t.GetClass() == "PCB_VIA" and t.GetNetname() == net
        ] + [
            p.GetPosition() for fp2 in board.GetFootprints() for p in fp2.Pads()
            if p.GetNetname() == net and p.GetDrillSize().x == 0
            and (p.GetPosition().x, p.GetPosition().y) not in members
            and p.IsOnLayer(layer)
        ]  # fmt: skip
        placed = False
        for a, ahalf in anchors:

            def dist(p, a=a):
                return math.hypot(p.x - a.x, p.y - a.y)

            for q in sorted((q for q in near if 0 < dist(q) <= reach), key=dist):
                if pl.segment_ok(a, q, width, net, layer, ahalf):
                    pl.add(net, track=(a, q, width, layer))["label"] = label
                    placed = True
                    break
            if placed:
                break
        for a, ahalf in [] if placed else anchors:
            for pos in _around(a, ahalf + pl.vr + MM(0.05), ahalf + reach):
                if pl.via_ok(pos, net) and pl.segment_ok(
                    a, pos, width, net, layer, ahalf
                ):
                    pl.add(net, via=pos, track=(a, pos, width, layer))["label"] = label
                    placed = True
                    break
            if placed:
                break
        if not placed and pl.via_in_pad:
            # Last resort: a via in one of the island's own pads, which a
            # plugged, capped build allows.
            for p in _smd_pads(board):
                if p.GetNetname() != net or not p.IsOnLayer(layer):
                    continue
                q = p.GetPosition()
                if (q.x, q.y) in members and pl.via_ok(q, net, in_pad=True):
                    pl.add(net, via=q)["label"] = label + " (in pad)"
                    placed = True
                    break
        if not placed:
            unplaced.append(label)

    _refill(board)
    # Outer pour islands with no via of their own: one via each.
    for z in list(board.Zones()):
        if z.GetIsRuleArea() or z.GetNetname() not in plan["nets"]:
            continue
        net = z.GetNetname()
        for lid in (pcbnew.F_Cu, pcbnew.B_Cu):
            if not z.IsOnLayer(lid) or not z.HasFilledPolysForLayer(lid):
                continue
            polys = z.GetFilledPolysList(lid)
            for i in range(polys.OutlineCount()):
                island = polys.Outline(i)
                if any(
                    t.GetClass() == "PCB_VIA"
                    and t.GetNetname() == net
                    and island.PointInside(t.GetPosition())
                    for t in board.GetTracks()
                ):
                    continue
                box = island.BBox()
                vr = pl.vr
                done = False
                y = box.GetTop() + vr
                while y < box.GetBottom() and not done:
                    x = box.GetLeft() + vr
                    while x < box.GetRight():
                        pos = pcbnew.VECTOR2I(x, y)
                        inside = all(
                            island.PointInside(pcbnew.VECTOR2I(x + dx, y + dy))
                            for dx, dy in ((0, 0), (vr, 0), (-vr, 0), (0, vr), (0, -vr))
                        )
                        if inside and pl.via_ok(pos, net):
                            pl.add(net, via=pos)["label"] = f"{net} island"
                            done = True
                            break
                        x += MM(0.25)
                    y += MM(0.25)
    _refill(board)
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump(pl.report(unplaced), f)


def _lateral(fp, pad):
    """How far a pad sits from the middle of its row, across its escape
    direction. Middle pads fan out first, straight; outer ones then take the
    diagonals away from the middle: a dogbone."""
    ux, uy = _outward(fp, pad)
    origin = fp.GetPosition()
    rx, ry = pad.GetPosition().x - origin.x, pad.GetPosition().y - origin.y
    return abs(rx * uy - ry * ux)


def _outward(fp, pad):
    """The direction a pad escapes: along the axis it sits furthest out on,
    relative to the pad field's extent; a tie goes along the shorter span
    (across a two-row BGA, not along it)."""
    pads = list(fp.Pads())
    origin = fp.GetPosition()
    angle = fp.GetOrientation().AsRadians()
    c, s = math.cos(angle), math.sin(angle)

    def local(p):
        dx, dy = p.x - origin.x, p.y - origin.y
        return dx * c - dy * s, dx * s + dy * c

    pts = [local(p.GetPosition()) for p in pads]
    cx = (max(x for x, _ in pts) + min(x for x, _ in pts)) / 2.0
    cy = (max(y for _, y in pts) + min(y for _, y in pts)) / 2.0
    sx = max(1.0, (max(x for x, _ in pts) - min(x for x, _ in pts)) / 2.0)
    sy = max(1.0, (max(y for _, y in pts) - min(y for _, y in pts)) / 2.0)
    lx, ly = local(pad.GetPosition())
    nx, ny = (lx - cx) / sx, (ly - cy) / sy
    if abs(abs(nx) - abs(ny)) < 1e-6:
        use_y = sy <= sx
    else:
        use_y = abs(ny) > abs(nx)
    if use_y:
        dx, dy = 0.0, (1.0 if ny >= 0 else -1.0)
    else:
        dx, dy = (1.0 if nx >= 0 else -1.0), 0.0
    # back to board coordinates
    return dx * c + dy * s, -dx * s + dy * c


def _to_pour(board, pl, pad, net, layer, width, half, ux, uy, lead, reach):
    """Join `pad` to its own net's pour: a straight lead out of the pad,
    then straight on to the nearest point inside the pour that every
    clearance allows, ending in a via when the pour is on another layer.
    Returns the copper to add as [(a, b)] segments and the via (or None),
    or None and why not."""
    pours = [z for z in board.Zones() if z.GetZoneName() == "kforge:pour:" + net]
    if not pours:
        return None, None, "no pour of its net"
    center = pad.GetPosition()
    esc = pcbnew.VECTOR2I(
        int(center.x + ux * (half + lead)), int(center.y + uy * (half + lead))
    )
    reach_nm = MM(reach)
    step = MM(0.1)
    cands = []
    for z in pours:
        same = z.IsOnLayer(layer)
        inner = z.Outline().CloneDropTriangulation()
        margin = (width // 2 if same else pl.vr) + MM(0.05)
        inner.Inflate(-margin, pcbnew.CORNER_STRATEGY_CHAMFER_ALL_CORNERS, 5000)
        if inner.OutlineCount() == 0:
            continue
        bb = inner.BBox()
        x0, x1 = (
            max(bb.GetLeft(), center.x - reach_nm),
            min(bb.GetRight(), center.x + reach_nm),
        )
        y0, y1 = (
            max(bb.GetTop(), center.y - reach_nm),
            min(bb.GetBottom(), center.y + reach_nm),
        )
        for x in range(x0, x1 + 1, step):
            for y in range(y0, y1 + 1, step):
                p = pcbnew.VECTOR2I(x, y)
                d = math.hypot(x - center.x, y - center.y)
                if d <= reach_nm and inner.Contains(p):
                    cands.append((d, p, same))
    if not cands:
        return None, None, f"its pour is more than {reach} mm away"
    cands.sort(key=lambda c: c[0])
    for _, p, same in cands[:3000]:
        for path in ((center, p), (center, esc, p)):
            if all(
                pl.segment_ok(a, b, width, net, layer, half if a == center else 0)
                for a, b in zip(path, path[1:])  # noqa: RUF007 - KiCad's Python 3.9
            ) and (same or pl.via_ok(p, net)):
                return list(zip(path, path[1:])), (None if same else p), None  # noqa: RUF007
    return None, None, f"no clear way to its pour within {reach} mm"


def fanout(plan_path, report_path):
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    pl = _Placer(board, plan)
    width = MM(plan["width_mm"])
    default_via = (plan["via_pad_mm"], plan["via_drill_mm"])
    unplaced = []
    for ref in plan["refs"]:
        fp = board.FindFootprintByReference(ref)
        if fp is None:
            unplaced.append(ref)
            continue
        for pad in sorted(fp.Pads(), key=lambda p: _lateral(fp, p)):
            net = pad.GetNetname()
            if not net or net.startswith("unconnected-") or pad.GetDrillSize().x > 0:
                continue
            if plan["nets"] and net not in plan["nets"]:
                continue
            center = pad.GetPosition()
            if any(
                t.IsLocked() and t.GetClass() == "PCB_TRACK" and t.GetStart() == center
                for t in board.GetTracks()
            ):
                continue  # fanned out already, by an earlier pass
            pl.via_size(*plan.get("via_by_net", {}).get(net, default_via))
            ux, uy = _outward(fp, pad)
            if plan.get("to_pour"):
                size = pad.GetBoundingBox()
                half = int(
                    abs(ux) * size.GetWidth() / 2 + abs(uy) * size.GetHeight() / 2
                )
                layer = pcbnew.F_Cu if pad.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
                label = ref + ":" + pad.GetNumber()
                segs, via_at, why = _to_pour(
                    board, pl, pad, net, layer, width, half, ux, uy,
                    MM(plan["length_mm"]),
                    plan["reach_mm"],
                )  # fmt: skip
                if segs is None:
                    unplaced.append(f"{label} ({why})")
                    continue
                for i, (a, b) in enumerate(segs):
                    last = i == len(segs) - 1
                    g = pl.add(
                        net,
                        via=via_at if last else None,
                        track=(a, b, width, layer),
                        locked=True,
                    )
                    g["label"] = label
                continue
            center = pad.GetPosition()
            size = pad.GetBoundingBox()
            half = int(abs(ux) * size.GetWidth() / 2 + abs(uy) * size.GetHeight() / 2)
            layer = pcbnew.F_Cu if pad.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
            label = ref + ":" + pad.GetNumber()
            done = False
            seen = {}
            step = MM(plan["length_mm"])
            # Straight out first, then angled: a dogbone, so the outer pads of
            # a fine-pitch field escape on diagonals and their vias stagger.
            while step <= MM(plan["length_mm"]) + MM(1.5) and not done:
                # Angles away from the middle of the row first.
                origin = fp.GetPosition()
                side = (center.x - origin.x) * uy - (center.y - origin.y) * ux
                away = 1 if side >= 0 else -1
                for deg in (0, -22.5 * away, 22.5 * away, -45 * away, 45 * away):
                    a = math.radians(deg)
                    dx = ux * math.cos(a) - uy * math.sin(a)
                    dy = ux * math.sin(a) + uy * math.cos(a)
                    end = pcbnew.VECTOR2I(
                        int(center.x + dx * (half + step)),
                        int(center.y + dy * (half + step)),
                    )
                    what = pl.segment_blocker(center, end, width, net, layer, half)
                    if what is None and plan["via"]:
                        what = pl.via_blocker(end, net)
                    if what is not None:
                        seen[what] = seen.get(what, 0) + 1
                    else:
                        g = pl.add(
                            net,
                            via=end if plan["via"] else None,
                            track=(center, end, width, layer),
                            locked=True,
                        )
                        g["label"] = label
                        done = True
                        break
                step += MM(0.1)
            if not done:
                unplaced.append(label + _blocked_by(seen))
    _refill(board)
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump(pl.report(unplaced), f)


def _smd_pads(board):
    return [
        p for fp in board.GetFootprints() for p in fp.Pads() if p.GetDrillSize().x == 0
    ]


def fixvias(plan_path, report_path):
    """Give every via its net class's size, and move any via whose centre is
    in an SMD pad, whose ring reaches one on a tented build, or that no
    longer clears other copper, to the nearest spot where it does and its
    ring clears every SMD pad; the tracks that met it, and the pad it sat
    in or touched, are joined to it again."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    pl = _Placer(board, plan)
    smd = _smd_pads(board)
    mask = MM(0.05)
    changed, unplaced = 0, []
    for v in [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]:
        if v.GetViaType() != pcbnew.VIATYPE_THROUGH:
            # A microvia or blind via is sized by its own rule and sits in
            # its pad on purpose (HDI); the net class's via is a through via.
            continue
        net = v.GetNetname()
        width = max(MM(plan["via_pad_mm"]), v.GetWidth(pcbnew.F_Cu))
        drill = max(MM(plan["via_drill_mm"]), v.GetDrillValue())
        resized = width != v.GetWidth(pcbnew.F_Cu) or drill != v.GetDrillValue()
        old = v.GetPosition()
        host = [p for p in smd if p.HitTest(old, 0)]
        # A ring on a pad, hole clear: the pad's mask aperture opens onto it,
        # which only a plugged, capped build covers. Own-net pads are joined
        # again after the move; another net's is a short DRC flags anyway.
        touch = (
            []
            if pl.via_in_pad
            else [
                p for p in smd if not p.HitTest(old, 0) and _reaches(p, old, width // 2)
            ]
        )
        if resized:
            v.SetWidth(width)
            v.SetDrill(drill)
        # Judge the via with itself out of the picture.
        me = v.m_Uuid.AsString()
        pl.items = [it for it in _copper_items(board) if it.m_Uuid.AsString() != me]
        pl.holes = [h for h in pl.holes if h[0] != old]
        pl.vr, pl.drill = width // 2, drill

        reach = max(width // 2, drill // 2 + mask)

        def clear(pos, net=net, reach=reach):
            return pl.via_ok(pos, net) and not any(_reaches(p, pos, reach) for p in smd)

        flagged = any(
            abs(old.x - x) <= 1000 and abs(old.y - y) <= 1000
            for x, y in plan["flagged"]
        )
        if not host and not touch and not flagged:
            # Only resizing, or nothing: DRC, which knows every net class,
            # decides whether a via is crowded, not this module's one clearance.
            if resized:
                changed += 1
            pl.refresh()
            continue
        # Tracks that end at the via, by layer, and the pad it sat in.
        ends = {}
        for t in board.GetTracks():
            if (
                t.GetClass() == "PCB_TRACK"
                and t.GetNetname() == net
                and old in (t.GetStart(), t.GetEnd())
            ):
                ends.setdefault(t.GetLayer(), t.GetWidth())
        for pad in host:
            lid = pcbnew.F_Cu if pad.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
            ends.setdefault(lid, MM(0.25))
        # A pad the ring touched was joined by that overlap alone: a track
        # from its centre joins it to the via's new spot.
        joins = [
            (
                p.GetPosition(),
                pcbnew.F_Cu if p.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu,
                max(p.GetSize().x, p.GetSize().y) // 2,
            )
            for p in touch
            if p.GetNetname() == net
        ]
        start = max((max(p.GetSize().x, p.GetSize().y) // 2 for p in host), default=0)
        moved = False
        for pos in _around(
            old, start + drill // 2 + mask, start + MM(plan.get("search_mm", 3.0))
        ):
            if not clear(pos):
                continue
            if not all(
                pl.segment_ok(old, pos, w, net, lid, start if host else 0)
                for lid, w in ends.items()
            ):
                continue
            if not all(
                pl.segment_ok(c, pos, MM(0.25), net, lid, half)
                for c, lid, half in joins
            ):
                continue
            v.SetPosition(pos)
            segs = [(old, lid, w) for lid, w in ends.items()]
            segs += [(c, lid, MM(0.25)) for c, lid, _ in joins]
            for a, lid, w in segs:
                t = pcbnew.PCB_TRACK(board)
                t.SetStart(a)
                t.SetEnd(pos)
                t.SetWidth(w)
                t.SetLayer(lid)
                t.SetNet(v.GetNet())
                board.Add(t)
            moved = True
            break
        if moved or resized:
            changed += 1
        own_pad = host and all(p.GetNetname() == net for p in host)
        if not moved and own_pad and pl.via_in_pad and not flagged:
            # Nowhere better, and the build allows via-in-pad: keep it.
            pl.refresh()
            continue
        if not moved and net in plan.get("plane_nets", []):
            # A plane net's via only reaches the plane: take it out, and
            # stitch joins the pad or track end to the plane again.
            board.Delete(v)
            changed += 1
            pl.refresh()
            continue
        if not moved:
            unplaced.append(f"{net} via at {old.x / 1e6:.2f},{old.y / 1e6:.2f}")
        pl.refresh()
    _refill(board)
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump({"vias": changed, "tracks": 0, "unplaced": unplaced, "added": []}, f)


def _track_key(t):
    a, b = t.GetStart(), t.GetEnd()
    return f"{a.x},{a.y},{b.x},{b.y},{t.GetLayer()}"


def _entered(t, pads):
    """The pads of t's net on t's layer that hold one of its ends, each with
    whether it is the start."""
    found = []
    for at_start, end in ((True, t.GetStart()), (False, t.GetEnd())):
        for p in pads:
            if (
                p.GetNetname() == t.GetNetname()
                and p.IsOnLayer(t.GetLayer())
                and p.HitTest(end)
            ):
                found.append((at_start, p))
    return found


def _narrow(p):
    s = p.GetSize()
    return min(s.x, s.y)


def _neck(board, t, pads, target):
    """Split off the last stretch of t into each pad it enters that is
    narrower than target: the pad's half-length plus 0.25 mm, so widen can
    keep that stretch at the pad's width and widen the rest."""
    for at_start, p in _entered(t, pads):
        if _narrow(p) >= target:
            continue
        s = p.GetSize()
        neck = max(s.x, s.y) // 2 + MM(0.25)
        a, b = t.GetStart(), t.GetEnd()
        length = math.hypot(b.x - a.x, b.y - a.y)
        if length <= neck + MM(0.05):
            continue
        pad_end, far_end = (a, b) if at_start else (b, a)
        f = neck / length
        cut = pcbnew.VECTOR2I(
            int(pad_end.x + (far_end.x - pad_end.x) * f),
            int(pad_end.y + (far_end.y - pad_end.y) * f),
        )
        stub = pcbnew.PCB_TRACK(board)
        stub.SetStart(pad_end)
        stub.SetEnd(cut)
        stub.SetWidth(t.GetWidth())
        stub.SetLayer(t.GetLayer())
        stub.SetNet(t.GetNet())
        board.Add(stub)
        if at_start:
            t.SetStart(cut)
        else:
            t.SetEnd(cut)


def widen(plan_path, report_path):
    """Take each straight track on the plan's nets to width_mm, or the widest
    step_mm below it that clears every other net's copper on its layer, the
    board edge and no-track rule areas; a track that fits nothing wider keeps
    its width. The last stretch into a pad stays no wider than the pad's
    narrow side: a wide track on one end of a two-pad part heats that end
    faster in reflow and can tombstone it. Pours are refilled around the
    result.

    caps ("start,end,layer" key -> {max, orig} in nm) narrows a track DRC
    refused on an earlier pass back towards its original width; when caps
    are given, only those tracks are touched."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    nets = set(plan["nets"])
    target = MM(plan["width_mm"])
    step = MM(plan["step_mm"])
    caps = plan.get("caps") or {}
    pads = [
        p for fp in board.GetFootprints() for p in fp.Pads() if p.GetNetname() in nets
    ]
    if not caps:
        for t in list(board.GetTracks()):
            if t.GetClass() == "PCB_TRACK" and t.GetNetname() in nets:
                _neck(board, t, pads, target)
    pl = _Placer(board, plan)
    rules = [z for z in board.Zones() if z.GetIsRuleArea() and z.GetDoNotAllowTracks()]
    changed = []
    for t in list(board.GetTracks()):
        if t.GetClass() != "PCB_TRACK" or t.GetNetname() not in nets:
            continue
        key = _track_key(t)
        if caps and key not in caps:
            continue
        orig = caps[key]["orig"] if key in caps else t.GetWidth()
        top = min(target, caps[key]["max"]) if key in caps else target
        for _, p in _entered(t, pads):
            top = min(top, _narrow(p))
        a, b, layer = t.GetStart(), t.GetEnd(), t.GetLayer()
        # Only copper near the track can stop it; checking the rest is slow.
        box = t.GetBoundingBox()
        box.Inflate(top // 2 + pl.clr)
        near = [
            it for it in pl.items
            if it.GetNetname() != t.GetNetname() and it.IsOnLayer(layer)
            and box.Intersects(it.GetBoundingBox())
        ]  # fmt: skip
        length = math.hypot(b.x - a.x, b.y - a.y)
        steps = max(1, int(length / MM(0.05)))
        points = [
            pcbnew.VECTOR2I(
                int(a.x + (b.x - a.x) * i / steps), int(a.y + (b.y - a.y) * i / steps)
            )
            for i in range(steps + 1)
        ]
        w = top
        while w > orig:
            if all(
                pl.ok(p, w // 2, t.GetNetname(), [layer], rules=rules, items=near)
                for p in points
            ):
                break
            w -= step
        w = max(w, orig)
        if w == t.GetWidth():
            continue
        t.SetWidth(w)
        changed.append(
            {
                "label": f"{t.GetNetname()} track at {a.x / 1e6:.2f},{a.y / 1e6:.2f}",
                "via": None,
                "track": [a.x, a.y, b.x, b.y],
                "key": key,
                "width": w,
                "orig": orig,
            }
        )
    _refill(board)
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump(
            {"vias": 0, "tracks": len(changed), "unplaced": [], "added": changed}, f
        )


def unroute(plan_path, report_path):
    """Delete every track and via that is not locked (fanout stays), or all
    of them with plan["all"]; with plan["nets"], only those nets', locked
    or not."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    nets = set(plan.get("nets") or [])
    removed = {"PCB_VIA": 0, "PCB_TRACK": 0}
    for t in list(board.GetTracks()):
        if nets:
            goes = t.GetNetname() in nets
        else:
            goes = bool(plan.get("all")) or not t.IsLocked()
        if goes:
            # An arc is a track here, as it is in every other count.
            kind = "PCB_VIA" if t.GetClass() == "PCB_VIA" else "PCB_TRACK"
            removed[kind] += 1
            board.Delete(t)
    _refill(board)
    pcbnew.SaveBoard(plan["pcb"], board)
    left = list(board.GetTracks())
    vias = sum(1 for t in left if t.GetClass() == "PCB_VIA")
    with open(report_path, "w") as f:
        json.dump(
            {
                "vias": vias,
                "tracks": len(left) - vias,
                "removed_vias": removed["PCB_VIA"],
                "removed_tracks": removed["PCB_TRACK"],
            },
            f,
        )


def _open_count(board):
    """How many connections the board still lacks, with its pours filled
    as they would be now."""
    _refill(board)
    board.BuildConnectivity()
    connectivity = board.GetConnectivity()
    connectivity.RecalculateRatsnest()
    return connectivity.GetUnconnectedCount(False)


def remove(plan_path, report_path):
    """Take out groups a DRC check flagged: each is a via and/or track,
    identified by its exact coordinates, or any item by its uuid.

    With keep_ties, a via is taken out only if the board is no less
    connected without it. One that some pour hangs from is put back and
    reported: DRC can call such a via dangling, and removing it leaves a
    pad open on a board every command then reports as fine."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    keep_ties = bool(plan.get("keep_ties"))
    before = _open_count(board) if keep_ties else 0
    taken = []
    # A via from a DRC report comes through JSON in millimetres, so match
    # within 1 um rather than exactly.
    vias = [tuple(g["via"]) for g in plan["groups"] if g["via"]]
    tracks = {tuple(g["track"]) for g in plan["groups"] if g["track"]}
    uuids = {g["uuid"] for g in plan["groups"] if g.get("uuid")}
    for t in list(board.GetTracks()):
        pos = t.GetPosition()
        via_hit = t.GetClass() == "PCB_VIA" and any(
            abs(pos.x - x) <= 1000 and abs(pos.y - y) <= 1000 for x, y in vias
        )
        track_hit = t.GetClass() == "PCB_TRACK" and (
            (t.GetStart().x, t.GetStart().y, t.GetEnd().x, t.GetEnd().y) in tracks
        )
        if via_hit and keep_ties:
            board.Remove(t)  # kept alive, in case it has to go back
            taken.append(t)
        elif via_hit or track_hit or t.m_Uuid.AsString() in uuids:
            board.Delete(t)
    kept = []
    if taken and _open_count(board) > before:
        # Some of them held a pour to its net. Put all back and take them
        # one at a time, in a fixed order, keeping each the board needs.
        for t in taken:
            board.Add(t)
        taken.sort(key=lambda t: (t.GetPosition().x, t.GetPosition().y))
        for t in taken:
            board.Remove(t)
            if _open_count(board) > before:
                board.Add(t)
                kept.append(
                    [
                        round(pcbnew.ToMM(t.GetPosition().x), 4),
                        round(pcbnew.ToMM(t.GetPosition().y), 4),
                    ]
                )
    _refill(board)
    pcbnew.SaveBoard(plan["pcb"], board)
    with open(report_path, "w") as f:
        json.dump({"kept": kept}, f)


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


def _frame_of(board, plan):
    """Board coordinates to the outline drawing's frame (mm, y up), whose
    origin sync records for the board (_frame)."""
    o = _frame_origin(board, plan)

    def pt(v):
        return [round(pcbnew.ToMM(v.x - o.x), 4), round(-pcbnew.ToMM(v.y - o.y), 4)]

    def box(b):
        a, c = (
            pt(pcbnew.VECTOR2I(b.GetLeft(), b.GetTop())),
            pt(pcbnew.VECTOR2I(b.GetRight(), b.GetBottom())),
        )
        return [min(a[0], c[0]), min(a[1], c[1]), max(a[0], c[0]), max(a[1], c[1])]

    return pt, box


def _polys(pt, polyset):
    outlines, holes = [], []
    for i in range(polyset.OutlineCount()):
        o = polyset.Outline(i)
        outlines.append([pt(o.CPoint(j)) for j in range(o.PointCount())])
        for h in range(polyset.HoleCount(i)):
            hole = polyset.Hole(i, h)
            holes.append([pt(hole.CPoint(j)) for j in range(hole.PointCount())])
    return outlines, holes


def _courtyard(fp, back, box):
    fp.BuildCourtyardCaches()
    crt = fp.GetCourtyard(pcbnew.B_CrtYd if back else pcbnew.F_CrtYd)
    if crt.OutlineCount() == 0:
        return None
    return box(crt.BBox())


def _shapes_of(fp, pt, box):
    """A two-pad part's pad offsets and courtyard box about its anchor, on
    each side at each quarter turn, applied to a copy exactly as sync
    places it: flip top-bottom to the side, then set the orientation."""
    zero = pcbnew.VECTOR2I(0, 0)
    origin_pt = pt(zero)
    out = {}
    for side in ("F", "B"):
        c = pcbnew.FOOTPRINT(fp)
        if c.IsFlipped() != (side == "B"):
            c.Flip(c.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        c.SetPosition(zero)
        out[side] = {}
        for turn in (0, 90, 180, 270):
            c.SetOrientation(pcbnew.EDA_ANGLE(float(turn), pcbnew.DEGREES_T))
            pads = {}
            for p in c.Pads():
                q = pt(p.GetPosition())
                pads[p.GetNumber()] = [q[0] - origin_pt[0], q[1] - origin_pt[1]]
            # The courtyard and the pads together: imported footprints draw
            # the courtyard round the body and leave the pads outside it,
            # and packed by courtyard alone a part's pads landed on its
            # neighbour's. With no courtyard, the pads grown by a
            # courtyard's usual 0.25 mm.
            bs = [box(p.GetBoundingBox()) for p in c.Pads()]
            pad_box = [
                min(x[0] for x in bs),
                min(x[1] for x in bs),
                max(x[2] for x in bs),
                max(x[3] for x in bs),
            ]
            b = _courtyard(c, side == "B", box)
            if b is None:
                b = [
                    pad_box[0] - 0.25,
                    pad_box[1] - 0.25,
                    pad_box[2] + 0.25,
                    pad_box[3] + 0.25,
                ]
            else:
                b = [
                    min(b[0], pad_box[0]),
                    min(b[1], pad_box[1]),
                    max(b[2], pad_box[2]),
                    max(b[3], pad_box[3]),
                ]
            out[side][str(turn)] = {
                "pads": pads,
                "box": [
                    b[0] - origin_pt[0],
                    b[1] - origin_pt[1],
                    b[2] - origin_pt[0],
                    b[3] - origin_pt[1],
                ],
            }
    return out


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
        items = [z for z in board.Zones()
                 if not z.GetIsRuleArea() and z.IsOnLayer(layer)]  # fmt: skip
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


def layout(plan_path, report_path):
    """The geometry kforge board place packs against, in the outline frame:
    outline and holes, footprint rule areas per side, vias, outer tracks, and every
    footprint's pads and courtyard (two-pad parts also at every turn)."""
    with open(plan_path) as f:
        plan = json.load(f)
    board = _open(plan["pcb"])
    if board is None:
        raise SystemExit("cannot load " + plan["pcb"])
    pt, box = _frame_of(board, plan)
    edges = pcbnew.SHAPE_POLY_SET()
    board.GetBoardPolygonOutlines(edges, False)
    outline, holes = _polys(pt, edges)
    keepouts = {"F": [], "B": []}
    for z in board.Zones():
        if not (z.GetIsRuleArea() and z.GetDoNotAllowFootprints()):
            continue
        polys, _ = _polys(pt, z.Outline())
        for side, layer in (("F", pcbnew.F_Cu), ("B", pcbnew.B_Cu)):
            if z.IsOnLayer(layer):
                keepouts[side] += polys
    vias = []
    for t in board.GetTracks():
        if t.GetClass() == "PCB_VIA":
            # Which outer layers it reaches: a laser via between F.Cu and
            # In1.Cu is no obstacle to a part on the back.
            sides = [
                s for s, l in (("F", pcbnew.F_Cu), ("B", pcbnew.B_Cu)) if t.IsOnLayer(l)
            ]
            d = round(pcbnew.ToMM(t.GetWidth(t.TopLayer())), 4)
            vias.append(pt(t.GetPosition()) + [d, sides])
    # Tracks on the outer layers, each as its straight run; an arc as the
    # two chords through its middle, which is close enough to keep a pad off.
    tracks = []
    for t in board.GetTracks():
        if t.GetClass() not in ("PCB_TRACK", "PCB_ARC"):
            continue
        side = {pcbnew.F_Cu: "F", pcbnew.B_Cu: "B"}.get(t.GetLayer())
        if side is None:
            continue
        ends = [t.GetStart(), t.GetEnd()]
        if t.GetClass() == "PCB_ARC":
            ends.insert(1, t.GetMid())
        width = round(pcbnew.ToMM(t.GetWidth()), 4)
        for i in range(len(ends) - 1):  # no itertools.pairwise on Python 3.9
            tracks.append(pt(ends[i]) + pt(ends[i + 1]) + [width, side, t.GetNetname()])
    parts = {}
    for fp in board.GetFootprints():
        back = fp.IsFlipped()
        pads = []
        for p in fp.Pads():
            sides = [
                s for s, l in (("F", pcbnew.F_Cu), ("B", pcbnew.B_Cu)) if p.IsOnLayer(l)
            ]
            pads.append(
                {
                    "num": p.GetNumber(),
                    "net": p.GetNetname(),
                    "pos": pt(p.GetPosition()),
                    "box": box(p.GetBoundingBox()),
                    "sides": sides,
                }
            )
        part = {
            "side": "B" if back else "F",
            "pos": pt(fp.GetPosition()),
            "rot": fp.GetOrientationDegrees(),
            "pads": pads,
            "box": _courtyard(fp, back, box),
            "shapes": {},
            "locked": bool(fp.IsLocked()),
        }
        if len(pads) == 2:
            part["shapes"] = _shapes_of(fp, pt, box)
        parts[fp.GetReference()] = part
    with open(report_path, "w") as f:
        json.dump(
            {
                "outline": outline,
                "holes": holes,
                "keepouts": keepouts,
                "vias": vias,
                "tracks": tracks,
                "clearance": round(
                    pcbnew.ToMM(board.GetDesignSettings().m_MinClearance), 4
                ),
                "parts": parts,
            },
            f,
        )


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
    "sync": main,
    "pour": pour,
    "dsn": dsn,
    "ses": ses,
    "stitch": stitch,
    "fanout": fanout,
    "unroute": unroute,
    "fixvias": fixvias,
    "widen": widen,
    "remove": remove,
    "labels": labels,
    "join": join,
    "layout": layout,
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
    which a fixed seed would hand out again on the next run."""
    with open(plan_path) as f:
        pcb = json.load(f).get("pcb")
    seed = zlib.crc32(mode.encode())
    if pcb and os.path.exists(pcb):
        with open(pcb, "rb") as f:
            seed = zlib.crc32(f.read(), seed)
    pcbnew.KIID.SeedGenerator(seed)


if __name__ == "__main__":
    _mode = sys.argv[3] if len(sys.argv) > 3 else "sync"
    _seed(sys.argv[1], _mode)
    MODES[_mode](sys.argv[1], sys.argv[2])
    # Everything is saved and reported. pcbnew can segfault destroying a board
    # that carries filled zones at interpreter exit, so skip the teardown.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
