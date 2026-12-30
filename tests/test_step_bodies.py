"""Reading where each part's body sits in a board STEP, and the body facts
board step holds it to."""

from __future__ import annotations

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.step_bodies import Body, Box, bodies
from kforge.model import Design, Model3d, Part


def _step(
    sense=".T.", unit="SI_UNIT(.MILLI.,.METRE.)", place=(10.0, 20.0, 1.6), extra=""
):
    """A board assembly holding one part, U1: a solid with a corner at
    (-1, -0.5, 0) and one at (1, 0.5, 0.5), and an arc of radius 0.3 about
    (0, 0, 0.5) standing up in the XZ plane. With sense .T. the arc runs
    over the top to z = 0.8; with .F. it runs underneath, to z = 0.2."""
    x, y, z = place
    return f"""ISO-10303-21;
HEADER;
ENDSEC;
DATA;
#1 = ( LENGTH_UNIT() NAMED_UNIT(*) {unit} );
#2 = CARTESIAN_POINT('',(0.,0.,0.));
#3 = DIRECTION('',(0.,0.,1.));
#4 = DIRECTION('',(1.,0.,0.));
#5 = AXIS2_PLACEMENT_3D('',#2,#3,#4);
#10 = CARTESIAN_POINT('',(-1.,-0.5,0.));
#11 = VERTEX_POINT('',#10);
#12 = CARTESIAN_POINT('',(1.,0.5,0.5));
#13 = VERTEX_POINT('',#12);
#14 = LINE('',#10,#15);
#15 = VECTOR('',#3,1.);
#16 = EDGE_CURVE('',#11,#13,#14,.T.);
#17 = CARTESIAN_POINT('',(0.3,0.,0.5));
#18 = VERTEX_POINT('',#17);
#19 = CARTESIAN_POINT('',(-0.3,0.,0.5));
#20 = VERTEX_POINT('',#19);
#21 = CARTESIAN_POINT('',(0.,0.,0.5));
#22 = DIRECTION('',(0.,-1.,0.));
#23 = AXIS2_PLACEMENT_3D('',#21,#22,#4);
#24 = CIRCLE('',#23,0.3);
#25 = EDGE_CURVE('',#18,#20,#24,{sense});
{extra}#30 = CLOSED_SHELL('',(#16,#25{",#60" if extra else ""}));
#31 = MANIFOLD_SOLID_BREP('a name; with a semicolon',#30);
#32 = ADVANCED_BREP_SHAPE_REPRESENTATION('',(#31,#5),#99);
#33 = SHAPE_REPRESENTATION('',(#5),#99);
#34 = SHAPE_REPRESENTATION_RELATIONSHIP('','',#33,#32);
#40 = SHAPE_REPRESENTATION('',(#5),#99);
#41 = CARTESIAN_POINT('',({x},{y},{z}));
#43 = AXIS2_PLACEMENT_3D('',#41,#3,#4);
#44 = ITEM_DEFINED_TRANSFORMATION('','',#5,#43);
#45 = ( REPRESENTATION_RELATIONSHIP('','',#33,#40)
  REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#44)
  SHAPE_REPRESENTATION_RELATIONSHIP() );
#46 = CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#45,#47);
#47 = PRODUCT_DEFINITION_SHAPE('','',#48);
#48 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','U1','',#90,#91,$);
ENDSEC;
END-ISO-10303-21;
"""


def _close(a, b):
    return all(abs(p - q) < 1e-9 for p, q in zip(a, b))


def test_a_body_is_boxed_where_its_occurrence_places_it():
    found = bodies(_step())
    assert set(found) == {"U1"}
    u1 = found["U1"]
    assert _close(u1.box.lo, (9.0, 19.5, 1.6))
    assert _close(u1.box.hi, (11.0, 20.5, 2.4))  # the arc's top, 0.8 up
    assert u1.placed_z == pytest.approx((1.6,))


