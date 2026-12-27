"""kforge's JLCPCB fab package: BOM and CPL rules without KiCad, then one
real package plotted from the small fixture board."""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from typing import Any

import pytest

from kforge import ForgeError
from kforge.board.fab import bom_rows, cpl_rows
from kforge.model import Design, Land, Part
from tests.typing_helpers import must

FIX = Path(__file__).parent / "fixtures"
PAD = (Land("1", -0.5, 0, 0.5, 0.5, "rect"), Land("2", 0.5, 0, 0.5, 0.5, "rect"))


def _part(ref, **kw):
    base: dict[str, Any] = {"value": "X", "lcsc": "C900001", "footprint": "lib:SOT-23-6", "side": "F",
            "x_mm": 10.0, "y_mm": 20.0, "rotation_deg": 90.0, "lands": PAD}  # fmt: skip
    base.update(kw)
    return Part(ref=ref, **base)


def _design(*parts):
    return Design(
        source=Path("x.kicad_pcb"), kind="pcb", parts={p.ref: p for p in parts}
    )


def _facts(
    repo: Path, lcsc: str, rotation: int, origin=(0.0, 0.0), footprint="lib:SOT-23-6"
) -> Path:
    """A fact measured on the footprint _part() stands on, unless told."""
    d = repo / "kforge.facts" / "rotations"
    d.mkdir(parents=True, exist_ok=True)
    body = (
        f'lcsc = "{lcsc}"\nrotation = {rotation}\nmeasured_by = "test"\n'
        'residual_mm = 0.01\nverified_on = "2026-09-26"\n'
    )
    if footprint:
        body += f'footprint = "{footprint}"\n'
    if origin is not None:
        body += f"origin_dx_mm = {origin[0]}\norigin_dy_mm = {origin[1]}\n"
    (d / f"{lcsc}.toml").write_text(body)
    return repo


def test_cpl_adds_the_measured_correction_and_flips_y(tmp_path):
    """JLCPCB places its own footprint, so the CPL angle is KiCad's plus the
    measured correction; the gerbers' frame is Y up, KiCad's is Y down."""
    repo = _facts(tmp_path, "C900001", 270)
    (row,) = cpl_rows(_design(_part("U1")), repo)
    assert row == {"Designator": "U1", "Mid X": "10.0000", "Mid Y": "-20.0000",
                   "Layer": "Top", "Rotation": "0"}  # fmt: skip


def test_cpl_refuses_a_part_without_a_measured_rotation(tmp_path):
    with pytest.raises(ForgeError, match=r"no measured rotation for \['U1'\]"):
        cpl_rows(_design(_part("U1", lcsc="C900002")), tmp_path)


def test_cpl_writes_a_bottom_part_at_180_minus_kicad_s_angle_plus_the_correction(
    tmp_path,
):
    """JLCPCB reads a bottom part's angle mirrored about Y, as
    kicad-jlcpcb-tools writes it: 180 minus KiCad's, then the same EasyEDA
    correction as on top. Its position stays in the top view's frame."""
    repo = _facts(tmp_path, "C900001", 270)
    (row,) = cpl_rows(_design(_part("U1", side="B", rotation_deg=90.0)), repo)
    assert row == {"Designator": "U1", "Mid X": "10.0000", "Mid Y": "-20.0000",
                   "Layer": "Bottom", "Rotation": "0"}  # fmt: skip


def test_cpl_places_a_bottom_part_s_easyeda_origin_through_the_reflection(tmp_path):
    """A back-side footprint is the library's mirrored about its own Y axis,
    then turned: EasyEDA's origin 1 mm along x and 0.5 mm along y (library
    frame, Y up) lands at (x + dx cos t + dy sin t, -y + dx sin t - dy cos t).
    KiCad 10.0.3 puts every pad of four back-side parts (0, 90 and 180
    degrees) exactly there (ICARUS Rev A.2 display board, 2026-10-06)."""
    repo = _facts(tmp_path, "C900001", 0, origin=(1.0, 0.5))
    (turned,) = cpl_rows(_design(_part("U1", side="B", rotation_deg=90.0)), repo)
    assert (turned["Mid X"], turned["Mid Y"]) == ("10.5000", "-19.0000")
    (square,) = cpl_rows(_design(_part("U1", side="B", rotation_deg=0.0)), repo)
    assert (square["Mid X"], square["Mid Y"]) == ("11.0000", "-20.5000")


def test_a_bottom_part_needs_a_measured_rotation_like_a_top_one(tmp_path):
    with pytest.raises(ForgeError, match=r"no measured rotation for \['U1'\]"):
        cpl_rows(_design(_part("U1", side="B", lcsc="C900002")), tmp_path)


