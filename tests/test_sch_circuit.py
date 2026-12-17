"""kforge sch render --circuit: run a SKiDL circuit, take the netlist it left.

Most of these use a plain Python script in SKiDL's place. kforge only cares
that the script runs and leaves one netlist in its working folder; what
writes the netlist is the circuit's business.
"""

import importlib.util
import textwrap
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.cli import main
from kforge.sch import circuit as circuit_mod
from kforge.sch.circuit import _environment, _said, built_netlist

NETLIST = "(export (version D) (components) (nets))"


def _script(tmp_path, body, name="board.py") -> Path:
    folder = tmp_path / "circuits"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(textwrap.dedent(body))
    return path


def _writes(*names) -> str:
    return "\n".join(f"open({n!r}, 'w').write({NETLIST!r})" for n in names) + "\n"


def test_the_one_netlist_left_in_the_working_folder_is_the_result(tmp_path):
    with built_netlist(_script(tmp_path, _writes("board.net"))) as netlist:
        assert netlist.name == "board.net"
        assert netlist.read_text() == NETLIST
        folder = netlist.parent
    assert not folder.exists()  # nothing is kept unless asked for


def test_the_circuits_own_folder_is_left_as_it_was(tmp_path):
    script = _script(tmp_path, _writes("board.net", "board.log", "board.erc"))
    with built_netlist(script):
        pass
    assert sorted(p.name for p in script.parent.iterdir()) == ["board.py"]


def test_keep_copies_the_netlist_and_skidls_log_files(tmp_path):
    script = _script(tmp_path, _writes("board.net", "board.log", "board_sklib.py"))
    keep = tmp_path / "build"
    with built_netlist(script, keep) as netlist:
        assert netlist == keep / "board.net"
    assert sorted(p.name for p in keep.iterdir()) == ["board.log", "board.net"]
    assert (keep / "board.net").read_text() == NETLIST


def test_a_circuit_can_import_the_modules_beside_it(tmp_path):
    _script(tmp_path, "NAME = 'from_parts.net'\n", name="parts.py")
    script = _script(
        tmp_path, f"from parts import NAME\nopen(NAME, 'w').write({NETLIST!r})\n"
    )
    with built_netlist(script) as netlist:
        assert netlist.name == "from_parts.net"


def test_no_netlist_is_refused_and_says_how_to_write_one(tmp_path):
    with (
        pytest.raises(ForgeError, match=r"left none.*generate_netlist\(\)"),
        built_netlist(_script(tmp_path, "pass\n")),
    ):
        pass


def test_two_netlists_are_refused_by_name(tmp_path):
    with (
        pytest.raises(ForgeError, match=r"left a\.net, b\.net"),
        built_netlist(_script(tmp_path, _writes("a.net", "b.net"))),
    ):
        pass


def test_a_failing_circuit_is_refused_and_its_output_shown(tmp_path, capsys):
    script = _script(tmp_path, "import sys\nsys.exit('open pins: U1:4')\n")
    with (
        pytest.raises(ForgeError, match=r"board\.py failed \(exit 1\)"),
        built_netlist(script),
    ):
        pass
    assert "open pins: U1:4" in capsys.readouterr().out


def test_missing_skidl_names_the_extra(tmp_path):
    script = _script(
        tmp_path, "raise ModuleNotFoundError(\"No module named 'skidl'\")\n"
    )
    with (
        pytest.raises(ForgeError, match=r"kicad-forge\[skidl\]"),
        built_netlist(script),
    ):
        pass


def test_a_missing_circuit_file_is_refused(tmp_path):
    with (
        pytest.raises(ForgeError, match="circuit not found"),
        built_netlist(tmp_path / "nope.py"),
    ):
        pass


def test_a_hung_circuit_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(circuit_mod, "TIMEOUT_S", 0.2)
    script = _script(tmp_path, "import time\ntime.sleep(30)\n")
    with pytest.raises(ForgeError, match="still running"), built_netlist(script):
        pass


