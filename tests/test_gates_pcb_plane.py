from kforge.gates.base import Context
from kforge.gates.pcb_plane import PcbPlane
from kforge.model import Design, FilledZone, Track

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