def test_bom_groups_by_part_and_leaves_out_dnp_and_unplaced():
    """A DNP part stays in KiCad's BOM, marked; JLCPCB would buy it, so the
    fab BOM drops it. Parts out of the BOM or with no pads are not bought."""
    design = _design(
        _part("R1", value="10k", lcsc="C25744", footprint="lib:R_0402"),
        _part("R2", value="10k", lcsc="C25744", footprint="lib:R_0402"),
        _part("R3", value="10k", lcsc="C25744", footprint="lib:R_0402", dnp=True),
        _part("TP1", in_bom=False),
        _part("H1", lands=()),
    )
    assert bom_rows(design) == [
        {"Comment": "10k", "Designator": "R1,R2", "Footprint": "R_0402",
         "JLCPCB Part #": "C25744"},
    ]  # fmt: skip


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_export_fab_plots_every_layer_and_writes_bom_and_cpl(tmp_path):
    import subprocess

    from kforge.board import kicad_python, sync
    from kforge.board.fab import export_fab

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (15.0, 25.0, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         placements=placements, copper_layers=4)  # fmt: skip
    # Give every part an LCSC number, and mark R3 DNP, as a netlist would.
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "for i, fp in enumerate(sorted(b.GetFootprints(), key=lambda f: f.GetReference())):\n"
        "    fp.SetField('LCSC', 'C9%05d' % i)\n"
        "    fp.GetField('LCSC').SetVisible(False)\n"
        "    if fp.GetReference() == 'R3':\n"
        "        fp.SetDNP(True)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    # The facts are the repo's own, in the repo the gate reads: the package
    # records them, as its CPL is made from them.
    repo = tmp_path
    from kforge.model.from_pcb import load_pcb

    for part in load_pcb(pcb).parts.values():
        _facts(repo, must(part.lcsc), 90, footprint=part.footprint)

    report = export_fab(pcb, tmp_path / "out", repo)

    names = zipfile.ZipFile(tmp_path / "out" / "gerbers.zip").namelist()
    for layer in ("F_Cu", "In1_Cu", "In2_Cu", "B_Cu", "F_Mask", "B_Silkscreen",
                  "F_Paste", "Edge_Cuts"):  # fmt: skip
        assert any(layer in n for n in names), (layer, names)
    assert any(n.endswith(".drl") for n in names)
    bom = list(csv.DictReader(io.StringIO((tmp_path / "out" / "bom.csv").read_text())))
    assert "R3" not in ",".join(r["Designator"] for r in bom)
    cpl = {r["Designator"]: r for r in csv.DictReader(
        io.StringIO((tmp_path / "out" / "cpl.csv").read_text()))}  # fmt: skip
    assert "R3" not in cpl and cpl["U1"]["Rotation"] == "90"
    assert report.placed == len(cpl)

    # The package records what it was written from, and FAB-PACKAGE reads
    # that back against the board as it is.
    import json

    from kforge.board.package import digest, packages
    from kforge.gates.base import Context
    from kforge.gates.fab_package import FabPackage

    out = tmp_path / "out"
    manifest = json.loads((out / "kforge.package.json").read_text())
    assert manifest["board_sha256"] == digest(pcb)
    assert set(manifest["files"]) == {
        "gerbers.zip",
        "bom.csv",
        "cpl.csv",
        "assembly.md",
    }
    assert "through-hole assembly:" in (out / "assembly.md").read_text()
    assert report.assembly is not None
    assert manifest["files"]["gerbers.zip"] == digest(out / "gerbers.zip")
    ctx = Context(repo=tmp_path, pcb=pcb)
    assert FabPackage().run(ctx).status == "pass"
    # The board is saved again with a part moved: the package is stale.
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "fp = b.FindFootprintByReference('R1')\n"
        "p = fp.GetPosition()\n"
        "fp.SetPosition(pcbnew.VECTOR2I(p.x + pcbnew.FromMM(1), p.y))\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    assert [p.state for p in packages(tmp_path, pcb)] == ["stale"]
    assert [f.key for f in FabPackage().run(ctx).findings] == ["stale:out"]
    # Written again, it is the board's once more.
    export_fab(pcb, out, repo)
    assert FabPackage().run(ctx).status == "pass"


def test_cpl_places_easyeda_s_origin_not_kicad_s(tmp_path):
    """The fact says EasyEDA's origin sits 1 mm along x from KiCad's, in the
    footprint's own frame. U1 is turned 90 degrees on the board, so the CPL
    position moves 1 mm along +y (Y-up) from KiCad's placement."""
    repo = _facts(tmp_path, "C900001", 0, origin=(1.0, 0.0))
    (row,) = cpl_rows(_design(_part("U1")), repo)
    assert (row["Mid X"], row["Mid Y"]) == ("10.0000", "-19.0000")


def test_cpl_refuses_a_fact_with_no_measured_origin(tmp_path):
    repo = _facts(tmp_path, "C900001", 0, origin=None)
    with pytest.raises(ForgeError, match=r"no measured origin for \['U1'\]"):
        cpl_rows(_design(_part("U1")), repo)


def test_cpl_refuses_an_origin_measured_on_another_footprint(tmp_path):
    repo = _facts(
        tmp_path, "C900001", 0, origin=(1.0, 0.0), footprint="lib:SOT-23-6_Other"
    )
    with pytest.raises(ForgeError, match="measured on lib:SOT-23-6_Other"):
        cpl_rows(_design(_part("U1")), repo)


def test_a_listed_chip_needs_no_measured_origin(tmp_path):
    """Chip resistors and capacitors are centred in KiCad and EasyEDA alike,
    so a fact from before origins were measured still places them."""
    repo = _facts(tmp_path, "C25744", 0, origin=None, footprint="")
    part = _part("R1", lcsc="C25744", footprint="Resistor_SMD:R_0402_1005Metric")
    (row,) = cpl_rows(_design(part), repo)
    assert (row["Mid X"], row["Mid Y"]) == ("10.0000", "-20.0000")


def test_a_chip_named_footprint_from_a_project_library_is_not_a_listed_chip(tmp_path):
    """Only KiCad's own chip footprints are known to be drawn the way
    EasyEDA draws them. The same name in a project library is measured like
    any other part, with a fact or without."""
    part = _part("R1", lcsc="C900002", footprint="mylib:R_0402_1005Metric")
    with pytest.raises(ForgeError, match=r"no measured rotation for \['R1'\]"):
        cpl_rows(_design(part), tmp_path)
    repo = _facts(tmp_path, "C900002", 0, origin=None, footprint="")
    with pytest.raises(ForgeError, match=r"no measured origin for \['R1'\]"):
        cpl_rows(_design(part), repo)


def test_cpl_refuses_a_rotation_measured_on_another_footprint(tmp_path):
    """The angle is a fact about a part on a land, as the origin is."""
    repo = _facts(tmp_path, "C900001", 90, origin=None, footprint="lib:Other")
    with pytest.raises(ForgeError, match="measured on lib:Other"):
        cpl_rows(_design(_part("U1")), repo)


