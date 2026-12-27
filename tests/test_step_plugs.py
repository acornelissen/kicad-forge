"""Mated plugs: their facts, where board step places them, and the solids it
writes into the STEP."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from test_step_bodies import _step as _bare_step

from kforge import ForgeError
from kforge.board.step_bodies import Body, Box, bodies
from kforge.board.step_plugs import (
    Plug,
    add_plugs,
    add_plugs_to_file,
    plug,
    plugs_for,
)
from kforge.facts.identity import PartId, PartKey
from kforge.facts.plugs import PlugFact, load_plugs
from kforge.kicad import library_dir
from kforge.model import Design, Model3d, Part

FP = "Lib:PLUG-FP"


def _part(ref="J1", side="F", turn=0.0, footprint=FP, lcsc="C1"):
    return Part(
        ref=ref,
        side=side,
        rotation_deg=turn,
        footprint=footprint,
        lcsc=lcsc,
        models=(Model3d(f"{ref}.step"),),
    )


def _body():
    """A 4 x 2 mm body centred on (10, 20) in the STEP, 1 mm tall."""
    return Body(Box((8.0, 19.0, 0.8), (12.0, 21.0, 1.8)), (0.8,))


_ID = PartId("ACME", "ACME", "M", lcsc="C1")


def _turns(axis=(1.0, -0.5), reach=2.0, base=0.0, height=3.0):
    return PlugFact(
        _ID, "PLUG-FP", "turns", base, height, "p.1", "2026-12-11",
        axis_mm=axis, reach_mm=reach,
    )  # fmt: skip


def _fixed(side="-y", length=3.0, width=1.5, height=2.0):
    return PlugFact(
        _ID, "PLUG-FP", "fixed", 0.0, height, "p.1", "2026-12-11",
        side=side, length_mm=length, width_mm=width,
    )  # fmt: skip


def _centre(p: Plug):
    xs = [x for x, _ in p.outline]
    ys = [y for _, y in p.outline]
    return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2


def _extent(p: Plug):
    xs = [x for x, _ in p.outline]
    ys = [y for _, y in p.outline]
    return min(xs), max(xs), min(ys), max(ys)


def _step(**kw):
    """test_step_bodies' assembly, with the product records KiCad writes for
    the board itself, which a plug is added under."""
    text = _bare_step(**kw)
    top = (
        "#80 = APPLICATION_CONTEXT('core data');\n"
        "#81 = PRODUCT_CONTEXT('',#80,'mechanical');\n"
        "#82 = PRODUCT('board','board','',(#81));\n"
        "#83 = PRODUCT_DEFINITION_FORMATION('','',#82);\n"
        "#84 = PRODUCT_DEFINITION_CONTEXT('part definition',#80,'design');\n"
        "#90 = PRODUCT_DEFINITION('design','',#83,#84);\n"
        "#94 = PRODUCT_DEFINITION_SHAPE('','',#90);\n"
        "#95 = SHAPE_DEFINITION_REPRESENTATION(#94,#40);\n"
    )
    end = text.rfind("ENDSEC;")
    return text[:end] + top + text[end:]


# Placing.


@pytest.mark.parametrize(
    "side, turn, want",
    [
        # Footprint frame is y down, the STEP's y up: (1, -0.5) is right
        # and up on the front at 0 degrees.
        ("F", 0.0, (11.0, 20.5)),
        # KiCad turns a part counter-clockwise as seen from the front.
        ("F", 90.0, (9.5, 21.0)),
        ("F", 180.0, (9.0, 19.5)),
        # A back part is stored mirrored in y, then turned.
        ("B", 0.0, (11.0, 19.5)),
    ],
)
def test_a_turning_plug_sits_on_its_post_wherever_the_part_turns(side, turn, want):
    p = plug(_part(side=side, turn=turn), _turns(), _body(), 0.8)
    assert _centre(p) == pytest.approx(want)


def test_a_turning_plug_holds_its_whole_circle():
    """The prism is drawn around the circle: every point of the circle is
    inside it, and it is no more than a few hundredths larger."""
    p = plug(_part(), _turns(axis=(0.0, 0.0), reach=2.0), _body(), 0.8)
    lo_x, hi_x, lo_y, hi_y = _extent(p)
    assert (lo_x, hi_x, lo_y, hi_y) == pytest.approx((8.0, 12.0, 18.0, 22.0))
    for x, y in p.outline:
        assert 2.0 <= math.hypot(x - 10, y - 20) <= 2.0 / math.cos(math.pi / 24) + 1e-9


def test_a_plug_runs_from_its_base_to_its_height_off_either_face():
    front = plug(_part(), _turns(base=0.8, height=3.3), _body(), 0.8)
    assert (front.z0, front.z1) == pytest.approx((1.6, 4.1))
    back = plug(_part(side="B"), _turns(base=0.8, height=3.3), _body(), -0.085)
    assert (back.z0, back.z1) == pytest.approx((-3.385, -0.885))


@pytest.mark.parametrize(
    "side, turn, want",
    [
        # Out of the body's -y side in the footprint, which is up in the
        # STEP at 0 degrees: from the body's top edge, 3 mm further.
        ("-y", 0.0, (9.25, 10.75, 21.0, 24.0)),
        ("+x", 0.0, (12.0, 15.0, 19.25, 20.75)),
        ("-y", 90.0, (5.0, 8.0, 19.25, 20.75)),
        ("-y", 180.0, (9.25, 10.75, 16.0, 19.0)),
    ],
)
def test_a_fixed_plug_comes_out_of_its_side(side, turn, want):
    p = plug(_part(turn=turn), _fixed(side=side), _body(), 0.8)
    assert _extent(p) == pytest.approx(want)


def test_what_cannot_be_placed_is_refused():
    with pytest.raises(ForgeError, match="multiple of 90"):
        plug(_part(turn=45.0), _fixed(), _body(), 0.8)
    with pytest.raises(ForgeError, match="measured on footprint PLUG-FP"):
        plug(_part(footprint="Lib:OTHER"), _turns(), _body(), 0.8)
    design = Design(source=Path("x"), kind="pcb", parts={"J1": _part()})
    with pytest.raises(ForgeError, match="no body in the STEP"):
        plugs_for(design, {}, {"F": 0.8}, {"J1": _turns()})


def test_only_parts_with_a_plug_fact_get_one():
    parts = {"J1": _part(), "J2": _part("J2", lcsc="C9")}
    design = Design(source=Path("x"), kind="pcb", parts=parts)
    found = {"J1": _body(), "J2": _body()}
    # Each part's fact by reference, as facts_by_ref finds them.
    out = plugs_for(design, found, {"F": 0.8}, {"J1": _turns()})
    assert [p.name for p in out] == ["J1 mated plug"]


# Writing.


def test_a_written_plug_is_read_back_as_its_own_occurrence():
    text = _step()
    p = plug(_part(), _turns(axis=(0.0, 0.0)), _body(), 0.8)
    out = add_plugs(text, [p])
    found = bodies(out)
    assert set(found) == {"U1", "J1 mated plug"}
    assert found["U1"] == bodies(text)["U1"]
    box = found["J1 mated plug"].box
    assert box.lo == pytest.approx((8.0, 18.0, 0.8))
    assert box.hi == pytest.approx((12.0, 22.0, 3.8))
    assert out.rstrip().endswith("END-ISO-10303-21;")


def test_a_plug_s_name_is_quoted_and_nothing_else_changes():
    text = _step()
    p = Plug("J'1 mated plug", ((0, 0), (1, 0), (1, 1), (0, 1)), 0.0, 1.0)
    out = add_plugs(text, [p])
    assert "'J''1 mated plug'" in out
    assert out.startswith(text[: text.rfind("ENDSEC;")])
    assert add_plugs(text, []) == text


def test_a_name_past_ascii_is_escaped_as_step_writes_it():
    p = Plug("J\\1 Ω mated plug", ((0, 0), (1, 0), (1, 1), (0, 1)), 0.0, 1.0)
    out = add_plugs(_step(), [p])
    assert "'J\\\\1 \\X2\\03A9\\X0\\ mated plug'" in out
    out.encode("ascii")


def test_the_file_keeps_every_byte_kicad_wrote(tmp_path):
    """A byte that is not UTF-8, in a model's name, comes out as it went in:
    the plug's records are spliced into the file, not the file re-encoded."""
    raw = _step().encode().replace(b"a name; with a semicolon", b"caf\xe9")
    path = tmp_path / "board.step"
    path.write_bytes(raw)
    p = Plug("J1 mated plug", ((0, 0), (1, 0), (1, 1), (0, 1)), 0.0, 1.0)
    add_plugs_to_file(path, [p], raw.decode(errors="replace"))
    out = path.read_bytes()
    end = raw.rfind(b"ENDSEC;")
    assert out.startswith(raw[:end]) and out.endswith(raw[end:])
    assert b"caf\xe9" in out
    assert "J1 mated plug" in bodies(out.decode(errors="replace"))


