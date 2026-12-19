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


def test_kicad_11_is_refused_before_pcbnew_is_looked_for(tmp_path, monkeypatch):
    """KiCad 11 has no pcbnew module. A board step on it failed looking for
    a Python that has one, which said to set a variable that cannot help."""
    _cli(tmp_path, monkeypatch, "11.0.0")
    with pytest.raises(ForgeError, match=r"KiCad 11\.0\.0.*KiCad 10"):
        backend.select()


def test_a_board_step_on_kicad_11_is_refused(tmp_path, monkeypatch):
    from kforge.board import _run

    _cli(tmp_path, monkeypatch, "11.0.0")
    monkeypatch.setenv("KFORGE_KICAD_PYTHON", str(tmp_path / "never-run"))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    with pytest.raises(ForgeError, match="no pcbnew"):
        _run({"pcb": str(pcb)}, "labels")


def test_a_version_kicad_cli_does_not_give_leaves_the_step_to_pcbnew(
    tmp_path, monkeypatch
):
    """As before there was a choice: pcbnew is tried, and says what is
    missing if it is."""
    _cli(tmp_path, monkeypatch, "garbage")
    assert isinstance(backend.select(), backend.SwigBackend)