def test_cpl_refuses_a_fact_measured_on_a_footprint_drawn_differently(tmp_path):
    """PAD is (-0.5, 0) and (0.5, 0). The fact's footprint, same name, had
    its pads top and bottom."""
    from kforge.facts import write_rotation_fact

    (tmp_path / "kforge.facts").mkdir()
    write_rotation_fact(
        "C900001", 0, "test", 0.01, "lib:SOT-23-6", origin=(0.0, 0.0),
        pads=(("1", 0.0, 0.5), ("2", 0.0, -0.5)), repo=tmp_path,
    )  # fmt: skip
    with pytest.raises(ForgeError, match="drawn differently"):
        cpl_rows(_design(_part("U1")), tmp_path)
    write_rotation_fact(
        "C900001", 0, "test", 0.01, "lib:SOT-23-6", origin=(0.0, 0.0),
        pads=(("1", -0.5, 0.0), ("2", 0.5, 0.0)), repo=tmp_path,
    )  # fmt: skip
    (row,) = cpl_rows(_design(_part("U1")), tmp_path)
    assert row["Designator"] == "U1"


def test_cpl_refuses_a_fact_that_does_not_say_which_footprint_it_measured(tmp_path):
    repo = _facts(tmp_path, "C900001", 90, footprint="")
    with pytest.raises(ForgeError, match="do not say which footprint"):
        cpl_rows(_design(_part("U1")), repo)


def _stack(*copper):
    from kforge.model import Stackup

    return Design(source=Path("x.kicad_pcb"), kind="pcb", stackup=Stackup(copper))


def test_plot_layers_are_every_copper_layer_and_the_rigid_set():
    from kforge.board.fab import NON_COPPER, plot_layers

    assert plot_layers(_stack("F.Cu", "B.Cu"), {}) == ["F.Cu", "B.Cu", *NON_COPPER]


def test_a_single_layer_board_plots_no_back_side():
    """KiCad keeps B.Cu on every board; a board declared single-layer plots
    F.Cu and the front's mask and silk, so the order is one layer."""
    from kforge.board.fab import plot_layers

    got = plot_layers(_stack("F.Cu", "B.Cu"), {"layers": 1})
    assert got == ["F.Cu", "F.Paste", "F.Silkscreen", "F.Mask", "Edge.Cuts"]


def test_the_stiffener_layer_is_plotted():
    from kforge.board.fab import plot_layers

    got = plot_layers(
        _stack("F.Cu", "B.Cu"), {"layers": 1, "stiffener_layer": "User.3"}
    )
    assert got[-1] == "User.3"


def test_silkscreen_is_plotted_only_on_the_sides_declared():
    """A watch face is the board's front: white ink there shows under the
    crystal. silkscreen = ["B"] plots the back's silk only, so the order
    carries no top silkscreen at all, whatever labels reached F.Silkscreen."""
    from kforge.board.fab import plot_layers

    got = plot_layers(_stack("F.Cu", "B.Cu"), {"silkscreen": ["B"]})
    assert "F.Silkscreen" not in got and "B.Silkscreen" in got
    assert plot_layers(_stack("F.Cu", "B.Cu"), {"silkscreen": []})[2:] == [
        "F.Paste",
        "B.Paste",
        "F.Mask",
        "B.Mask",
        "Edge.Cuts",
    ]


def test_a_silkscreen_side_that_is_not_f_or_b_is_refused():
    from kforge.board.fab import plot_layers

    with pytest.raises(ForgeError, match="silkscreen"):
        plot_layers(_stack("F.Cu", "B.Cu"), {"silkscreen": ["top"]})


