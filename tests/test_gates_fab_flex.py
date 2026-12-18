from pathlib import Path

from kforge.gates.base import Context
from kforge.gates.fab_flex import FabFlex
from kforge.model import Design, Graphic, Land, Part, Track, Via, ZoneOutline

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'
STIFFENER = Graphic(layer="User.3", kind="rect", filled=True, ref="P1")
FINGER = Land("1", 0, 0, 0.3, 0.8, "rect", "smd", layers=("F.Cu", "F.Mask"))


def _ctx(tmp_path: Path, *, fab="jlcpcb-flex", table="", **design) -> Context:
    board = tmp_path / "hinge-flex"
    board.mkdir()
    (board / "hinge-flex.kicad_pcb").write_text(MINI_PCB)
    (tmp_path / "kforge.toml").write_text(
        f'[board]\nfab = "jlcpcb"\n\n[boards.hinge-flex]\nfab = "{fab}"\n{table}'
    )
    d = Design(source=board / "hinge-flex.kicad_pcb", kind="pcb", **design)
    ctx = Context(repo=tmp_path, pcb=d.source)
    ctx._pcb_design = d
    return ctx


SPEC = 'stiffener_side = "B"\nstiffener_material = "PI"\nstiffener_thickness_mm = 0.2\n'
ONE_LAYER = 'layers = 1\nstiffener_layer = "User.3"\n' + SPEC


def _part(ref="P1", side="F", lands=(FINGER,)):
    return {ref: Part(ref=ref, side=side, lands=lands)}


def test_na_on_a_rigid_process(tmp_path):
    r = FabFlex().run(_ctx(tmp_path, fab="jlcpcb"))
    assert r.status == "na" and "not a flex process" in r.evidence


