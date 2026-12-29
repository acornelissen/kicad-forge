"""kforge sch render: netlist in, readable .kicad_sch out, same connectivity.

The key test is the round trip. Render a netlist, have kicad-cli export the
netlist of what was drawn, and demand the same components and the same
(ref, pin) groups per net, with named nets keeping their names. That is the
only check that cannot be fooled by a schematic that loads, passes ERC and
is wired wrong.
"""

import json
import subprocess
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.gates.base import Context
from kforge.gates.sch_subunit import SchSubunit
from kforge.kicad import export_netlist, kicad_cli
from kforge.sch.netlist import compare, load_netlist_file
from kforge.sch.overlap import outside_frame, overlaps
from kforge.sch.render import draw, render

FIX = Path(__file__).parent / "fixtures" / "render"

# name -> (netlist, extra symbol libraries)
FIXTURES = {
    "small": ("small.net", {}),
    "hier": ("hier.net", {}),
    "t45": ("t45.net", {"74HC125": "t45_74HC125.kicad_sym"}),
    "skidl_spike": ("skidl_spike.net", {}),
}

# ERC errors the input explains, per fixture. Anything else is a renderer bug.
#   power_pin_not_driven: a netlist carries no PWR_FLAG (KiCad leaves power
#     symbols out of it, SKiDL never had them), so nothing on the sheet says
#     a power input is driven. The spike has no power_in pins at all.
ERC_ALLOWED = {
    "small": {"power_pin_not_driven"},
    "hier": {"power_pin_not_driven"},
    "t45": {"power_pin_not_driven"},
    "skidl_spike": set(),
}


def _render(name, tmp_path):
    net, libs = FIXTURES[name]
    out = tmp_path / name
    extra = {k: FIX / v for k, v in libs.items()}
    root = render(FIX / net, out, sym_libs=extra).root
    return root, out


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    cache = {}

    def get(name):
        if name not in cache:
            cache[name] = _render(name, tmp_path_factory.mktemp("render"))
        return cache[name]

    return get


@pytest.mark.kicad
@pytest.mark.parametrize("name", FIXTURES)
def test_round_trip_connectivity_is_identical(name, rendered, tmp_path):
    root, _ = rendered(name)
    exported = tmp_path / "back.net"
    export_netlist(root, exported)
    expected = load_netlist_file(FIX / FIXTURES[name][0])
    assert compare(expected, load_netlist_file(exported)) == []


@pytest.mark.kicad
@pytest.mark.parametrize("name", FIXTURES)
def test_every_sheet_passes_sch_subunit(name, rendered):
    _, out = rendered(name)
    for sch in sorted(out.glob("*.kicad_sch")):
        ctx = Context(repo=out, sch=sch, pcb=None)
        result = SchSubunit().run(ctx)
        assert result.status == "pass", (sch.name, result.findings)


@pytest.mark.kicad
@pytest.mark.parametrize("name", FIXTURES)
def test_no_text_overlaps_text_or_a_symbol_body(name, rendered):
    _, out = rendered(name)
    for sch in sorted(out.glob("*.kicad_sch")):
        assert overlaps(sch) == [], sch.name


@pytest.mark.kicad
@pytest.mark.parametrize("name", FIXTURES)
def test_everything_fits_inside_the_frame(name, rendered):
    _, out = rendered(name)
    for sch in sorted(out.glob("*.kicad_sch")):
        assert outside_frame(sch) == [], sch.name


@pytest.mark.kicad
@pytest.mark.parametrize("name", FIXTURES)
def test_erc_errors_are_only_the_ones_the_input_explains(name, rendered, tmp_path):
    root, _ = rendered(name)
    report = tmp_path / "erc.json"
    subprocess.run(
        [kicad_cli(), "sch", "erc", "--format", "json", "-o", str(report), str(root)],
        capture_output=True,
        check=False,
    )
    data = json.loads(report.read_text())
    errors = {
        v["type"]
        for sheet in data["sheets"]
        for v in sheet["violations"]
        if v["severity"] == "error"
    }
    assert errors <= ERC_ALLOWED[name], errors - ERC_ALLOWED[name]


