"""kforge lib footprint: the pass every easyeda2kicad footprint needed before
use - its 3D model found from any project, its file in KiCad's current
format, and its pads set to a measured land fact."""

from __future__ import annotations

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.kicad import kicad_major

LEGACY = """(module easyeda2kicad:WSON-6 (layer F.Cu) (tedit 5DC5F6A4)
  (attr smd)
  (fp_text reference REF** (at 0 -2) (layer F.SilkS) (effects (font (size 1 1) (thickness 0.15))))
  (fp_text value WSON-6 (at 0 2) (layer F.Fab) (effects (font (size 1 1) (thickness 0.15))))
  (pad 1 smd rect (at -1.03 -0.65) (size 0.61 0.36) (layers F.Cu F.Paste F.Mask))
  (pad 2 smd rect (at -1.03 0) (size 0.61 0.36) (layers F.Cu F.Paste F.Mask))
  (pad 3 smd rect (at 0 1.03 90) (size 0.61 0.36) (layers F.Cu F.Paste F.Mask))
  (model "hardware/lib/x.3dshapes/WSON-6.wrl"
    (at (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))
)
"""

# What the datasheet says: pads 1 and 2 0.45 x 0.30 at x -0.975; pad 3,
# turned a quarter in the footprint, 0.45 long across y.
FACT = """mpn = "PART-1"
footprint = "WSON-6"
pad_count = 3
pads = [[-0.975, -0.65, 0.45, 0.3], [-0.975, 0.0, 0.45, 0.3], [0.0, 0.975, 0.3, 0.45]]
source = "Example datasheet, Figure 9 example board layout"
verified_on = "2026-10-01"
"""


def _repo(tmp_path, fact=FACT):
    pretty = tmp_path / "hardware" / "lib" / "x.pretty"
    pretty.mkdir(parents=True)
    (pretty / "WSON-6.kicad_mod").write_text(LEGACY)
    models = tmp_path / "hardware" / "lib" / "x.3dshapes"
    models.mkdir()
    (models / "WSON-6.wrl").write_text("#VRML V2.0 utf8\n")
    (tmp_path / "hardware" / "main").mkdir()
    if fact:
        lands = tmp_path / "kforge.facts" / "lands"
        lands.mkdir(parents=True)
        (lands / "PART-1___WSON-6.toml").write_text(fact)
    return tmp_path, pretty / "WSON-6.kicad_mod"


def test_a_repo_relative_model_path_becomes_project_relative(tmp_path):
    """easyeda2kicad writes the model path relative to where it ran, but
    KiCad resolves a relative path from the project folder, so no model
    loaded in either project."""
    from kforge.lib.footprint import model_paths

    repo, fp = _repo(tmp_path)
    out = model_paths(fp.read_text(), repo, repo / "hardware" / "main")
    assert '(model "${KIPRJMOD}/../lib/x.3dshapes/WSON-6.wrl"' in out


def test_a_model_path_to_nothing_is_refused(tmp_path):
    from kforge.lib.footprint import model_paths

    repo, fp = _repo(tmp_path)
    (repo / "hardware" / "lib" / "x.3dshapes" / "WSON-6.wrl").unlink()
    with pytest.raises(ForgeError, match="no file"):
        model_paths(fp.read_text(), repo, repo / "hardware" / "main")


def test_an_absolute_or_variable_model_path_is_left_alone(tmp_path):
    from kforge.lib.footprint import model_paths

    repo, _ = _repo(tmp_path)
    text = '(footprint "X" (model "${KICAD10_3DMODEL_DIR}/R.3dshapes/R.step"))'
    assert model_paths(text, repo, repo / "hardware" / "main") == text


def test_pads_take_the_land_fact_s_position_and_size(tmp_path):
    from kforge.facts import load_lands
    from kforge.lib.footprint import apply_land
    from kforge.sexpr import parse

    repo, fp = _repo(tmp_path)
    fact = load_lands(repo)[("PART-1", "WSON-6")]
    out = apply_land(fp.read_text(), fact)
    pads = {
        p.atom(): (tuple(p.need("at").atoms()), tuple(p.need("size").atoms()))
        for p in parse(out).all("pad")
    }
    assert pads == {
        "1": (("-0.975", "-0.65"), ("0.45", "0.3")),
        "2": (("-0.975", "0"), ("0.45", "0.3")),
        # Turned a quarter in the footprint, so its size is written along
        # its own axes: 0.45 x 0.3, which lies 0.3 wide and 0.45 tall.
        "3": (("0", "0.975", "90"), ("0.45", "0.3")),
    }