def test_a_declared_layer_count_the_board_cannot_have_is_refused():
    from kforge.board.fab import plot_layers

    with pytest.raises(ForgeError, match="declares 2 copper layers; the board has 4"):
        plot_layers(_stack("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), {"layers": 2})


def test_the_job_file_matches_what_was_plotted():
    """kicad-cli's job file says 2 layers on a board KiCad keeps at 2, and
    names the stiffener's plot by its user layer. Left alone, a fab reading
    the job file would see a two-layer board and a file that is not there."""
    from kforge.board.fab import job_as_plotted

    job = {
        "GeneralSpecs": {"LayerNumber": 2, "BoardThickness": 0.11},
        "FilesAttributes": [
            {"Path": "b-F_Cu.gtl", "FileFunction": "Copper,L1,Top"},
            {"Path": "b-User_3.gbr", "FileFunction": "Other,User"},
        ],
    }
    got = job_as_plotted(job, {"b-User_3.gbr": "b-Stiffener.gbr"}, layers=1)
    assert got["GeneralSpecs"]["LayerNumber"] == 1
    assert [f["Path"] for f in got["FilesAttributes"]] == [
        "b-F_Cu.gtl",
        "b-Stiffener.gbr",
    ]


def test_the_job_file_says_what_the_stiffener_is():
    """The drawing says where a flex board's stiffener goes, not its side,
    material or thickness, and the order needs all three."""
    from kforge.board.fab import job_as_plotted, stiffener_spec

    job = {
        "GeneralSpecs": {"LayerNumber": 2},
        "FilesAttributes": [
            {"Path": "b-F_Cu.gtl", "FileFunction": "Copper,L1,Top"},
            {"Path": "b-User_3.gbr", "FileFunction": "Other,User"},
        ],
    }
    cfg = {"stiffener_side": "B", "stiffener_material": "PI",
           "stiffener_thickness_mm": 0.2}  # fmt: skip
    got = job_as_plotted(
        job, {"b-User_3.gbr": "b-Stiffener.gbr"}, 1, True, stiffener_spec(cfg)
    )
    copper, stiffener = got["FilesAttributes"]
    assert stiffener["FileFunction"] == "Other,Stiffener"
    assert stiffener["Stiffener"] == {"Side": "Bot", "Material": "PI", "Thickness": 0.2}
    assert "Stiffener" not in copper
    assert stiffener_spec({**cfg, "stiffener_side": "bottom"}) is None
    assert stiffener_spec({"stiffener_side": "F"}) is None


def _rigid_stack(*copper):
    """MaterialStackup as kicad-cli writes it: copper with FR4 between."""
    stack = [{"Type": "SolderMask", "Thickness": 0.01, "Name": "Top Solder Mask"}]
    for i, name in enumerate(copper):
        if i:
            stack.append({"Type": "Dielectric", "Material": "FR4", "Thickness": 0.01})
        stack.append({"Type": "Copper", "Thickness": 0.035, "Name": name})
    return stack


def test_a_flex_job_file_carries_no_rigid_stackup():
    """The hinge flex's job file said LayerNumber 1 over KiCad's default
    two-copper FR4 stack. kforge holds no polyimide or
    coverlay figures to describe a flex build with, and a fab reading FR4
    in a flex order is worse off than one reading nothing."""
    from kforge.board.fab import job_as_plotted

    job = {
        "GeneralSpecs": {"LayerNumber": 2},
        "FilesAttributes": [],
        "MaterialStackup": _rigid_stack("F.Cu"),
    }
    got = job_as_plotted(job, {}, layers=1, flex=True)
    assert "MaterialStackup" not in got


def test_a_stackup_with_more_copper_than_was_plotted_is_dropped():
    # A rigid board declared single-layer: KiCad still stacks F.Cu and B.Cu.
    from kforge.board.fab import job_as_plotted

    job = {
        "GeneralSpecs": {"LayerNumber": 2},
        "FilesAttributes": [],
        "MaterialStackup": _rigid_stack("F.Cu", "B.Cu"),
    }
    assert "MaterialStackup" not in job_as_plotted(job, {}, layers=1)


def test_a_rigid_stackup_that_matches_the_plot_is_kept():
    from kforge.board.fab import job_as_plotted

    stack = _rigid_stack("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    job = {"GeneralSpecs": {}, "FilesAttributes": [], "MaterialStackup": stack}
    assert job_as_plotted(job, {}, layers=4)["MaterialStackup"] == stack


def test_the_stiffener_file_says_it_is_the_stiffener():
    # "Other,User" tells a fab's CAM nothing; X2 lets Other carry a name.
    from kforge.board.fab import job_as_plotted

    job = {
        "GeneralSpecs": {},
        "FilesAttributes": [{"Path": "b-User_3.gbr", "FileFunction": "Other,User"}],
    }
    got = job_as_plotted(job, {"b-User_3.gbr": "b-Stiffener.gbr"}, layers=1)
    assert got["FilesAttributes"][0]["FileFunction"] == "Other,Stiffener"


# PCBWay ------------------------------------------------------------------


def test_pcbway_bom_is_one_line_per_mpn_with_supplier_codes():
    from kforge.board.fab import pcbway_bom_rows

    tht = (Land("1", 0, 0, 1, 1, "circle", pad_type="thru_hole", drill_mm=0.6),)
    design = _design(
        _part("R2", value="10k", mpn="0402WGF1002TCE", lcsc="C25744",
              footprint="lib:R_0402", manufacturer="UNI-ROYAL"),
        _part("R1", value="10k", mpn="0402WGF1002TCE", lcsc="C25744",
              footprint="lib:R_0402", manufacturer="UNI-ROYAL"),
        _part("R3", value="10k", mpn="0402WGF1002TCE", dnp=True),
        _part("J1", value="HDR", mpn="PH-2A", lcsc=None, footprint="lib:PH",
              lands=tht, side="B"),
        _part("TP1", in_bom=False, mpn=None),
    )  # fmt: skip
    assert pcbway_bom_rows(design) == [
        {"Item": "1", "Designator": "J1", "Qty": "1", "Manufacturer": "",
         "Manufacturer Part Number": "PH-2A", "Description/Value": "HDR",
         "Package": "PH", "Type": "THT", "Supplier": "",
         "Supplier Part Number": ""},
        {"Item": "2", "Designator": "R1,R2", "Qty": "2",
         "Manufacturer": "UNI-ROYAL",
         "Manufacturer Part Number": "0402WGF1002TCE",
         "Description/Value": "10k", "Package": "R_0402", "Type": "SMD",
         "Supplier": "LCSC", "Supplier Part Number": "C25744"},
    ]  # fmt: skip


def test_pcbway_bom_refuses_a_part_with_no_mpn():
    """PCBWay buys by manufacturer part number; a line without one is a
    question their engineers send back, or a guess they make for you."""
    from kforge.board.fab import pcbway_bom_rows

    with pytest.raises(ForgeError, match=r"no MPN for \['U1'\]"):
        pcbway_bom_rows(_design(_part("U1", mpn=None)))


def test_pcbway_bom_refuses_one_mpn_with_two_values():
    """Value and part number drifting apart is how a board shipped 4.22R
    resistors described as 60 mA parts; one MPN line cannot carry both."""
    from kforge.board.fab import pcbway_bom_rows

    design = _design(
        _part("R1", value="10k", mpn="X1"), _part("R2", value="4.7k", mpn="X1")
    )
    with pytest.raises(ForgeError, match="X1"):
        pcbway_bom_rows(design)


def test_pcbway_cpl_covers_both_sides_in_kicad_s_own_angle(tmp_path):
    """No EasyEDA correction: PCBWay places against KiCad's footprint, so
    the angle is the board file's, front or back, as kicad-cli writes it.
    A fact that would turn U1 for JLCPCB must not touch it here."""
    from kforge.board.fab import pcbway_cpl_rows

    _facts(tmp_path, "C900001", 270)
    design = _design(
        _part("U1", mpn="M1"),
        _part("U2", mpn="M1", side="B", rotation_deg=-90.0, x_mm=1.5, y_mm=2.25),
        _part("U3", mpn="M1", exclude_from_pos=True),
        _part("U4", mpn="M1", dnp=True),
    )
    assert pcbway_cpl_rows(design) == [
        {"Designator": "U1", "Mid X": "10.0000", "Mid Y": "-20.0000",
         "Layer": "Top", "Rotation": "90"},
        {"Designator": "U2", "Mid X": "1.5000", "Mid Y": "-2.2500",
         "Layer": "Bottom", "Rotation": "270"},
    ]  # fmt: skip


def test_the_fab_house_picks_the_package(tmp_path):
    from kforge.board.fab import package_vendor

    assert package_vendor(None) == "JLCPCB"
    assert package_vendor("jlcpcb") == "JLCPCB"
    assert package_vendor("jlcpcb-flex") == "JLCPCB"
    assert package_vendor("pcbway") == "PCBWay"
    assert package_vendor("nextpcb-flex") == "NextPCB"


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_pcbway_package_drills_laser_vias_and_matches_kicad_s_own_pos(tmp_path):
    """A 1+2+1 board, parts on both sides, sent to PCBWay. The F.Cu-In1.Cu
    laser vias get a drill file of their own in the zip, and the CPL is what
    `kicad-cli pcb export pos --side both` says - position and angle, back
    side included - for every part kforge places."""
    import subprocess

    from kforge.board import kicad_python, sync
    from kforge.board.fab import export_fab
    from kforge.kicad import _run

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 90.0, "B"), "R2": (15.0, 25.0, -90.0, "B"),
        "R3": (30.0, 25.0, 180.0, "B"), "C1": (10.0, 5.0, 30.0, "B"),
        "C2": (15.0, 5.0, 270.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "hdi" / "hdi.kicad_pcb"
    pcb.parent.mkdir()
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         placements=placements, copper_layers=4)  # fmt: skip
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "for fp in b.GetFootprints():\n"
        "    fp.SetField('MPN', 'MPN-' + fp.GetValue())\n"
        "    fp.GetField('MPN').SetVisible(False)\n"
        "for x in (12.0, 14.0):\n"
        "    v = pcbnew.PCB_VIA(b)\n"
        "    v.SetViaType(pcbnew.VIATYPE_MICROVIA)\n"
        "    v.SetLayerPair(pcbnew.F_Cu, pcbnew.In1_Cu)\n"
        "    v.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(10)))\n"
        "    v.SetDrill(pcbnew.FromMM(0.1))\n"
        "    v.SetWidth(pcbnew.FromMM(0.3))\n"
        "    b.Add(v)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "pcbway"\n')

    report = export_fab(pcb, tmp_path / "out", tmp_path)

    assert report.vendor == "PCBWay"
    z = zipfile.ZipFile(tmp_path / "out" / "gerbers.zip")
    (laser,) = [n for n in z.namelist() if n.endswith("-front-in1.drl")]
    assert "TF.FileFunction,Plated,1,2,Blind" in z.read(laser).decode()
    assert laser in report.drills

    cpl = list(csv.DictReader(io.StringIO((tmp_path / "out" / "cpl.csv").read_text())))
    pos = tmp_path / "pos.csv"
    _run(["pcb", "export", "pos", "--side", "both", "--format", "csv",
          "--units", "mm", "-o", str(pos), str(pcb)])  # fmt: skip
    kicad = {r["Ref"]: r for r in csv.DictReader(io.StringIO(pos.read_text()))}
    assert {r["Designator"] for r in cpl} == set(kicad)
    for r in cpl:
        k = kicad[r["Designator"]]
        assert r["Layer"] == {"top": "Top", "bottom": "Bottom"}[k["Side"]]
        assert float(r["Mid X"]) == pytest.approx(float(k["PosX"]), abs=1e-4)
        assert float(r["Mid Y"]) == pytest.approx(float(k["PosY"]), abs=1e-4)
        assert (float(r["Rotation"]) - float(k["Rot"])) % 360 == pytest.approx(0)
    assert {r["Layer"] for r in cpl} == {"Top", "Bottom"}
    bom = list(csv.DictReader(io.StringIO((tmp_path / "out" / "bom.csv").read_text())))
    assert sum(int(r["Qty"]) for r in bom) == len(cpl)


# NextPCB -----------------------------------------------------------------


def test_nextpcb_bom_uses_the_columns_nextpcb_requires():
    """NextPCB's help centre: the BOM 'must include the Manufacturer Part
    Number, Designator and Quantity'. DNP parts are left out, as it asks."""
    from kforge.board.fab import nextpcb_bom_rows

    design = _design(
        _part("R2", value="10k", mpn="0402WGF1002TCE", footprint="lib:R_0402",
              manufacturer="UNI-ROYAL"),
        _part("R1", value="10k", mpn="0402WGF1002TCE", footprint="lib:R_0402",
              manufacturer="UNI-ROYAL"),
        _part("R3", value="10k", mpn="0402WGF1002TCE", dnp=True),
        _part("TP1", in_bom=False, mpn=None),
    )  # fmt: skip
    assert nextpcb_bom_rows(design) == [
        {"Designator": "R1,R2", "Quantity": "2",
         "Manufacturer Part Number": "0402WGF1002TCE",
         "Manufacturer": "UNI-ROYAL", "Package/Footprint": "R_0402",
         "Description": "10k"},
    ]  # fmt: skip


def test_nextpcb_bom_refuses_a_part_with_no_mpn():
    from kforge.board.fab import nextpcb_bom_rows

    with pytest.raises(ForgeError, match=r"no MPN for \['U1'\]: NextPCB"):
        nextpcb_bom_rows(_design(_part("U1", mpn=None)))


def test_nextpcb_cpl_mirrors_bottom_angles_as_nextpcb_s_plugin_does(tmp_path):
    """NextPCB publishes no rotation convention ('reference only'). Its own
    KiCad plugin writes KiCad's angle on top and 180 minus it on the bottom,
    with no EasyEDA correction, so kforge writes what that plugin uploads."""
    from kforge.board.fab import nextpcb_cpl_rows

    _facts(tmp_path, "C900001", 270)
    design = _design(
        _part("U1", mpn="M1", value="TPS"),
        _part("U2", mpn="M1", value="TPS", side="B", rotation_deg=-90.0,
              x_mm=1.5, y_mm=2.25),
        _part("U3", mpn="M1", exclude_from_pos=True),
    )  # fmt: skip
    assert nextpcb_cpl_rows(design) == [
        {"Designator": "U1", "Val": "TPS", "Package": "SOT-23-6",
         "Mid X": "10.0000", "Mid Y": "-20.0000", "Rotation": "90",
         "Layer": "top"},
        {"Designator": "U2", "Val": "TPS", "Package": "SOT-23-6",
         "Mid X": "1.5000", "Mid Y": "-2.2500", "Rotation": "270",
         "Layer": "bottom"},
    ]  # fmt: skip


def test_nextpcb_bottom_angle_is_180_minus_kicad_s():
    from kforge.board.fab import nextpcb_cpl_rows

    design = _design(_part("U1", mpn="M1", side="B", rotation_deg=30.0))
    assert nextpcb_cpl_rows(design)[0]["Rotation"] == "150"


def test_a_nextpcb_board_gets_a_nextpcb_package():
    from kforge.board.fab import package_vendor

    assert package_vendor("nextpcb") == "NextPCB"


def _catalogue(parts: dict[str, tuple[str, str]]):
    """A fake JLCPCB catalogue: LCSC code -> (maker, maker's part number)."""
    import json

    def fetch(url, body):
        code = json.loads(body)["keyword"]
        hits = []
        if code in parts:
            brand, model = parts[code]
            hits.append({"componentCode": code, "componentBrandEn": brand,
                         "componentModelEn": model, "stockCount": 10})  # fmt: skip
        return json.dumps({"code": 200, "data": {"componentPageInfo": {"list": hits}}})

    return fetch


def test_nextpcb_bom_takes_a_missing_maker_from_lcsc():
    """A part whose schematic names no maker gets LCSC's, when LCSC's part
    number for its code is its MPN, dashes aside (Molex 104031-0811 is
    1040310811 at LCSC). A Manufacturer field always wins."""
    from kforge.board.fab import lcsc_makers, nextpcb_bom_rows

    design = _design(
        _part("J1", mpn="104031-0811", lcsc="C585350"),
        _part("R1", mpn="0402WGF1002TCE", lcsc="C25744", manufacturer="UNI-ROYAL"),
    )
    fetch = _catalogue({"C585350": ("MOLEX", "1040310811")})
    makers, unknown = lcsc_makers(design, "NextPCB", fetch)
    assert (makers, unknown) == ({"104031-0811": "MOLEX"}, [])
    rows = {
        r["Designator"]: r["Manufacturer"] for r in nextpcb_bom_rows(design, makers)
    }
    assert rows == {"J1": "MOLEX", "R1": "UNI-ROYAL"}


def test_a_maker_is_never_guessed():
    """An LCSC code naming a different part, a code LCSC does not carry, and
    a part with no code at all leave the maker empty, each with a reason."""
    from kforge.board.fab import lcsc_makers

    design = _design(
        _part("U1", mpn="TPS63802DLAR", lcsc="C111"),
        _part("U2", mpn="BQ25180YBGR", lcsc="C222"),
        _part("U3", mpn="RV-3032-C7", lcsc=None),
    )
    fetch = _catalogue({"C111": ("TI", "TPS63805DLAR")})
    makers, unknown = lcsc_makers(design, "NextPCB", fetch)
    assert makers == {}
    assert sorted(unknown) == [
        "BQ25180YBGR: LCSC C222 is not in JLCPCB's catalogue",
        "RV-3032-C7 (U3): no Manufacturer field and no LCSC number to look one up by",
        "TPS63802DLAR: LCSC C111 is 'TPS63805DLAR', not this part",
    ]


def test_a_spreadsheet_cell_from_the_schematic_is_never_a_formula(tmp_path):
    from openpyxl import load_workbook

    from kforge.board.fab import _write_xlsx

    rows = [{"Designator": "R1", "Quantity": "2", "Description": "=HYPERLINK(1)",
             "Mid X": "1.5000"}]  # fmt: skip
    _write_xlsx(tmp_path / "bom.xlsx", rows, "BOM")
    ws = load_workbook(tmp_path / "bom.xlsx").active
    assert ws.title == "BOM"
    assert [c.value for c in ws[1]] == [
        "Designator",
        "Quantity",
        "Description",
        "Mid X",
    ]
    assert [c.value for c in ws[2]] == ["R1", 2, "=HYPERLINK(1)", 1.5]
    assert ws["C2"].data_type == "s"


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_nextpcb_package_carries_the_bom_and_cpl_as_spreadsheets(tmp_path):
    """bom.xlsx and cpl.xlsx hold what the CSVs do, makers filled from LCSC,
    and a later JLCPCB package in the same folder leaves no spreadsheet."""
    import subprocess

    from openpyxl import load_workbook

    from kforge.board import kicad_python, sync
    from kforge.board.fab import export_fab

    pcb = tmp_path / "b" / "b.kicad_pcb"
    pcb.parent.mkdir()
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         placements={
             "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
             "R1": (10.0, 25.0, 90.0, "B"), "R2": (15.0, 25.0, -90.0, "B"),
             "R3": (30.0, 25.0, 180.0, "B"), "C1": (10.0, 5.0, 30.0, "B"),
             "C2": (15.0, 5.0, 270.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
         })  # fmt: skip
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "for fp in b.GetFootprints():\n"
        "    fp.SetField('MPN', 'MPN-' + fp.GetReference())\n"
        "    fp.SetField('LCSC', 'C' + str(ord(fp.GetReference()[0])))\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    fetch = _catalogue({f"C{ord(r[0])}": ("ACME", f"MPN{r}") for r in ("C1", "R1")})

    out = tmp_path / "out"
    report = export_fab(pcb, out, house="nextpcb", fetch=fetch)

    bom = list(csv.DictReader(io.StringIO((out / "bom.csv").read_text())))
    sheet = list(load_workbook(out / "bom.xlsx").active.iter_rows(values_only=True))
    assert list(sheet[0]) == list(bom[0])
    as_text = [["" if v is None else str(v) for v in r] for r in sheet[1:]]
    assert as_text == [list(r.values()) for r in bom]  # an empty cell reads as None
    assert {r["Manufacturer"] for r in bom if r["Designator"] in ("C1", "R1")} == {
        "ACME"
    }
    cpl = list(load_workbook(out / "cpl.xlsx").active.iter_rows(values_only=True))
    assert len(cpl) - 1 == report.placed

    import json

    record = json.loads((out / "kforge.package.json").read_text())
    assert {"bom.xlsx", "cpl.xlsx"} <= set(record["files"])

    export_fab(pcb, out, house="pcbway")
    assert not (out / "bom.xlsx").exists() and not (out / "cpl.xlsx").exists()
    # The record lists what this run wrote, not what the last one left.
    record = json.loads((out / "kforge.package.json").read_text())
    assert not {"bom.xlsx", "cpl.xlsx"} & set(record["files"])


def test_fab_refuses_a_board_with_two_parts_on_one_reference(tmp_path):
    """The package used to come out one part short, with
    no word of it, whenever the gates had not been run first."""
    from kforge import ForgeError
    from kforge.board.fab import export_fab

    pcb = tmp_path / "b.kicad_pcb"
    fp = (
        '(footprint "R_0603" (layer "F.Cu") (at {x} 0) (property "Reference" "R1")'
        ' (property "LCSC" "C21190") (pad "1" smd rect (at 0 0) (size 1 1)))'
    )
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)) '
        + fp.format(x=10)
        + fp.format(x=20)
        + ")"
    )
    out = tmp_path / "fab"
    with pytest.raises(ForgeError, match="2 footprints are both R1"):
        export_fab(pcb, out, house="jlcpcb")
    assert not out.exists()


