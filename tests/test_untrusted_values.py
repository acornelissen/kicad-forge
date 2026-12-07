"""Values that come from a board file and end up somewhere they could act:
a URL, a file name, a command printed for someone to paste. A board is
other people's data.
"""

import shlex

import pytest

from kforge import ForgeError
from kforge.model import lcsc_number
from kforge.model.from_pcb import load_pcb

HOSTILE = [
    "C123; touch pwned",
    "../../etc/passwd",
    "C12{3,4}",
    "C12 34",
    "c123",
    "C",
    "12345",
]


def _pcb(tmp_path, lcsc):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))'
        ' (footprint "R_0603" (layer "F.Cu") (at 0 0) (property "Reference" "R7")'
        f' (property "LCSC" "{lcsc}") (pad "1" smd rect (at 0 0) (size 1 1))))'
    )
    return p


@pytest.mark.parametrize("value", ["C1", "C25804", "C2913198"])
def test_an_lcsc_number_is_c_and_digits(value):
    assert lcsc_number(value, "R7") == value


@pytest.mark.parametrize("value", [None, "", "  ", "~"])
def test_an_empty_field_is_no_number(value):
    assert lcsc_number(value, "R7") is None


@pytest.mark.parametrize("value", HOSTILE)
def test_anything_else_is_refused_and_says_which_part(value):
    with pytest.raises(ForgeError, match="R7") as e:
        lcsc_number(value, "R7")
    assert "C followed by digits" in str(e.value)


def test_a_board_is_refused_at_the_door(tmp_path):
    with pytest.raises(ForgeError, match="R7"):
        load_pcb(_pcb(tmp_path, "C123; touch pwned"))
    assert load_pcb(_pcb(tmp_path, "C25804")).parts["R7"].lcsc == "C25804"


def test_a_schematic_is_refused_at_the_door(tmp_path):
    from kforge.sch.read import load_sch, to_design

    sch = tmp_path / "b.kicad_sch"
    sch.write_text(
        '(kicad_sch (version 20260306) (symbol (lib_id "Device:R")'
        ' (property "Reference" "R7") (property "LCSC" "C1$(id)")))'
    )
    with pytest.raises(ForgeError, match="R7"):
        to_design(load_sch(sch))


@pytest.mark.parametrize("value", HOSTILE)
def test_a_rotation_fact_is_never_written_under_such_a_name(tmp_path, value):
    from kforge.facts import write_rotation_fact

    (tmp_path / "kforge.facts").mkdir()
    with pytest.raises(ForgeError, match="C followed by digits"):
        write_rotation_fact(value, 0, "test", 0.0, "lib:X", repo=tmp_path)
    assert list(tmp_path.rglob("*.toml")) == []


@pytest.mark.parametrize("value", HOSTILE)
def test_easyeda_is_never_asked_for_such_a_name(value):
    from kforge.source.easyeda import component_pads

    asked = []
    with pytest.raises(ForgeError):
        component_pads(value, fetch=lambda url: asked.append(url) or "{}")
    assert asked == []


def _curl_argv(monkeypatch, module, call):
    import subprocess

    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    call()
    return seen[0]


def _check_locked_down(argv):
    assert argv[:2] == ["curl", "-q"]  # -q first, or ~/.curlrc is still read
    assert "-g" in argv  # no {a,b} or [1-9] expansion of the URL
    assert argv[argv.index("--proto") + 1] == "=https"
    assert int(argv[argv.index("--max-filesize") + 1]) > 0


def test_the_easyeda_fetch_is_locked_down(monkeypatch):
    from kforge.source import easyeda

    argv = _curl_argv(
        monkeypatch, easyeda, lambda: easyeda._curl_fetch("https://easyeda.com/x")
    )
    _check_locked_down(argv)


def test_the_jlcpcb_fetch_is_locked_down(monkeypatch):
    from kforge.source import jlcpcb

    argv = _curl_argv(
        monkeypatch, jlcpcb, lambda: jlcpcb._curl_once("https://jlcpcb.com/x", "{}")
    )
    _check_locked_down(argv)


def test_the_printed_add_rotation_command_survives_a_hostile_footprint_name():
    from kforge.cli import _add_rotation_command

    footprint = "lib:R_0603'; touch pwned; echo '"
    line = _add_rotation_command(
        "C25804",
        90,
        0.012,
        footprint,
        origin=(0.5, -1.27),
        contradicts="previous fact: 0",
    )
    argv = shlex.split(line)
    assert argv[:4] == ["kforge", "facts", "add-rotation", "C25804"]
    assert argv[argv.index("--footprint") + 1] == footprint
    assert argv[argv.index("--measured-by") + 1] == "kforge facts verify-rotation"
    assert argv[argv.index("--contradicts") + 1] == "previous fact: 0"
    assert "--origin=0.5000,-1.2700" in argv
    assert "touch" not in [a for a in argv if a != footprint]