def test_a_file_in_inches_gets_its_plug_in_inches():
    text = _step(unit="CONVERSION_BASED_UNIT('INCH',#7)", place=(0.0, 0.0, 0.0))
    p = Plug("P mated plug", ((0, 0), (25.4, 0), (25.4, 25.4), (0, 25.4)), 0, 2.54)
    box = bodies(add_plugs(text, [p]))["P mated plug"].box
    assert box.hi == pytest.approx((25.4, 25.4, 2.54))


# The facts.


def _write(folder, name, text):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


_TURNS = (
    'manufacturer = "ACME"\nmpn = "X"\nlcsc = "C5"\nfootprint = "F"\nkind = "turns"\n'
    "axis_mm = [1.0, 2]\nreach_mm = 4\nbase_mm = 0.8\nheight_mm = 3.3\n"
    'source = "a drawing, p.2"\nverified_on = "2026-12-11"\n'
)
_FIXED = (
    'manufacturer = "ACME"\nmpn = "X"\nlcsc = "C5"\nfootprint = "F"\nkind = "fixed"\nside = "+y"\n'
    "length_mm = 4\nwidth_mm = 5\nheight_mm = 3\n"
    'source = "a drawing, p.2"\nverified_on = "2026-12-11"\n'
)


def test_a_repo_s_plug_facts_are_read(tmp_path):
    own = tmp_path / "kforge.facts" / "plugs"
    _write(own, "ACME__X.toml", _TURNS)
    fact = load_plugs(tmp_path)[PartKey("ACME", "X")]
    assert (fact.kind, fact.axis_mm, fact.reach_mm) == ("turns", (1.0, 2.0), 4.0)
    assert (fact.base_mm, fact.height_mm) == (0.8, 3.3)
    _write(own, "ACME__X.toml", _FIXED)
    fact = load_plugs(tmp_path)[PartKey("ACME", "X")]
    assert (fact.side, fact.length_mm, fact.width_mm, fact.base_mm) == (
        "+y", 4.0, 5.0, 0.0
    )  # fmt: skip