def test_a_land_that_cannot_be_matched_pad_for_pad_is_refused(tmp_path):
    """Fact pads carry no numbers, so each is matched to the nearest pad.
    A fact pad that lands nowhere near one is a different land, not a
    correction; kforge will not guess which pad it meant."""
    from kforge.facts import load_lands
    from kforge.lib.footprint import apply_land

    repo, fp = _repo(tmp_path, FACT.replace("[0.0, 0.975,", "[1.5, 0.975,"))
    fact = load_lands(repo)[("PART-1", "WSON-6")]
    with pytest.raises(ForgeError, match="no pad near"):
        apply_land(fp.read_text(), fact)


@pytest.mark.kicad
def test_fix_footprint_runs_every_step_and_kicad_reads_the_result(tmp_path):
    from kforge.lib.footprint import fix_footprint
    from kforge.model.footprint_lib import load_footprint

    repo, fp = _repo(tmp_path)
    report = fix_footprint(fp, repo=repo, project=repo / "hardware" / "main")
    assert report.upgraded and report.model_fixed and report.land == "PART-1"
    text = fp.read_text()
    # A bare (footprint ...) that KiCad 10 and 11 both open, whichever
    # wrote it: not the legacy (module ...), nor KiCad 11's
    # (kicad_footprint_lib ...) wrapper, which KiCad 10 cannot load.
    assert text.startswith("(footprint") and "${KIPRJMOD}/../lib/" in text
    assert "(version 20260206)" in text or kicad_major() == 10
    loaded = load_footprint(Path(fp))
    assert loaded.name == "WSON-6" and not loaded.legacy_format


CRYSTAL = """(footprint "OSC-SMD_4P"
\t(version 20240108)
\t(layer "F.Cu")
\t(fp_line (start -1.6 -1.25) (end 1.6 -1.25) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))
\t(fp_line (start 1.6 -1.25) (end 1.6 1.25) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))
\t(fp_line (start 1.6 1.25) (end -1.6 1.25) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))
\t(fp_line (start -1.6 1.25) (end -1.6 -1.25) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))
\t(fp_line (start -1.6 -1.25) (end 1.6 -1.25) (stroke (width 0.1) (type default)) (layer "F.Fab"))
\t(pad "1" smd rect (at -1.1 0.8) (size 1.4 1.2) (layers "F.Cu" "F.Paste" "F.Mask"))
\t(pad "2" smd rect (at 1.1 0.8) (size 1.4 1.2) (layers "F.Cu" "F.Paste" "F.Mask"))
\t(pad "3" smd rect (at 1.1 -0.8) (size 1.4 1.2) (layers "F.Cu" "F.Paste" "F.Mask"))
\t(pad "4" smd rect (at -1.1 -0.8) (size 1.4 1.2) (layers "F.Cu" "F.Paste" "F.Mask"))
)
"""


def test_a_courtyard_that_misses_its_pads_is_grown_round_them(tmp_path):
    """The body-outline courtyard becomes one rectangle round the pads and
    the old courtyard, 0.25 mm out (KiCad's usual margin), on a 0.01 grid;
    nothing else in the footprint changes."""
    from kforge.gates.fp_klc import _pads_outside
    from kforge.lib.footprint import courtyard_text
    from kforge.model.footprint_lib import load_footprint

    out = courtyard_text(CRYSTAL)
    assert out is not None
    fp = tmp_path / "OSC-SMD_4P.kicad_mod"
    fp.write_text(out)
    loaded = load_footprint(fp)
    assert _pads_outside(loaded) == []
    assert loaded.courtyard_box == (-2.05, -1.65, 2.05, 1.65)
    assert out.count('"F.CrtYd"') == 1  # one rectangle replaces four lines
    assert '(layer "F.Fab")' in out and out.count("(pad ") == 4


def test_a_courtyard_that_covers_its_pads_is_left_alone():
    from kforge.lib.footprint import courtyard_text

    good = CRYSTAL.replace("1.6", "2.05").replace("1.25", "1.65")
    assert courtyard_text(good) is None


