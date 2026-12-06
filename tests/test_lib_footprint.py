"""kforge lib footprint: the pass every easyeda2kicad footprint needed before
use - its 3D model found from any project, its file in KiCad's current
format, and its pads set to a measured land fact."""

from __future__ import annotations

from pathlib import Path

import pytest

from kforge import ForgeError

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
        p.atom(): (tuple(p.first("at").atoms()), tuple(p.first("size").atoms()))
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
    assert text.startswith("(footprint") and "${KIPRJMOD}/../lib/" in text
    assert load_footprint(Path(fp)).name == "WSON-6"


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