def test_fab_says_which_fitted_parts_its_placement_file_leaves_out(tmp_path):
    """Board fab runs without the gates, so it says so
    itself when the BOM orders a part the placement file does not place."""
    from kforge.board import fab

    pcb = tmp_path / "b.kicad_pcb"
    part = (
        '(footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu") (at {x} 0) {attr}'
        ' (property "Reference" "{ref}") (property "Value" "1k")'
        ' (property "LCSC" "C21190") (pad "1" smd rect (at 0 0) (size 1 1)))'
    )
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)) '
        + part.format(x=10, ref="R1", attr="(attr smd)")
        + part.format(x=20, ref="R3", attr="(attr smd exclude_from_pos_files)")
        + ")"
    )
    notes = fab.unplaced_notes(fab.load_pcb(pcb))
    assert len(notes) == 1
    assert notes[0] == (
        "R3 is in the BOM but excluded from the placement file: it will be "
        "bought and not placed"
    )


def test_cpl_takes_an_origin_measured_on_the_same_land_in_another_library(tmp_path):
    """The footprint's own name is the land; the library
    it is filed under is the repo's business."""
    part = _part("U1")
    bare = part.footprint.split(":")[-1]
    for named in (bare, f"another_lib:{bare}"):
        repo = _facts(tmp_path, "C900001", 0, origin=(1.0, 0.0), footprint=named)
        (row,) = cpl_rows(_design(part), repo)
        assert (row["Mid X"], row["Mid Y"]) == ("10.0000", "-19.0000")