@pytest.mark.kicad
def test_rendering_is_deterministic(tmp_path):
    a = render(FIX / "hier.net", tmp_path / "a").root
    b = render(FIX / "hier.net", tmp_path / "b").root
    files = sorted(p.name for p in a.parent.glob("*.kicad_sch"))
    assert files == sorted(p.name for p in b.parent.glob("*.kicad_sch"))
    for f in files:
        assert (a.parent / f).read_text() == (b.parent / f).read_text(), f


@pytest.mark.kicad
def test_flat_netlist_renders_one_sheet_hierarchy_one_per_sheetpath(rendered):
    _, small = rendered("small")
    assert [p.name for p in small.glob("*.kicad_sch")] == ["small.kicad_sch"]
    _, hier = rendered("hier")
    assert sorted(p.name for p in hier.glob("*.kicad_sch")) == [
        "amp.kicad_sch",
        "amp_bias.kicad_sch",
        "hier.kicad_sch",
        "power.kicad_sch",
    ]


def _netlist(comps, nets):
    body = "".join(
        f'(comp (ref "{r}") (value "v") (libsource (lib "{lib}") (part "{part}"))'
        f' (sheetpath (names "/")))'
        for r, lib, part in comps
    )
    net_body = "".join(
        f'(net (code "{i}") (name "{name}")'
        + "".join(f'(node (ref "{m[0]}") (pin "{m[1]}"))' for m in members)
        + ")"
        for i, (name, members) in enumerate(nets, 1)
    )
    return f'(export (version "E") (components {body}) (nets {net_body}))'


@pytest.mark.kicad
def test_refuses_a_power_symbol_as_a_component(tmp_path):
    net = tmp_path / "p.net"
    net.write_text(_netlist([("#PWR1", "power", "GND")], []))
    with pytest.raises(ForgeError, match="power symbol"):
        render(net, tmp_path / "out")


@pytest.mark.kicad
def test_power_flags_are_drawn_and_quiet_power_pin_not_driven(tmp_path):
    # A PWR_FLAG is a power symbol, but not a net name: it only tells ERC a net
    # is driven. Without it a board whose supply reaches its loads through a
    # link or a connector can never pass ERC. KiCad leaves power symbols out
    # of its netlist, so the round trip must ignore the flags.
    net = tmp_path / "p.net"
    net.write_text(
        _netlist(
            [
                ("U1", "Regulator_Linear", "AP1117-15"),
                ("R1", "Device", "R"),
                ("#FLG01", "power", "PWR_FLAG"),
                ("#FLG02", "power", "PWR_FLAG"),
            ],
            [
                ("VIN", [("U1", "3"), ("#FLG01", "1")]),
                ("GND", [("U1", "1"), ("R1", "2"), ("#FLG02", "1")]),
                ("VOUT", [("U1", "2"), ("R1", "1")]),
            ],
        )
    )
    from kforge.sch.render import verify

    root = render(net, tmp_path / "out").root
    assert verify(net, root) == []
    report = tmp_path / "erc.json"
    subprocess.run(
        [kicad_cli(), "sch", "erc", "--format", "json", "-o", str(report), str(root)],
        capture_output=True,
        check=False,
    )
    types = {
        v["type"]
        for sheet in json.loads(report.read_text())["sheets"]
        for v in sheet["violations"]
    }
    assert "power_pin_not_driven" not in types


@pytest.mark.kicad
def test_refuses_a_pin_the_symbol_does_not_have(tmp_path):
    net = tmp_path / "p.net"
    net.write_text(_netlist([("R1", "Device", "R")], [("/A", [("R1", "3")])]))
    with pytest.raises(ForgeError, match="R1 has no pin 3"):
        render(net, tmp_path / "out")