def test_an_arc_is_bounded_by_the_part_it_spans_not_its_whole_circle():
    """Run the other way, the same arc passes underneath: its top is no
    longer the circle's, and the solid's corner is the highest point."""
    box = bodies(_step(sense=".F."))["U1"].box
    assert box.hi[2] == pytest.approx(1.6 + 0.5)
    assert box.lo[2] == pytest.approx(1.6)


# A torus lying flat on top of the solid, as a rounded rim would: centre
# (0, 0, 0.45), axis z, major radius 0.2, minor 0.05. It reaches 0.25 from
# its axis but only 0.05 along it, so its top is at 0.5.
_TORUS = """#60 = ADVANCED_FACE('',(),#61,.T.);
#61 = TOROIDAL_SURFACE('',#63,0.2,0.05);
#62 = CARTESIAN_POINT('',(0.,0.,0.45));
#63 = AXIS2_PLACEMENT_3D('',#62,#3,#4);
"""


def test_a_torus_is_bounded_by_its_own_extent_along_its_axis():
    """MRBP's USB-C shell came out 0.97 mm longer than its solid: a torus
    was boxed by its full radius on every axis, though along its own axis
    it reaches only its minor radius."""
    u1 = bodies(_step(sense=".F.", extra=_TORUS))["U1"]
    assert u1.box.hi[2] == pytest.approx(1.6 + 0.5)  # the arc's and torus' top
    assert u1.box.lo[0] == pytest.approx(9.0)  # radially, still inside the body


def _patch(sense=".T.", loop=".T.", edges=(1, 2, 3, 4), quarter=True):
    """A quarter-turn fillet on a torus about z at (-0.9, -0.4, 0.1), major
    radius 1.0, minor 0.3: u and v both from 0 to 90 degrees, so it spans
    x 0.1 to 0.4, y -0.4 to 0.9 and z 0.1 to 0.4, inside the solid's box
    but for y. The whole torus would reach x and y of -2.2 and -1.7.
    Its edges: v = 0 out along u (#71), up v at u = 90 (#72), back along
    u at v = 90 (#73), and down v at u = 0 (#74)."""
    cx, cy, cz = -0.9, -0.4, 0.1

    def point(n, x, y, z):
        return (
            f"#{n} = CARTESIAN_POINT('',({cx + x},{cy + y},{cz + z}));\n"
            f"#{n + 1} = VERTEX_POINT('',#{n});\n"
        )

    def circle(n, centre, axis, ref, r, a, b):
        return (
            f"#{n} = CARTESIAN_POINT('',({cx + centre[0]},{cy + centre[1]},"
            f"{cz + centre[2]}));\n"
            f"#{n + 1} = DIRECTION('',{axis});\n#{n + 2} = DIRECTION('',{ref});\n"
            f"#{n + 3} = AXIS2_PLACEMENT_3D('',#{n},#{n + 1},#{n + 2});\n"
            f"#{n + 4} = CIRCLE('',#{n + 3},{r});\n"
            f"#{n + 5} = EDGE_CURVE('',#{a},#{b},#{n + 4},.T.);\n"
        )

    oriented = ",".join(f"#{70 + e}" for e in edges)
    return (
        point(110, 1.3, 0, 0) + point(112, 0, 1.3, 0)
        + point(114, 0, 1.0, 0.3) + point(116, 1.0, 0, 0.3)
        + circle(120, (0, 0, 0), "(0.,0.,1.)", "(1.,0.,0.)", 1.3, 111, 113)
        + circle(130, (0, 1.0, 0), "(1.,0.,0.)", "(0.,1.,0.)", 0.3, 113, 115)
        + circle(140, (0, 0, 0.3), "(0.,0.,1.)", "(1.,0.,0.)", 1.0, 117, 115)
        + circle(150, (1.0, 0, 0), "(0.,-1.,0.)", "(1.,0.,0.)", 0.3, 111, 117)
        + f"""#60 = ADVANCED_FACE('',(#69),#61,{sense});
#61 = TOROIDAL_SURFACE('',#63,1.0,0.3);
#62 = CARTESIAN_POINT('',({cx},{cy},{cz}));
#63 = AXIS2_PLACEMENT_3D('',#62,#3,#4);
#69 = FACE_OUTER_BOUND('',#70,{loop});
#70 = EDGE_LOOP('',({oriented}));
#71 = ORIENTED_EDGE('',*,*,#125,.T.);
#72 = ORIENTED_EDGE('',*,*,#135,.T.);
#73 = ORIENTED_EDGE('',*,*,#145,.F.);
#74 = ORIENTED_EDGE('',*,*,#155,.F.);
"""
    )  # fmt: skip


