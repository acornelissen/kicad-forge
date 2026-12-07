from kforge.gates.base import Context
from kforge.gates.pcb_plane import PcbPlane
from kforge.model import Design, FilledZone, Stackup, Track, Via
from kforge.model.from_pcb import load_pcb

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'


def _board(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    return tmp_path / "b.kicad_pcb"


def _zone(layer, net):
    return FilledZone(
        net=net, layer=layer, points=(), min_x_mm=0, min_y_mm=0, max_x_mm=1, max_y_mm=1
    )


def _track(layer, net):
    return Track(
        start_x_mm=0,
        start_y_mm=0,
        end_x_mm=1,
        end_y_mm=1,
        width_mm=0.2,
        layer=layer,
        net=net,
    )


def _ctx(tmp_path, zones=(), tracks=()):
    design = Design(source=_board(tmp_path), kind="pcb", zones=zones, tracks=tracks)
    ctx = Context(repo=tmp_path, pcb=design.source)
    ctx._pcb_design = design  # pre-seed Context's own memoized cache, skip real parsing
    return ctx


def test_na_without_pcb(tmp_path):
    r = PcbPlane().run(Context(repo=tmp_path))
    assert r.status == "na"


def test_na_without_declared_plane_layers(tmp_path):
    r = PcbPlane().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "na"


def test_clean_plane_layer_passes(tmp_path):
    (tmp_path / "kforge.toml").write_text('[board]\nplane_layers = ["In1.Cu"]\n')
    ctx = _ctx(
        tmp_path,
        zones=(_zone("In1.Cu", "GND"),),
        tracks=(_track("In1.Cu", "GND"), _track("F.Cu", "SIG1")),
    )
    r = PcbPlane().run(ctx)
    assert r.status == "pass"


def test_foreign_net_track_on_plane_layer_fails(tmp_path):
    (tmp_path / "kforge.toml").write_text('[board]\nplane_layers = ["In1.Cu"]\n')
    ctx = _ctx(
        tmp_path,
        zones=(_zone("In1.Cu", "GND"),),
        tracks=(_track("In1.Cu", "GND"), _track("In1.Cu", "SIG1")),
    )
    r = PcbPlane().run(ctx)
    assert r.status == "fail"
    # One finding for each foreign net, so an accept covers that net alone.
    assert any(f.key == "In1.Cu:stray:SIG1" and "SIG1" in f.detail for f in r.findings)


def test_no_pour_at_all_on_declared_plane_layer_fails(tmp_path):
    (tmp_path / "kforge.toml").write_text('[board]\nplane_layers = ["In1.Cu"]\n')
    ctx = _ctx(tmp_path, zones=(), tracks=())
    r = PcbPlane().run(ctx)
    assert r.status == "fail"
    assert any(f.key == "In1.Cu:no-pour" for f in r.findings)


def test_vias_are_not_tracks_so_never_flagged(tmp_path):
    """Design has no separate via-crossing-a-plane concept fed into this
    gate at all - Via objects are never Tracks, so a via can never
    contribute a false stray finding here, matching check_layers.py's own
    explicit stance that vias don't count."""
    (tmp_path / "kforge.toml").write_text('[board]\nplane_layers = ["In1.Cu"]\n')
    ctx = _ctx(tmp_path, zones=(_zone("In1.Cu", "GND"),), tracks=())
    r = PcbPlane().run(ctx)
    assert r.status == "pass"


def test_keepout_zone_with_no_net_does_not_authorize_stray_tracks(tmp_path):
    (tmp_path / "kforge.toml").write_text('[board]\nplane_layers = ["In1.Cu"]\n')
    ctx = _ctx(
        tmp_path,
        zones=(_zone("In1.Cu", None), _zone("In1.Cu", "GND")),
        tracks=(_track("In1.Cu", "GND"),),
    )
    r = PcbPlane().run(ctx)
    assert r.status == "pass"


# --- hung vias ---------------------------------------------------------

LAYERS = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


def _sq(layer, net, x0, y0, x1, y1):
    pts = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    return FilledZone(net, layer, pts, x0, y0, x1, y1)


def _via(x, y, net, kind="through", top="F.Cu", bottom="B.Cu"):
    return Via(
        x_mm=x,
        y_mm=y,
        drill_mm=0.3,
        kind=kind,
        top_layer=top,
        bottom_layer=bottom,
        net=net,
    )


def _via_ctx(tmp_path, zones, vias):
    (tmp_path / "kforge.toml").write_text('[board]\nplane_layers = ["In2.Cu"]\n')
    design = Design(
        source=_board(tmp_path),
        kind="pcb",
        zones=tuple(zones),
        vias=tuple(vias),
        stackup=Stackup(copper_layers=LAYERS),
    )
    ctx = Context(repo=tmp_path, pcb=design.source)
    ctx._pcb_design = design
    return ctx


MAIN = _sq("In2.Cu", "IOVDD", 0, 0, 20, 20)
SMALL = _sq("In2.Cu", "IOVDD", 30, 0, 34, 4)


def _hung(r):
    return [f for f in r.findings if ":hung-via:" in f.key]


def test_via_inside_main_fill_passes(tmp_path):
    r = PcbPlane().run(_via_ctx(tmp_path, [MAIN, SMALL], [_via(5, 5, "IOVDD")]))
    assert r.status == "pass", r.findings


def test_via_in_smaller_island_is_hung(tmp_path):
    r = PcbPlane().run(_via_ctx(tmp_path, [SMALL, MAIN], [_via(32, 2, "IOVDD")]))
    assert r.status == "fail"
    (f,) = _hung(r)
    assert f.key == "In2.Cu:hung-via:IOVDD"
    assert "separate island" in f.detail and "(32, 2)" in f.detail
    assert "no copper" not in f.detail


def test_via_outside_every_island_is_hung_in_no_copper(tmp_path):
    r = PcbPlane().run(_via_ctx(tmp_path, [MAIN, SMALL], [_via(25, 25, "IOVDD")]))
    (f,) = _hung(r)
    assert "no copper" in f.detail and "separate island" not in f.detail


def test_two_hung_vias_one_finding_with_both_positions(tmp_path):
    vias = [_via(25, 25, "IOVDD"), _via(32, 2, "IOVDD"), _via(5, 5, "IOVDD")]
    r = PcbPlane().run(_via_ctx(tmp_path, [MAIN, SMALL], vias))
    (f,) = _hung(r)
    assert "2 via(s)" in f.detail
    assert "(25, 25)" in f.detail and "(32, 2)" in f.detail
    assert "(5, 5)" not in f.detail


def test_long_position_list_is_capped(tmp_path):
    vias = [_via(25 + i, 25, "IOVDD") for i in range(9)]
    r = PcbPlane().run(_via_ctx(tmp_path, [MAIN], vias))
    (f,) = _hung(r)
    assert "9 via(s)" in f.detail and "and 3 more" in f.detail


def test_via_of_another_net_is_not_a_finding(tmp_path):
    r = PcbPlane().run(
        _via_ctx(tmp_path, [MAIN], [_via(25, 25, "SIG"), _via(25, 25, None)])
    )
    assert r.status == "pass", r.findings


def test_via_whose_span_misses_the_plane_is_not_a_finding(tmp_path):
    vias = [
        _via(25, 25, "IOVDD", "micro", "F.Cu", "In1.Cu"),
        _via(26, 25, "IOVDD", "blind", "F.Cu", "In1.Cu"),
        _via(27, 25, "IOVDD", "buried", "In1.Cu", "In1.Cu"),
    ]
    assert PcbPlane().run(_via_ctx(tmp_path, [MAIN], vias)).status == "pass"


def test_blind_via_reaching_the_plane_is_checked(tmp_path):
    # Listed bottom-first: the span is read in board order, not file order.
    vias = [_via(25, 25, "IOVDD", "blind", "In2.Cu", "F.Cu")]
    (f,) = _hung(PcbPlane().run(_via_ctx(tmp_path, [MAIN], vias)))
    assert f.key == "In2.Cu:hung-via:IOVDD"


def test_net_with_no_fill_on_the_layer_gives_no_hung_via_finding(tmp_path):
    r = PcbPlane().run(_via_ctx(tmp_path, [MAIN], [_via(5, 5, "OTHER")]))
    assert _hung(r) == []


def test_fill_on_another_layer_does_not_count(tmp_path):
    other = _sq("In1.Cu", "OTHER", 0, 0, 20, 20)
    r = PcbPlane().run(_via_ctx(tmp_path, [MAIN, other], [_via(5, 5, "OTHER")]))
    assert _hung(r) == []


def test_via_net_parses_from_name_and_from_numeric_form(tmp_path):
    new = tmp_path / "new.kicad_pcb"
    new.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (via (at 1 2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "IOVDD")))\n'
    )
    old = tmp_path / "old.kicad_pcb"
    old.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (net 0 "") (net 1 "IOVDD")\n'
        '  (via (at 1 2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1)))\n'
    )
    assert load_pcb(new).vias[0].net == "IOVDD"
    assert load_pcb(old).vias[0].net == "IOVDD"


def test_hung_via_found_from_board_file_text(tmp_path):
    """End to end through the parser: no hand-built model objects."""
    (tmp_path / "kforge.toml").write_text('[board]\nplane_layers = ["In2.Cu"]\n')
    pcb = tmp_path / "real.kicad_pcb"
    pcb.write_text(
        "(kicad_pcb (version 20241229) (layers\n"
        '  (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal))\n'
        '  (zone (net "IOVDD") (layer "In2.Cu")\n'
        "    (polygon (pts (xy 0 0) (xy 20 0) (xy 20 20) (xy 0 20)))\n"
        '    (filled_polygon (layer "In2.Cu")\n'
        "      (pts (xy 0 0) (xy 20 0) (xy 20 20) (xy 0 20)))\n"
        '    (filled_polygon (layer "In2.Cu")\n'
        "      (pts (xy 30 0) (xy 34 0) (xy 34 4) (xy 30 4))))\n"
        '  (via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "IOVDD"))\n'
        '  (via (at 32 2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "IOVDD")))\n'
    )
    r = PcbPlane().run(Context(repo=tmp_path, pcb=pcb))
    (f,) = _hung(r)
    assert "1 via(s)" in f.detail and "(32, 2)" in f.detail
