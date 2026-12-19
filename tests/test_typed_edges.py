"""Edges the type checker found: a value that can be missing, met at run time.

Each test feeds the code the input that the old code crashed on with an
AttributeError or TypeError, and asks for kforge's own error instead.
"""

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board import stitch
from kforge.sexpr import parse


def test_a_node_names_the_child_a_file_lacks():
    node = parse("(symbol (at 1 2))")
    assert node.need("at").atom(0) == "1"
    with pytest.raises(ForgeError, match=r"\(symbol \.\.\.\) has no \(size \.\.\.\)"):
        node.need("size")


def test_stitch_refuses_a_stranded_pad_that_has_no_number(tmp_path, monkeypatch):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    monkeypatch.setattr("kforge.board._require", lambda *a, **k: None)
    monkeypatch.setattr("kforge.board.net_clearance", lambda *a, **k: 0.2)
    monkeypatch.setattr("kforge.board.net_via", lambda *a, **k: (0.4, 0.2))
    unconnected = {
        "unconnected_items": [{"items": [{"description": "Pad  [GND] of U1"}]}]
    }
    monkeypatch.setattr("kforge.kicad.drc_json", lambda *a, **k: unconnected)
    with pytest.raises(ForgeError, match="cannot name the pad"):
        stitch(Path(pcb), ["GND"])