def _own_box(extra):
    return bodies(_step(sense=".F.", extra=extra, place=(0.0, 0.0, 0.0)))["U1"].box


def test_a_fillet_is_bounded_by_its_own_patch_of_the_torus():
    """ICARUS Rev B's L1, a 2.0 x 1.6 mm inductor, read 4.06 mm square: its
    corners are patches of a torus 2.03 mm in outer radius, and each was
    boxed as the whole torus."""
    box = _own_box(_patch())
    assert box.lo == pytest.approx((-1.0, -0.5, 0.0), abs=0.01)
    assert box.hi == pytest.approx((1.0, 0.9, 0.5), abs=0.01)
    # Never smaller than the body, whatever the flattening.
    assert box.hi[1] >= 0.9


def test_a_patch_never_reaches_past_its_whole_torus():
    """The allowance for flattening put 2 um on MRBP's USB-C shell."""
    assert _own_box(_patch()).hi[1] == pytest.approx(0.9, abs=1e-9)


def test_a_face_is_the_side_of_its_edges_the_file_says():
    """The same four edges run the other way bound the rest of the torus."""
    assert _own_box(_patch(sense=".F.")).lo[0] == pytest.approx(-2.2)
    assert _own_box(_patch(loop=".F.")).lo[0] == pytest.approx(-2.2)
    both = _own_box(_patch(sense=".F.", loop=".F."))
    assert both.lo[0] == pytest.approx(-1.0)


def test_a_torus_face_whose_edges_do_not_close_is_boxed_whole():
    assert _own_box(_patch(edges=(1, 2, 3))).lo[0] == pytest.approx(-2.2)


def test_a_file_in_inches_is_read_in_millimetres():
    unit = "CONVERSION_BASED_UNIT('INCH',#7)"
    box = bodies(_step(unit=unit, place=(0.0, 0.0, 0.0)))["U1"].box
    assert box.hi[0] == pytest.approx(25.4)


def test_what_the_reader_cannot_follow_is_refused_not_guessed():
    with pytest.raises(ForgeError, match="length unit"):
        bodies(_step(unit="SI_UNIT(.MICRO.,.METRE.)"))
    with pytest.raises(ForgeError, match="mapped items"):
        bodies(_step() + "\nDATA;\n#200 = MAPPED_ITEM('',#201,#5);\n")
    with pytest.raises(ForgeError, match="not a STEP file"):
        bodies("<html>")


# Faces and heights, on bodies built by hand.


def _design(*parts):
    return Design(
        source=Path("x.kicad_pcb"), kind="pcb", parts={p.ref: p for p in parts}
    )


def _part(ref, side="F", lcsc=None, dz=0.0):
    return Part(
        ref=ref,
        side=side,
        lcsc=lcsc,
        models=(Model3d(f"{ref}.step", offset=(0, 0, dz)),),
    )


def _body(lo_z, hi_z, placed_z):
    return Body(Box((0.0, 0.0, lo_z), (1.0, 1.0, hi_z)), (placed_z,))


def _fact(lcsc, above, below=0.0):
    from kforge.facts.bodies import BodyFact
    from kforge.facts.identity import PartId

    ident = PartId("ACME", "ACME", f"MPN{lcsc}", lcsc=lcsc)
    return BodyFact(ident, above, below, "a datasheet, p.1", "2026-12-11")