# --- a cell a spreadsheet would run as a formula


@pytest.mark.parametrize("value", ["=1+1", "+cmd|' /C calc'!A0", "-2+3", "@SUM(A1)"])
def test_a_cell_that_would_run_as_a_formula_is_refused(tmp_path, value):
    """A Value starting with = + - or @ runs when the BOM is opened in a
    spreadsheet. The cell is not altered, since a fab house reads the file
    too: the part is named and the package is not written."""
    from kforge.board.fab import checked_rows

    rows = [
        {"Comment": "10k", "Designator": "R1", "Footprint": "R_0603"},
        {"Comment": value, "Designator": "U7", "Footprint": "SOT-23"},
    ]
    with pytest.raises(ForgeError, match="U7") as e:
        checked_rows("bom.csv", rows)
    assert "Comment" in str(e.value) and "spreadsheet" in str(e.value)


def test_numbers_and_ordinary_text_are_not_formulas(tmp_path):
    from kforge.board.fab import checked_rows

    rows = [
        {"Designator": "U1", "Mid X": "-30.0000", "Mid Y": "+12.5", "Rotation": "-90"},
        {"Designator": "C1, C2", "Mid X": "1.0", "Mid Y": "2.0", "Rotation": "0"},
    ]
    assert checked_rows("cpl.csv", rows) is rows


