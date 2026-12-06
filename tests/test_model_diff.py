from pathlib import Path

from kforge.model import Design, Part
from kforge.model.diff import bom_diff


def _design(**parts):
    return Design(source=Path("x"), kind="pcb", parts=parts)


def test_bom_diff_added_and_removed():
    a = _design(R1=Part(ref="R1"))
    b = _design(R1=Part(ref="R1"), R2=Part(ref="R2"))
    d = bom_diff(a, b)
    assert d.added == ("R2",)
    assert d.removed == ()
    assert d.changed == ()


def test_bom_diff_footprint_swap_is_a_change():
    # The J8 incident: sixteen joints moved from through-hole to SMD and
    # nothing noticed - a footprint change on an unchanged ref.
    a = _design(J8=Part(ref="J8", footprint="Connector_THT:JST"))
    b = _design(J8=Part(ref="J8", footprint="Connector_SMD:JST"))
    d = bom_diff(a, b)
    assert d.added == () and d.removed == ()
    ((ref, diffs),) = d.changed
    assert ref == "J8"
    assert any("footprint" in x for x in diffs)


def test_bom_diff_identical_boards_are_clean():
    a = _design(R1=Part(ref="R1", value="10k"))
    b = _design(R1=Part(ref="R1", value="10k"))
    d = bom_diff(a, b)
    assert d.added == () and d.removed == () and d.changed == ()
