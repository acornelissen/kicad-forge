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


def test_stitch_refuses_a_drc_report_naming_a_pad_it_cannot_find(tmp_path, monkeypatch):
    """stitch once took its targets from DRC's descriptions and refused a
    pad with no number in one; it now finds them itself, and refuses a
    report naming copper its own reading lacks."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    monkeypatch.setattr("kforge.board._require", lambda *a, **k: None)
    unconnected = {
        "unconnected_items": [{"items": [{"description": "Pad  [GND] of U1"}]}]
    }
    monkeypatch.setattr("kforge.kicad.drc_json", lambda *a, **k: unconnected)
    with pytest.raises(ForgeError, match="1 missing connection.*kforge 0"):
        stitch(Path(pcb), ["GND"])
