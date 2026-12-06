from pathlib import Path

from kforge.model import LCSC_KEYS, Design, Net, Part, pick


def test_part_defaults():
    p = Part(ref="R1")
    assert p.lcsc is None and p.in_bom and p.lands == ()


def test_pick_aliases():
    assert pick({"LCSC Part #": "C123"}, LCSC_KEYS) == "C123"
    assert pick({"other": "x"}, LCSC_KEYS) is None
    assert pick({"LCSC": ""}, LCSC_KEYS) is None  # empty string is absent


def test_design_containers():
    d = Design(source=Path("x"), kind="netlist")
    d.nets["GND"] = Net(name="GND", nodes=(("R1", "1"),))
    assert d.parts == {} and "GND" in d.nets