# EasyEDA's FH34SRJ-24S-0.5SH (LCSC C324726), courtyard and end pads as
# easyeda2kicad drew them: a notched outline whose edges at x = +/-6.75
# run through the middle of the 0.4 mm mounting tabs (pads 25, 26).
_FH34_OUTLINE = [
    ((-7.01, 0.76), (-6.76, 0.76)),
    ((-7, -1.34), (-7, 0.75)),
    ((-7, 0.75), (-7.01, 0.76)),
    ((-6.76, 0.76), (-6.76, 1.73)),
    ((-6.76, 1.73), (-6.74, 1.75)),
    ((-6.74, 1.75), (6.75, 1.75)),
    ((-6.7, -2.04), (-6.7, -1.34)),
    ((-6.7, -1.34), (-7, -1.34)),
    ((-6.68, -2.06), (-6.7, -2.04)),
    ((6.67, -2.06), (-6.68, -2.06)),
    ((6.69, -2.04), (6.67, -2.06)),
    ((6.69, -1.35), (6.69, -2.04)),
    ((6.75, 0.75), (7, 0.75)),
    ((6.75, 1.75), (6.75, 0.75)),
    ((7, -1.34), (7.01, -1.35)),
    ((7, 0.75), (7, -1.34)),
    ((7.01, -1.35), (6.69, -1.35)),
]
FH34 = (
    '(footprint "FFC-SMD_24P-P0.50_FH34SRJ-24S-0.5SH"\n'
    "\t(version 20241229)\n"
    '\t(layer "F.Cu")\n'
    + "".join(
        f"\t(fp_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) "
        '(stroke (width 0.05) (type solid)) (layer "F.CrtYd"))\n'
        for a, b in _FH34_OUTLINE
    )
    + '\t(pad "1" smd rect (at 5.75 -1.25) (size 0.3 0.8) (layers "F.Cu" "F.Mask" "F.Paste"))\n'
    '\t(pad "24" smd rect (at -5.75 -1.25) (size 0.3 0.8) (layers "F.Cu" "F.Mask" "F.Paste"))\n'
    '\t(pad "25" smd rect (at -6.75 1.25) (size 0.4 0.8) (layers "F.Cu" "F.Mask" "F.Paste"))\n'
    '\t(pad "26" smd rect (at 6.75 1.25) (size 0.4 0.8) (layers "F.Cu" "F.Mask" "F.Paste"))\n'
    ")\n"
)


def test_a_notched_courtyard_whose_edge_runs_through_pads_is_grown():
    """The pads are tested against the courtyard's outline, not its box: the
    FH34SRJ's tabs sit inside the outline's bounding box but half outside
    the outline, so the courtyard becomes a rectangle round both tabs plus
    0.25 mm."""
    from kforge.lib.footprint import courtyard_text
    from kforge.model.footprint_lib import _courtyard_box
    from kforge.sexpr import parse

    out = courtyard_text(FH34)
    assert out is not None
    assert _courtyard_box(parse(out)) == (-7.2, -2.06, 7.2, 1.9)
    assert out.count('"F.CrtYd"') == 1
    assert out.count("(pad ") == 4


def test_a_notched_courtyard_that_covers_its_pads_is_left_alone():
    from kforge.lib.footprint import courtyard_text

    inside = FH34.replace("(at -6.75 1.25)", "(at -6.5 1.25)")
    inside = inside.replace("(at 6.75 1.25)", "(at 6.5 1.25)")
    assert courtyard_text(inside) is None


def test_a_courtyard_whose_lines_do_not_close_falls_back_to_its_box():
    """Lines that form no closed outline have no inside to test, so the pads
    are tested against the courtyard's bounding box, as before."""
    from kforge.lib.footprint import courtyard_text

    a, b = _FH34_OUTLINE[5]
    gap = f"(fp_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) "
    opened = "".join(line for line in FH34.splitlines(True) if gap not in line)
    assert opened != FH34
    assert courtyard_text(opened) is None


def _fh34_with(lines, extra=""):
    """FH34 with its courtyard drawn from `lines`, and `extra` nodes added."""
    head, _, rest = FH34.partition("\t(fp_line")
    pads = rest[rest.index("\t(pad ") :]
    return (
        head
        + "".join(
            f"\t(fp_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) "
            '(stroke (width 0.05) (type solid)) (layer "F.CrtYd"))\n'
            for a, b in lines
        )
        + extra
        + pads
    )


def test_line_order_and_direction_do_not_matter():
    """The outline is chained from its ends, so shuffled and reversed lines
    give the same result as the drawing order."""
    from kforge.lib.footprint import courtyard_text

    shuffled = [(b, a) if i % 2 else (a, b) for i, (a, b) in enumerate(_FH34_OUTLINE)]
    shuffled = shuffled[7:] + shuffled[:7][::-1]
    assert courtyard_text(_fh34_with(shuffled)) == courtyard_text(FH34)