@pytest.mark.kicad
def test_cli_renders_and_verifies(tmp_path, capsys):
    from kforge.cli import main

    out = tmp_path / "out"
    assert (
        main(["sch", "render", "--netlist", str(FIX / "small.net"), "--out", str(out)])
        == 0
    )
    assert "PASS" in capsys.readouterr().out
    assert (out / "small.kicad_sch").exists()
    # A second render replaces kforge's own output.
    assert (
        main(["sch", "render", "--netlist", str(FIX / "small.net"), "--out", str(out)])
        == 0
    )


@pytest.mark.kicad
def test_refuses_to_overwrite_a_sheet_forge_did_not_draw(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "small.kicad_sch").write_text(
        '(kicad_sch (version 20260306) (generator "eeschema"))'
    )
    with pytest.raises(ForgeError, match="not drawn by kforge"):
        render(FIX / "small.net", out)


# --- sheets an earlier render left behind


def _drawn(folder, name, source="hier.net", generator="kforge"):
    """A sheet as a render of `source` would have left it."""
    path = folder / name
    path.write_text(
        f'(kicad_sch (version 20260306) (generator "{generator}")'
        f' (title_block (title "x")'
        f' (comment 1 "Drawn by {generator} sch render from {source}")))'
    )
    return path


def test_stale_is_a_sheet_this_netlist_drew_before_and_does_not_now(tmp_path):
    from kforge.sch.render import _stale_sheets

    kept = _drawn(tmp_path, "hier.kicad_sch")
    gone = _drawn(tmp_path, "power.kicad_sch")
    assert _stale_sheets(tmp_path, {kept.name}, "hier.net") == [gone]


def test_a_sheet_drawn_under_the_old_command_name_is_still_ours(tmp_path):
    from kforge.sch.render import _stale_sheets

    gone = _drawn(tmp_path, "power.kicad_sch", generator="forge")
    assert _stale_sheets(tmp_path, set(), "hier.net") == [gone]


def test_what_is_not_this_netlists_own_drawing_is_never_stale(tmp_path):
    from kforge.sch.render import _stale_sheets

    # Drawn by hand in KiCad.
    (tmp_path / "hand.kicad_sch").write_text(
        '(kicad_sch (version 20260306) (generator "eeschema"))'
    )
    # Hand-drawn, with a title that happens to quote the line.
    (tmp_path / "quoted.kicad_sch").write_text(
        '(kicad_sch (generator "eeschema") (title_block'
        ' (comment 1 "Drawn by kforge sch render from hier.net")))'
    )
    # Another board, rendered into the same folder.
    _drawn(tmp_path, "other.kicad_sch", source="other.net")
    # Generated, but with no word on what from.
    (tmp_path / "bare.kicad_sch").write_text('(kicad_sch (generator "kforge"))')
    # Not a sheet at all.
    (tmp_path / "notes.txt").write_text('(generator "kforge") from hier.net')
    # A link: what it points at is not this folder's to delete.
    target = _drawn(tmp_path.parent, "elsewhere.kicad_sch")
    (tmp_path / "link.kicad_sch").symlink_to(target)
    # A sheet in a folder below is not in this folder.
    (tmp_path / "sub").mkdir()
    _drawn(tmp_path / "sub", "deep.kicad_sch")

    assert _stale_sheets(tmp_path, set(), "hier.net") == []


def _renamed_power_sheet(tmp_path) -> Path:
    """hier.net with its /power/ sheet renamed /supply/, under the same file
    name, as a circuit edit would leave it."""
    folder = tmp_path / "edited"
    folder.mkdir()
    text = (FIX / "hier.net").read_text().replace("/power/", "/supply/")
    (folder / "hier.net").write_text(text)
    return folder / "hier.net"


@pytest.mark.kicad
def test_a_renamed_sheet_leaves_no_stale_drawing(tmp_path):
    out = tmp_path / "out"
    first = render(FIX / "hier.net", out)
    assert first.removed == ()
    assert (out / "power.kicad_sch").is_file()
    by_hand = out / "notes.kicad_sch"
    by_hand.write_text('(kicad_sch (version 20260306) (generator "eeschema"))')
    other = _drawn(out, "other.kicad_sch", source="other.net")

    second = render(_renamed_power_sheet(tmp_path), out)

    assert second.removed == (out / "power.kicad_sch",)
    assert not (out / "power.kicad_sch").exists()
    assert (out / "supply.kicad_sch").is_file()
    assert by_hand.is_file() and other.is_file()


