"""Which KiCad carries out a board step (kforge.board.backend)."""

import stat

import pytest

from kforge import ForgeError
from kforge.board import backend


def _cli(tmp_path, monkeypatch, said):
    exe = tmp_path / "kicad-cli"
    exe.write_text(f"#!/bin/sh\necho {said}\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("KFORGE_KICAD_CLI", str(exe))


def test_kicad_10_carries_out_board_steps_in_pcbnew(tmp_path, monkeypatch):
    _cli(tmp_path, monkeypatch, "10.0.9")
    assert isinstance(backend.select(), backend.SwigBackend)


def test_kicad_11_carries_out_board_steps_over_ipc(tmp_path, monkeypatch):
    """KiCad 11 has no pcbnew module: its board steps go over the IPC API.
    (Was a refusal before the IPC backend existed.)"""
    from kforge.board.ipc import IpcBackend

    _cli(tmp_path, monkeypatch, "11.0.0")
    assert isinstance(backend.select(), IpcBackend)


def test_a_step_still_in_pcbnew_is_refused_on_kicad_11(tmp_path, monkeypatch):
    """A step that has not moved to primitive edits is refused with what to
    do, not by a search for a Python that cannot import pcbnew."""
    from kforge.board import _run

    _cli(tmp_path, monkeypatch, "11.0.0")
    monkeypatch.setenv("KFORGE_KICAD_PYTHON", str(tmp_path / "never-run"))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    with pytest.raises(ForgeError, match="board labels does not run on KiCad 11"):
        _run({"pcb": str(pcb)}, "labels")


def test_a_version_kicad_cli_does_not_give_leaves_the_step_to_pcbnew(
    tmp_path, monkeypatch
):
    """As before there was a choice: pcbnew is tried, and says what is
    missing if it is."""
    _cli(tmp_path, monkeypatch, "garbage")
    assert isinstance(backend.select(), backend.SwigBackend)


def test_footprint_libraries_come_from_kicad_11_s_folder(tmp_path, monkeypatch):
    """KiCad 11 names its footprint folder KICAD11_FOOTPRINT_DIR; board
    sync read only KiCad 10's variable."""
    from kforge.board import footprint_libraries

    (tmp_path / "lib" / "Resistor_SMD.pretty").mkdir(parents=True)
    monkeypatch.delenv("KICAD10_FOOTPRINT_DIR", raising=False)
    monkeypatch.setenv("KICAD11_FOOTPRINT_DIR", str(tmp_path / "lib"))
    libs = footprint_libraries(tmp_path / "x.kicad_pcb")
    assert libs["Resistor_SMD"] == str(tmp_path / "lib" / "Resistor_SMD.pretty")