def test_only_lines_known_to_say_nothing_are_dropped():
    """6j4: a capture that passed printed 'ERROR: No footprint for
    PWR_FLAG/#FLG01', fp-lib-table and tag warnings, and SKiDL's count of
    them, and a reader took them for errors. A part with no footprint is
    still said, and so is anything kforge does not know."""
    missing = "_SYMBOL_DIR environment variable is missing, so the default"
    out = _said(
        f"WARNING: KICAD8{missing}\n"
        f"WARNING: KICAD{missing}\n"
        f"WARNING: KICAD10{missing}\n"
        "WARNING: fp-lib-table file was not found. Component footprints are not available.\n"
        "ERROR: No footprint for PWR_FLAG/#FLG01.\n"
        "WARNING: No footprint for R1\n"
        "WARNING: Missing tag on  instantiated at /tmp/x/<frozen importlib._bootstrap>:488.\n"
        "WARNING: Missing tag on U1 instantiated at board.py:12.\n"
        "INFO: 5 warnings found while generating netlist.\n"
        "INFO: 0 errors found while generating netlist.\n"
    )
    assert out.splitlines() == [
        f"WARNING: KICAD10{missing}",
        "WARNING: No footprint for R1",
        "WARNING: Missing tag on U1 instantiated at board.py:12.",
    ]


def test_skidl_is_pointed_at_kicad_10s_symbols_when_nothing_says_where(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("KICAD10_SYMBOL_DIR", raising=False)
    monkeypatch.setattr(circuit_mod, "system_symbol_dir", lambda: tmp_path)
    assert _environment()["KICAD10_SYMBOL_DIR"] == str(tmp_path)


def test_a_symbol_folder_already_named_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", "/chosen/by/the/user")
    monkeypatch.setattr(circuit_mod, "system_symbol_dir", lambda: tmp_path)
    assert _environment()["KICAD10_SYMBOL_DIR"] == "/chosen/by/the/user"


def test_a_symbol_folder_that_does_not_exist_is_not_invented(tmp_path, monkeypatch):
    monkeypatch.delenv("KICAD10_SYMBOL_DIR", raising=False)
    monkeypatch.setattr(circuit_mod, "system_symbol_dir", lambda: tmp_path / "no")
    assert "KICAD10_SYMBOL_DIR" not in _environment()


def test_render_takes_a_circuit_or_a_netlist_never_both(tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["sch", "render", "--circuit", "c.py", "--netlist", "n.net", "--out", "o"])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        main(["sch", "render", "--out", "o"])
    assert e.value.code == 2


def test_build_without_a_circuit_is_refused(tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["sch", "render", "--netlist", "n.net", "--out", "o", "--build", "b"])
    assert e.value.code == 2


@pytest.mark.kicad
def test_a_real_skidl_circuit_is_drawn_and_proven(tmp_path, capsys):
    # Looked up, not imported: importing SKiDL here would write its log
    # files into whatever folder the tests run from.
    if importlib.util.find_spec("skidl") is None:
        pytest.skip("needs SKiDL (the skidl extra)")
    script = _script(
        tmp_path,
        """
        from skidl import Net, Part, generate_netlist

        r1 = Part("Device", "R", value="1k", tag="r1",
                  footprint="Resistor_SMD:R_0603_1608Metric")
        d1 = Part("Device", "LED", value="RED", tag="d1",
                  footprint="LED_SMD:LED_0603_1608Metric")
        vcc, gnd, mid = Net("VCC"), Net("GND"), Net("MID")
        vcc += r1[1]
        mid += r1[2], d1["A"]
        gnd += d1["K"]
        generate_netlist()
        """,
        name="blinky.py",
    )
    out, build = tmp_path / "sch", tmp_path / "build"
    code = main(
        [
            "sch",
            "render",
            "--circuit",
            str(script),
            "--out",
            str(out),
            "--build",
            str(build),
        ]
    )
    said = capsys.readouterr().out
    assert code == 0, said
    assert "PASS  kicad-cli's netlist of the drawing matches the input" in said
    assert (out / "blinky.kicad_sch").is_file()
    assert (build / "blinky.net").is_file()
    assert sorted(p.name for p in script.parent.iterdir()) == ["blinky.py"]