@pytest.mark.parametrize(
    "text, match",
    [
        (_TURNS.replace('kind = "turns"', 'kind = "slides"'), "kind must be"),
        (_FIXED.replace('side = "+y"', 'side = "up"'), "side must be one of"),
        (_TURNS.replace("height_mm = 3.3", "height_mm = 0.5"), "above base_mm"),
        (_TURNS.replace("reach_mm = 4", "reach_mm = 0"), "more than 0"),
        (_TURNS.replace("axis_mm = [1.0, 2]", "axis_mm = [1]"), r"\[x, y\]"),
        (_TURNS + 'side = "+x"\n', "unknown"),
        (_TURNS.replace('footprint = "F"\n', ""), "needs footprint"),
        (_TURNS.replace('source = "a drawing, p.2"\n', ""), "needs source"),
        (_TURNS.replace('mpn = "X"', 'mpn = "Y"'), "name it ACME__Y.toml"),
        (_TURNS.replace('manufacturer = "ACME"\n', ""), "needs manufacturer"),
    ],
)
def test_a_bad_plug_fact_is_refused(tmp_path, text, match):
    _write(tmp_path / "kforge.facts" / "plugs", "ACME__X.toml", text)
    with pytest.raises(ForgeError, match=match):
        load_plugs(tmp_path)


def test_every_shipped_plug_fact_cites_a_page():
    for fact in load_plugs().values():
        assert "p." in fact.source, fact.ident.label


# Through KiCad.

FIX = Path(__file__).parent / "fixtures"
# KiCad's 3D models wherever the installed KiCad keeps them, as kforge
# itself finds them: its KICADn_3DMODEL_DIR, else the stock folder.
_MODELS = library_dir("3dmodels")


@pytest.mark.kicad
@pytest.mark.pcbnew
@pytest.mark.skipif(
    _MODELS is None or not _MODELS.is_dir(),
    reason="KiCad's 3D model library not installed",
)
def test_board_step_adds_a_plug_on_its_part_and_leaves_it_out_when_asked(tmp_path):
    """U1 is an NE555P (C46749) in DIP-8. A repo's plug fact for it puts a
    plug 2 mm round on its middle, from 3 mm to 5 mm above the board."""
    from kforge.board import sync
    from kforge.board.step import export_step

    pcb = tmp_path / "small.kicad_pcb"
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         placements={"U1": (20.0, 15.0, 0.0, "F")}, copper_layers=2)  # fmt: skip
    _write(
        tmp_path / "kforge.facts" / "plugs",
        "TI__NE555P.toml",
        'manufacturer = "Texas Instruments"\nmpn = "NE555P"\nlcsc = "C46749"\n'
        'footprint = "Package_DIP:DIP-8_W7.62mm"\n'
        'kind = "turns"\nreach_mm = 2\nbase_mm = 3\nheight_mm = 5\n'
        'source = "a test, p.1"\nverified_on = "2026-12-11"\n',
    )
    out = tmp_path / "out" / "small.step"

    report = export_step(pcb, out, repo=tmp_path)

    found = bodies(out.read_text(errors="replace"))
    assert report.plugs == 1
    u1, plug_box = found["U1"].box, found["U1 mated plug"].box
    middle = [(a + b) / 2 for a, b in zip(u1.lo, u1.hi)]
    assert plug_box.lo[:2] == pytest.approx((middle[0] - 2, middle[1] - 2))
    face = found["U1"].placed_z[0]
    assert (plug_box.lo[2] - face, plug_box.hi[2] - face) == pytest.approx((3, 5))

    report = export_step(pcb, out, repo=tmp_path, plugs=False)
    assert report.plugs == 0
    assert "U1 mated plug" not in bodies(out.read_text(errors="replace"))