def test_a_stiffener_layer_that_did_not_plot_is_named(tmp_path):
    """It ended in "not enough values to unpack": kforge.toml named a layer
    the board has nothing on, and the export said nothing a person could
    act on."""
    from kforge.board.fab import stiffener_plot

    with pytest.raises(ForgeError, match=r"User\.3.*kforge\.toml"):
        stiffener_plot(tmp_path, "User.3")
    (tmp_path / "b-User_3.gbr").write_text("")
    assert stiffener_plot(tmp_path, "User.3") == tmp_path / "b-User_3.gbr"


# Every file of a package comes from one state of the board, and a run that
# does not finish leaves the last package as it was.

_BARE = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal) (2 "B.Cu" signal)))'


def _fake_kicad_cli(monkeypatch, during=None):
    """kicad-cli as board fab calls it, plotting one file per call; `during`
    runs in the middle, as an editor saving the board would."""
    from kforge.board import fab

    def run(args):
        out = Path(args[args.index("-o") + 1])
        kind = args[2]
        (out / f"b-{kind}.{'drl' if kind == 'drill' else 'gbr'}").write_text(kind)
        if during is not None and kind == "drill":
            during()

    monkeypatch.setattr(fab, "_run", run)


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_a_board_saved_while_its_package_is_written_is_refused(tmp_path, monkeypatch):
    """The BOM and CPL were read from the board before kicad-cli plotted
    it, and the record digested it after: a save in between gave a BOM of
    one state beside gerbers and a record of another, and FAB-PACKAGE
    passed it. The run is refused and the last package is kept."""
    from kforge.board.fab import export_fab
    from kforge.board.package import packages

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_BARE)
    out = tmp_path / "fab"
    _fake_kicad_cli(monkeypatch)
    export_fab(pcb, out, tmp_path)
    before = _snapshot(out)

    _fake_kicad_cli(monkeypatch, during=lambda: pcb.write_text(_BARE + " "))
    with pytest.raises(ForgeError, match="changed while"):
        export_fab(pcb, out, tmp_path)
    assert _snapshot(out) == before
    # The board did change, so the kept package is now stale, and says so.
    assert [p.state for p in packages(tmp_path, pcb)] == ["stale"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["b.kicad_pcb", "fab"]


def test_a_project_saved_while_its_package_is_written_is_refused(tmp_path, monkeypatch):
    from kforge.board.fab import export_fab

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_BARE)
    pro = tmp_path / "b.kicad_pro"
    pro.write_text("{}")
    _fake_kicad_cli(monkeypatch, during=lambda: pro.write_text('{"x": 1}'))
    with pytest.raises(ForgeError, match="b.kicad_pro changed while"):
        export_fab(pcb, tmp_path / "fab", tmp_path)
    assert not (tmp_path / "fab").exists()