def test_ends_a_fraction_of_a_micron_apart_still_close_the_outline():
    """Ends are matched by distance, so two ends either side of a rounding
    boundary (0.0004 and 0.0006 mm apart from 0.0005) still meet."""
    from kforge.lib.footprint import courtyard_text

    nudged = list(_FH34_OUTLINE)
    (a, b) = nudged[5]
    nudged[5] = ((a[0], a[1] + 0.0006), b)
    nudged[4] = (nudged[4][0], (nudged[4][1][0], nudged[4][1][1] - 0.0004))
    assert courtyard_text(_fh34_with(nudged)) == courtyard_text(FH34)


def test_text_on_the_courtyard_layer_does_not_hide_the_outline():
    from kforge.lib.footprint import courtyard_text
    from kforge.model.footprint_lib import _courtyard_box
    from kforge.sexpr import parse

    text = (
        '\t(fp_text user "CY" (at 0 0) (layer "F.CrtYd") (effects (font (size 1 1))))\n'
    )
    out = courtyard_text(_fh34_with(_FH34_OUTLINE, text))
    assert out is not None
    assert _courtyard_box(parse(out)) == (-7.2, -2.06, 7.2, 1.9)


def test_a_notched_fp_poly_courtyard_is_tested_by_its_outline():
    from kforge.lib.footprint import courtyard_text

    pts = [(-7, -2.06), (7, -2.06), (7, 0.75), (6.75, 0.75), (6.75, 1.75),
           (-6.75, 1.75), (-6.75, 0.75), (-7, 0.75)]  # fmt: skip
    poly = (
        "\t(fp_poly (pts " + " ".join(f"(xy {x} {y})" for x, y in pts) + ") "
        '(stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd"))\n'
    )
    out = courtyard_text(_fh34_with([], poly))
    assert out is not None and out.count('"F.CrtYd"') == 1


@pytest.mark.kicad
def test_forge_lib_courtyard_fixes_a_library_and_kicad_reads_it(tmp_path, capsys):
    from kforge.cli import main

    lib = tmp_path / "parts.pretty"
    lib.mkdir()
    (lib / "OSC-SMD_4P.kicad_mod").write_text(CRYSTAL)
    good = CRYSTAL.replace("1.6", "2.05").replace("1.25", "1.65")
    (lib / "GOOD.kicad_mod").write_text(good.replace("OSC-SMD_4P", "GOOD"))
    assert main(["lib", "courtyard", "--lib", str(lib)]) == 0
    assert "1 of 2 footprint(s) changed" in capsys.readouterr().out
    assert (lib / "OSC-SMD_4P.kicad_mod").read_text().count('"F.CrtYd"') == 1
    assert (lib / "GOOD.kicad_mod").read_text() == good.replace("OSC-SMD_4P", "GOOD")


# --- KiCad 11's footprint file

KICAD11_CRYSTAL = (
    Path(__file__).parent / "fixtures" / "kicad11" / "OSC-SMD_4P.kicad_mod"
)


def test_a_kicad_11_footprint_file_is_read():
    """KiCad 11 saves a footprint inside (kicad_footprint_lib (version)
    (generator) (generator_version) (footprint ...)): CRYSTAL above after
    `kicad-cli fp upgrade` of 11.0.0-rc1. It was refused as "not a
    footprint file"."""
    from kforge.model.footprint_lib import load_footprint

    fp = load_footprint(KICAD11_CRYSTAL)
    assert fp.name == "OSC-SMD_4P" and not fp.legacy_format
    assert fp.has_courtyard and fp.courtyard_box == (-1.6, -1.25, 1.6, 1.25)
    assert len(fp.pad_boxes) == 4


def test_a_kicad_11_footprint_s_courtyard_is_grown_in_its_wrapper(tmp_path):
    from kforge.gates.fp_klc import _pads_outside
    from kforge.lib.footprint import courtyard_text
    from kforge.model.footprint_lib import load_footprint

    out = courtyard_text(KICAD11_CRYSTAL.read_text())
    assert out is not None and out.startswith("(kicad_footprint_lib")
    fp = tmp_path / "OSC-SMD_4P.kicad_mod"
    fp.write_text(out)
    loaded = load_footprint(fp)
    assert _pads_outside(loaded) == []
    assert loaded.courtyard_box == (-2.05, -1.65, 2.05, 1.65)