def test_each_side_s_face_is_where_its_parts_sit_less_their_offset():
    """KiCad mounts front parts on one face and back parts on the other;
    a model's z offset moves it off its face, the other way on the back."""
    from kforge.board.step import faces

    design = _design(_part("R1"), _part("J1", dz=0.79), _part("R2", side="B", dz=0.2))
    found = {
        "R1": _body(0.795, 1.3, 0.795),
        "J1": _body(0.0, 3.0, 0.795 + 0.79),
        "R2": _body(-0.5, -0.085, -0.085 - 0.2),
    }
    assert faces(design, found) == pytest.approx({"F": 0.795, "B": -0.085})

    found["R1"] = _body(0.9, 1.3, 0.9)
    with pytest.raises(ForgeError, match="front parts do not sit on one face"):
        faces(design, found)


def test_a_body_is_held_to_its_fact_on_either_side():
    from kforge.board.step import height_problems

    # Each part's fact by reference, as facts_by_ref finds them.
    facts = {"J1": _fact("C1", 2.36, 0.8), "U3": _fact("C2", 0.9)}
    facts["U4"] = facts["U3"]
    design = _design(
        _part("J1", lcsc="C1"), _part("U3", lcsc="C2"), _part("U4", side="B", lcsc="C2")
    )
    found = {
        "J1": _body(0.0, 3.16, 0.8),  # 2.36 above, 0.8 below: right
        "U3": _body(-0.15, 0.8, 0.8),  # sunk 0.95: its top is at the face
        "U4": _body(-0.9, 0.0, 0.0),  # on the back, 0.9 down: right
    }
    problems = height_problems(design, found, facts)
    assert len(problems) == 1
    assert problems[0].startswith("U3 (ACME MPNC2): its top is 0.00 mm above the board")
    assert "reaches 0.95 mm below the face, the fact says 0" in problems[0]


def test_parts_without_a_fact_are_not_measured():
    from kforge.board.step import height_problems

    design = _design(_part("R1", lcsc="C9"))
    assert height_problems(design, {}, {"J1": _fact("C1", 1.0)}) == []


def test_each_part_finds_its_body_fact_by_maker_and_mpn_or_lcsc_number(tmp_path):
    """facts_by_ref finds a part's fact as SCH-DATASHEET finds a part fact:
    by Manufacturer and MPN, else by the LCSC number the fact carries. A
    part whose fields contradict each other is refused, not guessed."""
    from kforge.board.step import facts_by_ref
    from kforge.facts.bodies import load_bodies

    facts = load_bodies()
    by_lcsc = Part(ref="U1", lcsc="C2072359")
    by_mpn = Part(ref="U2", manufacturer="TEXAS INSTRUMENTS", mpn="TPS63802DLAR")
    neither = Part(ref="R1", lcsc="C25804")
    found = facts_by_ref([by_lcsc, by_mpn, neither], facts)
    assert {ref: f.ident.stem for ref, f in found.items()} == {
        "U1": "TI__TPS610997YFFR",
        "U2": "TI__TPS63802DLAR",
    }
    wrong = Part(ref="U3", lcsc="C2072359", manufacturer="TI", mpn="TPS63802DLAR")
    with pytest.raises(ForgeError, match="U3: its Manufacturer and MPN find"):
        facts_by_ref([wrong], facts)
    doubtful = Part(ref="U4", lcsc="C2072359", mpn="TPS610997YFFT")
    with pytest.raises(ForgeError, match="U4: its MPN is TPS610997YFFT"):
        facts_by_ref([doubtful], facts)


# The facts.