def test_a_run_that_fails_part_way_leaves_the_last_package_whole(tmp_path, monkeypatch):
    """gerbers.zip was written into the package before the BOM: a failure
    in between left new gerbers beside the old BOM and the old record."""
    from kforge.board import fab

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        _BARE[:-1] + ' (footprint "R_0603" (layer "F.Cu") (at 1 1)'
        ' (property "Reference" "R1") (property "MPN" "RC0603")'
        ' (pad "1" smd rect (at 0 0) (size 1 1))))'
    )
    out = tmp_path / "fab"
    _fake_kicad_cli(monkeypatch)
    fab.export_fab(pcb, out, tmp_path, house="pcbway")
    before = _snapshot(out)
    assert {"gerbers.zip", "bom.csv", "cpl.csv"} <= set(before)

    # The same board, plotted differently this time, then the disk fills.
    def run(args):
        o = Path(args[args.index("-o") + 1])
        (o / f"b-{args[2]}.gbr").write_text("a different plot")

    def full(path, rows):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(fab, "_run", run)
    monkeypatch.setattr(fab, "_write_csv", full)
    with pytest.raises(OSError):
        fab.export_fab(pcb, out, tmp_path, house="pcbway")
    assert _snapshot(out) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["b.kicad_pcb", "fab"]


def test_a_package_written_again_keeps_files_that_are_not_its_own(
    tmp_path, monkeypatch
):
    """The package folder is replaced file by file, never wholesale: a note
    kept beside the package survives, and the record lists only what was
    written."""
    import json

    from kforge.board.fab import export_fab

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_BARE)
    out = tmp_path / "fab"
    out.mkdir()
    (out / "order.txt").write_text("order 1234")
    _fake_kicad_cli(monkeypatch)
    export_fab(pcb, out, tmp_path)
    assert (out / "order.txt").read_text() == "order 1234"
    record = json.loads((out / "kforge.package.json").read_text())
    assert set(record["files"]) == {"gerbers.zip", "assembly.md"}
    assert record["fab"]["vendor"] == "JLCPCB"


def _thru(n):
    return tuple(
        Land(str(i + 1), i * 2.54, 0, 1.7, 1.7, "circle", "thru_hole", 1.0)
        for i in range(n)
    )


def test_wire_groups_outside_the_bom_are_not_through_hole_assembly():
    from kforge.board.fab import assembly_summary

    wires = [
        _part(f"W{i}", in_bom=False, exclude_from_pos=True, lands=_thru(n))
        for i, n in enumerate((3, 2, 2, 2), start=1)
    ]
    summary = assembly_summary(_design(_part("R1"), _part("R2"), *wires))
    assert summary.tht_parts == ()
    assert summary.hand_wired == (("W1", 3), ("W2", 2), ("W3", 2), ("W4", 2))
    lines = summary.lines()
    assert "through-hole assembly: none to order" in lines
    assert any("9 in W1 (3), W2 (2)" in line and "hand-wired" in line for line in lines)


def test_a_fitted_connector_counts_its_plated_pads_as_joints():
    from kforge.board.fab import assembly_summary

    summary = assembly_summary(
        _design(_part("R1"), _part("J1", lands=_thru(4)), _part("J2", lands=_thru(2)))
    )
    assert summary.tht_parts == ("J1", "J2")
    assert summary.tht_joints == 6
    assert summary.hand_wired == ()
    assert "through-hole assembly: 2 parts, 6 joints (J1, J2)" in summary.lines()


def test_a_dnp_or_unplaced_through_hole_part_is_not_assembled():
    from kforge.board.fab import assembly_summary

    summary = assembly_summary(
        _design(
            _part("J1", dnp=True, lands=_thru(3)),
            _part("J2", exclude_from_pos=True, lands=_thru(2)),
        )
    )
    assert summary.tht_parts == ()
    assert summary.tht_joints == 0
    assert summary.hand_wired == (("J1", 3), ("J2", 2))


def test_smt_parts_are_counted_per_side_and_unplated_holes_are_ignored():
    from kforge.board.fab import assembly_summary

    npth = (Land("1", 0, 0, 2, 2, "circle", "np_thru_hole", 2.0),)
    summary = assembly_summary(
        _design(
            _part("R1"),
            _part("R2"),
            _part("R3", side="B"),
            _part("R4", dnp=True),
            _part("H1", in_bom=False, lands=npth),
            _part("U1", lands=PAD + npth),
        )
    )
    assert (summary.smt_front, summary.smt_back) == (3, 1)
    assert summary.hand_wired == ()
    assert summary.lines()[0] == "SMT parts: 3 front, 1 back"