def test_a_file_of_several_footprints_is_refused(tmp_path):
    """A .kicad_mod is one footprint, named by the file. A container that
    holds two is a format kforge does not know, not one to guess at."""
    from kforge.model.footprint_lib import load_footprint

    text = KICAD11_CRYSTAL.read_text()
    inner = text[text.index("\t(footprint") : text.rstrip().rindex(")")]
    fp = tmp_path / "TWO.kicad_mod"
    fp.write_text(text.rstrip()[:-1] + inner + ")\n")
    with pytest.raises(ForgeError, match="2 footprints"):
        load_footprint(fp)


def test_a_kicad_11_wrapper_is_written_bare_with_its_version_and_generator():
    """KiCad 10 cannot load (kicad_footprint_lib ...); a bare (footprint ...)
    carrying the version opens in 10 and 11 both. The wrapper's version and
    generator move into the footprint, in the order KiCad 10 writes them."""
    from kforge.lib.footprint import bare_footprint_text
    from kforge.sexpr import parse

    out = bare_footprint_text(KICAD11_CRYSTAL.read_text())
    assert out.startswith('(footprint "OSC-SMD_4P"\n\t(version 20260206)\n')
    root = parse(out)
    heads = [n.head for n in root.items if not isinstance(n, str)]
    assert heads[:4] == ["version", "generator", "generator_version", "layer"]
    assert root.need("generator").atom() == "kicad_footprint_editor"
    assert out.count("(version") == 1 and "kicad_footprint_lib" not in out


def test_a_newer_version_is_lowered_and_an_older_one_kept():
    from kforge.lib.footprint import bare_footprint_text

    bare = '(footprint "A"\n\t(version %s)\n\t(layer "F.Cu")\n)\n'
    assert bare_footprint_text(bare % 20261031) == bare % 20260206
    assert bare_footprint_text(bare % 20240108) == bare % 20240108
    assert bare_footprint_text(bare % 20260206) == bare % 20260206


def test_a_bare_footprint_is_written_as_it_is():
    from kforge.lib.footprint import bare_footprint_text

    bare = bare_footprint_text(KICAD11_CRYSTAL.read_text())
    assert bare_footprint_text(bare) == bare
    assert bare_footprint_text(LEGACY) == LEGACY


def test_a_wrapper_of_several_footprints_is_not_written(tmp_path):
    from kforge.lib.footprint import bare_footprint_text

    text = KICAD11_CRYSTAL.read_text()
    inner = text[text.index("\t(footprint") : text.rstrip().rindex(")")]
    with pytest.raises(ForgeError, match="2 footprints"):
        bare_footprint_text(text.rstrip()[:-1] + inner + ")\n")


def test_a_footprint_that_keeps_its_own_version_is_not_given_the_wrappers():
    from kforge.lib.footprint import bare_footprint_text

    text = KICAD11_CRYSTAL.read_text().replace(
        '(footprint "OSC-SMD_4P"', '(footprint "OSC-SMD_4P"\n\t\t(version 20250101)'
    )
    out = bare_footprint_text(text)
    assert out.count("(version") == 1 and "(version 20250101)" in out


@pytest.mark.kicad
def test_fix_courtyard_writes_a_wrapped_file_bare(tmp_path):
    from kforge.lib.footprint import fix_courtyard

    fp = tmp_path / "OSC-SMD_4P.kicad_mod"
    fp.write_text(KICAD11_CRYSTAL.read_text())
    assert fix_courtyard(fp)
    assert fp.read_text().startswith("(footprint ")


@pytest.mark.kicad
def test_a_footprint_written_bare_loads_in_the_installed_kicad(tmp_path):
    """The point of writing bare: the installed KiCad, 10 or 11, loads it."""
    from kforge.kicad import _run
    from kforge.lib.footprint import bare_footprint_text

    lib = tmp_path / "x.pretty"
    lib.mkdir()
    (lib / "OSC-SMD_4P.kicad_mod").write_text(
        bare_footprint_text(KICAD11_CRYSTAL.read_text())
    )
    _run(
        [
            "fp",
            "export",
            "svg",
            "--footprint",
            "OSC-SMD_4P",
            "-o",
            str(tmp_path),
            str(lib),
        ]
    )
    assert list(tmp_path.glob("*.svg"))