def _write(folder, name, text):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def test_a_repo_s_own_body_fact_wins_and_a_bad_one_is_refused(tmp_path):
    from kforge.facts.bodies import load_bodies
    from kforge.facts.identity import PartKey

    key = PartKey("ShouHan", "TYPE-C 16P CB0.8 073")
    shipped = load_bodies()
    assert shipped[key].height_below_mm == 0.8
    own = tmp_path / "kforge.facts" / "bodies"
    me = 'manufacturer = "SHOU HAN"\nmpn = "TYPE-C 16P CB0.8 073"\n'
    name = "ShouHan__TYPE-C_16P_CB0.8_073.toml"
    _write(
        own,
        name,
        me + 'lcsc = "C2906289"\nheight_above_mm = 2.5\n'
        'source = "a drawing, p.2"\nverified_on = "2026-12-11"\n',
    )
    fact = load_bodies(tmp_path)[key]
    assert (fact.height_above_mm, fact.height_below_mm) == (2.5, 0.0)

    for text, match in [
        (me + 'height_above_mm = 2.5\nverified_on = "d"\n', "source"),
        (me.replace("073", "074") + 'height_above_mm = 2.5\nsource = "s"\nverified_on = "d"\n', "name it ShouHan__TYPE-C_16P_CB0.8_074.toml"),
        (me + 'height_above_mm = -1\nsource = "s"\nverified_on = "d"\n', "0 or more"),
        (me + 'height_mm = 1\nheight_above_mm = 1\nsource = "s"\nverified_on = "d"\n', "unknown"),
    ]:  # fmt: skip
        _write(own, name, text)
        with pytest.raises(ForgeError, match=match):
            load_bodies(tmp_path)
    # A body fact filed by LCSC number, as before the re-key, is still read,
    # in place of the shipped fact for that number.
    (own / name).unlink()
    _write(
        own,
        "C2906289.toml",
        'lcsc = "C2906289"\nmpn = "X"\nheight_above_mm = 2.5\nsource = "s"\nverified_on = "d"\n',
    )
    bodies = load_bodies(tmp_path)
    assert key not in bodies  # its MPN is not the shipped fact's
    (fact,) = [f for f in bodies.values() if f.ident.lcsc == "C2906289"]
    assert fact.ident.legacy and fact.height_above_mm == 2.5


def test_every_shipped_body_fact_cites_a_page():
    from kforge.facts.bodies import load_bodies

    for fact in load_bodies().values():
        assert "p." in fact.source, fact.ident.label


# --- the spline edges a rounded corner can have


def _spline_edge(mults="(3,3)", knots="(0.,1.)"):
    """_patch, its first edge drawn as the quadratic rational spline that is
    exactly a quarter circle, as a CAD exporter writes one."""
    text = _patch()
    control = "#160 = CARTESIAN_POINT('',(0.4,0.9,0.1));\n"
    spline = (
        "#124 = ( BOUNDED_CURVE() B_SPLINE_CURVE(2,(#110,#160,#112),.UNSPECIFIED.,"
        f".F.,.F.) B_SPLINE_CURVE_WITH_KNOTS({mults},{knots},.UNSPECIFIED.) CURVE() "
        "GEOMETRIC_REPRESENTATION_ITEM() "
        "RATIONAL_B_SPLINE_CURVE((1.,0.7071067811865476,1.)) REPRESENTATION_ITEM('') );\n"
    )
    old = next(ln for ln in text.splitlines(True) if ln.startswith("#124 = CIRCLE"))
    return text.replace(old, control + spline)


def test_a_spline_edge_is_traced():
    assert _own_box(_spline_edge()).lo[0] == pytest.approx(-1.0, abs=0.01)


def test_a_spline_that_does_not_add_up_leaves_the_whole_torus():
    """The counts are the file's own: one asking for 10^15 knots is not
    written out to see."""
    for mults in ("(3,1000000000000000)", "(3,2)", "(3)"):
        assert _own_box(_spline_edge(mults)).lo[0] == pytest.approx(-2.2)
    assert _own_box(_spline_edge(knots="(1.,0.)")).lo[0] == pytest.approx(-2.2)
