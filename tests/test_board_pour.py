"""kforge.toml's [board.pour]: how board sync fills its zones."""

from __future__ import annotations

import pytest

from kforge import ForgeError
from kforge.board.pour import DEFAULTS, pour_config, solid_pads

QFN = """(footprint "QFN" (layer "F.Cu")
  (pad "1" smd rect (at -2 -1) (size 0.6 0.3) (layers "F.Cu" "F.Mask" "F.Paste"))
  (pad "2" smd rect (at -2 1) (size 0.6 0.3) (layers "F.Cu" "F.Mask" "F.Paste"))
  (pad "3" smd rect (at 2 1) (size 0.6 0.3) (layers "F.Cu" "F.Mask" "F.Paste"))
  (pad "4" smd rect (at 2 -1) (size 0.6 0.3) (layers "F.Cu" "F.Mask" "F.Paste"))
  (pad "5" smd rect (at 0 0) (size 2.4 2.4) (layers "F.Cu" "F.Mask"))
  (pad "5" thru_hole circle (at 0 0) (size 0.5 0.5) (drill 0.2) (layers "*.Cu"))
)
"""


def test_without_a_table_pours_keep_the_width_they_always_had():
    assert pour_config(None).of("GND") == dict.fromkeys(DEFAULTS, 0.25)


def test_a_net_takes_its_own_settings_over_the_tables():
    c = pour_config({"clearance_mm": 0.1, "min_width_mm": 0.1,
                     "nets": {"+5V": {"clearance_mm": 0.3}}})  # fmt: skip
    assert c.of("GND") == {"clearance_mm": 0.1, "min_width_mm": 0.1,
                           "thermal_gap_mm": 0.25, "spoke_mm": 0.25}  # fmt: skip
    assert c.of("+5V") == {**c.of("GND"), "clearance_mm": 0.3}


def test_no_clearance_of_its_own_leaves_a_zone_to_its_net_class():
    assert pour_config({"clearance_mm": 0}).of("GND")["clearance_mm"] == 0


@pytest.mark.parametrize(
    ("table", "says"),
    [
        ([], "must be a table"),
        ({"clearence_mm": 0.1}, "no setting clearence_mm"),
        ({"clearance_mm": "0.1"}, "must be a number"),
        ({"clearance_mm": True}, "must be a number"),
        ({"clearance_mm": float("nan")}, "must be a number"),
        ({"clearance_mm": -0.1}, "more than 0"),
        ({"min_width_mm": 0}, "more than 0"),
        ({"nets": {"GND": 0.1}}, "must be a table"),
        ({"nets": {"GND": {"solid": ["U1"]}}}, "no setting solid"),
        ({"solid": "U1"}, "solid is a list"),
        ({"min_width_mm": 0.3}, "would fill no spoke"),
        ({"nets": {"GND": {"spoke_mm": 0.2}}}, "would fill no spoke"),
    ],
)
def test_a_setting_that_cannot_be_right_is_refused(table, says):
    with pytest.raises(ForgeError, match=says):
        pour_config(table)


def _parts(tmp_path):
    (tmp_path / "QFN.kicad_mod").write_text(QFN)
    return [{"ref": "U1", "footprint": "lib:QFN", "lib_dir": str(tmp_path)}]


def test_a_part_named_alone_means_its_exposed_pads(tmp_path):
    assert solid_pads(("U1",), _parts(tmp_path), {}) == {"U1": ("5",)}
    assert solid_pads(("U1:2", "U1"), _parts(tmp_path), {}) == {"U1": ("2", "5")}


@pytest.mark.parametrize(
    ("name", "says"),
    [("U9", "netlist does not have"), ("U1:77", "footprint does not have")],
)
def test_a_pad_that_is_not_there_is_refused(tmp_path, name, says):
    with pytest.raises(ForgeError, match=says):
        solid_pads((name,), _parts(tmp_path), {})


def test_a_part_with_no_exposed_pad_says_to_name_the_pad(tmp_path):
    parts = _parts(tmp_path)
    (tmp_path / "QFN.kicad_mod").write_text(QFN.replace("2.4 2.4", "0.6 0.3"))
    with pytest.raises(ForgeError, match='as "U1:1"'):
        solid_pads(("U1",), parts, {})