@pytest.mark.kicad
def test_rendering_the_same_circuit_again_removes_nothing(tmp_path):
    out = tmp_path / "out"
    before = sorted(p.name for p in render(FIX / "hier.net", out).root.parent.iterdir())
    again = render(FIX / "hier.net", out)
    assert again.removed == ()
    assert sorted(p.name for p in out.iterdir()) == before


@pytest.mark.kicad
def test_a_render_that_is_refused_removes_nothing(tmp_path):
    out = tmp_path / "out"
    render(FIX / "hier.net", out)
    # The edited circuit wants supply.kicad_sch, and someone drew that by hand.
    (out / "supply.kicad_sch").write_text(
        '(kicad_sch (version 20260306) (generator "eeschema"))'
    )
    with pytest.raises(ForgeError, match="not drawn by kforge"):
        render(_renamed_power_sheet(tmp_path), out)
    assert (out / "power.kicad_sch").is_file()


@pytest.mark.kicad
def test_cli_names_each_sheet_it_removed(tmp_path, capsys):
    from kforge.cli import main

    out = tmp_path / "out"
    render(FIX / "hier.net", out)
    edited = _renamed_power_sheet(tmp_path)
    main(["sch", "render", "--netlist", str(edited), "--out", str(out), "--no-verify"])
    said = capsys.readouterr().out
    assert f"removed {out / 'power.kicad_sch'}" in said


# --- --check: are the committed sheets what the circuit draws now?


def _check(netlist, out, capsys):
    from kforge.cli import main

    code = main(
        ["sch", "render", "--netlist", str(netlist), "--out", str(out), "--check"]
    )
    return code, capsys.readouterr().out


@pytest.mark.kicad
def test_check_passes_sheets_a_render_would_leave_as_they_are(tmp_path, capsys):
    out = tmp_path / "out"
    render(FIX / "hier.net", out)
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    code, said = _check(FIX / "hier.net", out, capsys)
    assert code == 0 and "PASS" in said
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before


@pytest.mark.kicad
def test_check_fails_a_sheet_that_differs_in_any_byte_and_writes_nothing(
    tmp_path, capsys
):
    """Maintainer's decision, 2026-12-28: a sheet whose SKiDL Line fields
    alone are stale fails too. MRBP's root sheet named parts.py:211 for five
    days after a comment moved the line to 212."""
    out = tmp_path / "out"
    render(FIX / "hier.net", out)
    root = out / "hier.kicad_sch"
    edited = root.read_text().replace("(at ", "(at  ", 1)
    root.write_text(edited)
    code, said = _check(FIX / "hier.net", out, capsys)
    assert code == 1 and "FAIL" in said
    assert f"{root}: not what the circuit draws now" in said
    assert root.read_text() == edited


@pytest.mark.kicad
def test_check_names_a_missing_sheet_and_one_the_circuit_dropped(tmp_path, capsys):
    out = tmp_path / "out"
    render(FIX / "hier.net", out)
    (out / "hier.kicad_sch").unlink()
    edited = _renamed_power_sheet(tmp_path)
    code, said = _check(edited, out, capsys)
    assert code == 1
    assert f"{out / 'hier.kicad_sch'}: missing" in said
    assert f"{out / 'supply.kicad_sch'}: missing" in said
    assert f"{out / 'power.kicad_sch'}: the circuit no longer has this sheet" in said
    assert (out / "power.kicad_sch").is_file()  # named, not deleted


@pytest.mark.kicad
def test_the_root_sheet_is_titled_by_name_not_by_the_netlist_file(tmp_path):
    # An entry file names the netlist (icarus_board.py leaves icarus_board.net);
    # --name is the board's name, so the title follows it.
    drawing = draw(FIX / "hier.net", name="board")
    assert '(title "board")' in drawing.sheets[drawing.root]