def test_na_without_a_fab_house(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    assert (
        FabFlex().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")).status
        == "na"
    )


def test_a_single_layer_flex_with_a_filled_stiffener_passes(tmp_path):
    r = FabFlex().run(
        _ctx(tmp_path, table=ONE_LAYER, parts=_part(), graphics=(STIFFENER,))
    )
    assert r.status == "pass", r.findings
    assert "User.3" in r.evidence


def test_a_flex_board_must_say_where_its_stiffener_is(tmp_path):
    """JLCPCB reads a flex board's stiffener from a layer of its own; KiCad
    has no such layer, so the board names the user layer it drew it on."""
    r = FabFlex().run(_ctx(tmp_path, table="layers = 1\n" + SPEC, parts=_part()))
    assert [f.key for f in r.findings] == ["stiffener_layer"]


def test_a_declared_stiffener_layer_with_nothing_on_it_fails(tmp_path):
    r = FabFlex().run(_ctx(tmp_path, table=ONE_LAYER, parts=_part()))
    (f,) = r.findings
    assert f.key == "stiffener" and "User.3" in f.detail


def test_an_outline_is_not_a_stiffener(tmp_path):
    """JLCPCB asks for filled polygons. An unfilled rectangle, or lines
    tracing one, plots as an outline the fab would have to interpret."""
    shapes = (
        Graphic(layer="User.3", kind="rect", filled=False, ref="P1"),
        Graphic(layer="User.3", kind="line", filled=False),
    )
    r = FabFlex().run(_ctx(tmp_path, table=ONE_LAYER, parts=_part(), graphics=shapes))
    (f,) = r.findings
    assert f.key == "stiffener_fill"
    assert "P1" in f.detail and "board" in f.detail


def test_copper_on_b_cu_fails_a_single_layer_board(tmp_path):
    """KiCad keeps B.Cu on every board. On a board declared single-layer,
    anything there would order a two-layer flex, or be dropped from it."""
    th = Land("2", 1, 0, 1, 1, "circle", "thru_hole", 0.5, layers=("*.Cu", "*.Mask"))
    r = FabFlex().run(
        _ctx(
            tmp_path,
            table=ONE_LAYER,
            parts={**_part(lands=(FINGER, th)), **_part("R1", side="B")},
            graphics=(STIFFENER, Graphic(layer="B.Cu", kind="line", filled=False)),
            tracks=(Track(0, 0, 1, 0, 0.2, "B.Cu", "N"),),
            vias=(Via(0, 0, 0.3),),
            zone_outlines=(
                ZoneOutline("GND", ("B.Cu",), True, False, frozenset(), "z1"),
                ZoneOutline(None, ("F&B.Cu",), False, True, frozenset(), "z2"),
            ),
        )
    )
    (f,) = r.findings
    assert f.key == "b_cu"
    for what in ("1 track", "1 via", "R1", "P1 pad 2", "1 zone", "1 drawing"):
        assert what in f.detail, (what, f.detail)


def test_two_layer_flex_may_use_b_cu(tmp_path):
    table = 'layers = 2\nstiffener_layer = "User.3"\n' + SPEC
    r = FabFlex().run(
        _ctx(
            tmp_path,
            table=table,
            parts=_part(),
            graphics=(STIFFENER,),
            tracks=(Track(0, 0, 1, 0, 0.2, "B.Cu", "N"),),
        )
    )
    assert r.status == "pass", r.findings


def test_nextpcb_flex_is_a_flex_process(tmp_path):
    """A hinge flex moved to NextPCB for its rolled-annealed copper (dyad.ink,
    2026-10-06) is held to the same stiffener and single-layer rules."""
    ctx = _ctx(tmp_path, fab="nextpcb-flex", table=ONE_LAYER,
               parts=_part(), graphics=(STIFFENER,))  # fmt: skip
    r = FabFlex().run(ctx)
    assert r.status == "pass", r.evidence


def _spec_keys(tmp_path, spec, fab="jlcpcb-flex"):
    table = 'layers = 1\nstiffener_layer = "User.3"\n' + spec
    r = FabFlex().run(
        _ctx(tmp_path, fab=fab, table=table, parts=_part(), graphics=(STIFFENER,))
    )
    return [f.key for f in r.findings], r


def test_a_flex_board_must_say_what_its_stiffener_is(tmp_path):
    """The drawing says where the stiffener goes; the order also needs its
    side, material and thickness, and no file carried them."""
    keys, r = _spec_keys(tmp_path, "")
    assert keys == ["stiffener_side", "stiffener_material", "stiffener_thickness_mm"]
    assert "PI 0.1/0.15/0.2/0.225/0.25 mm" in r.findings[1].detail


def test_a_stiffener_side_is_f_or_b(tmp_path):
    spec = SPEC.replace('"B"', '"bottom"')
    keys, r = _spec_keys(tmp_path, spec)
    assert keys == ["stiffener_side"] and "'bottom'" in r.findings[0].detail


def test_a_material_the_house_does_not_list_fails(tmp_path):
    keys, _ = _spec_keys(tmp_path, SPEC.replace('"PI"', '"kapton"'))
    assert keys == ["stiffener_material"]


def test_a_thickness_the_house_does_not_list_fails(tmp_path):
    keys, r = _spec_keys(tmp_path, SPEC.replace("0.2", "0.3"))
    assert keys == ["stiffener_thickness_mm"]
    assert "0.1/0.15/0.2/0.225/0.25 mm" in r.findings[0].detail


def test_a_thickness_inside_a_listed_range_passes(tmp_path):
    spec = SPEC.replace('"PI"', '"FR4"').replace("0.2", "0.8")
    keys, _ = _spec_keys(tmp_path, spec)
    assert keys == []


def test_a_thickness_the_house_does_not_publish_must_be_asked(tmp_path):
    """NextPCB's form lists FR4 stiffeners with no thickness."""
    spec = SPEC.replace('"PI"', '"FR4"')
    keys, r = _spec_keys(tmp_path, spec, fab="nextpcb-flex")
    assert keys == ["stiffener_thickness_mm"]
    assert "publishes no FR4" in r.findings[0].detail


def test_a_finding_names_the_table_the_repo_has(tmp_path):
    """dyad.ink keeps its flex settings in [boards.hinge-flex], the folder's
    bare name, for a board at hardware/hinge-flex: the finding names that
    table, not the path the board is also known by."""
    board = tmp_path / "hardware" / "hinge-flex"
    board.mkdir(parents=True)
    (board / "hinge-flex.kicad_pcb").write_text(MINI_PCB)
    (tmp_path / "kforge.toml").write_text(
        '[boards.hinge-flex]\nfab = "jlcpcb-flex"\nlayers = 1\n'
    )
    d = Design(source=board / "hinge-flex.kicad_pcb", kind="pcb", parts=_part())
    ctx = Context(repo=tmp_path, pcb=d.source)
    ctx._pcb_design = d
    details = [f.detail for f in FabFlex().run(ctx).findings]
    assert details and all("[boards.hinge-flex]" in t for t in details)
