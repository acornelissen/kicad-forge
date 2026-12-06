import pytest

from kforge import ForgeError
from kforge.sch.symbols import SymbolLibraries, parse_sym_lib_args
from kforge.sexpr import dump

LIB = """(kicad_symbol_lib
	(version 20251024)
	(symbol "BASE"
		(property "Reference" "U" (at 0 5 0))
		(property "Value" "BASE" (at 0 -5 0))
		(symbol "BASE_0_1"
			(rectangle (start -2.54 2.54) (end 2.54 -2.54))
		)
		(symbol "BASE_1_1"
			(pin input line (at -5.08 0 0) (length 2.54)
				(name "IN" (effects (font (size 1.27 1.27))))
				(number "1" (effects (font (size 1.27 1.27)))))
			(pin power_in line (at 0 5.08 270) (length 2.54) (hide yes)
				(name "VCC" (effects (font (size 1.27 1.27))))
				(number "8" (effects (font (size 1.27 1.27)))))
		)
		(symbol "BASE_2_1"
			(pin output line (at 5.08 0 180) (length 2.54)
				(name "OUT" (effects (font (size 1.27 1.27))))
				(number "2" (effects (font (size 1.27 1.27)))))
		)
		(symbol "BASE_1_2"
			(pin output line (at 9 9 180) (length 2.54)
				(name "DEMORGAN" (effects (font (size 1.27 1.27))))
				(number "3" (effects (font (size 1.27 1.27)))))
		)
	)
	(symbol "CHILD"
		(extends "BASE")
		(property "Value" "CHILD" (at 0 -5 0))
		(property "LCSC" "C1" (at 0 0 0))
	)
)
"""


@pytest.fixture
def libs(tmp_path):
    p = tmp_path / "Mine.kicad_sym"
    p.write_text(LIB)
    return SymbolLibraries(extra={"Mine": p}, system=tmp_path / "nowhere")


def test_embedded_parent_is_prefixed_and_sub_units_are_bare(libs):
    s = libs.get("Mine", "BASE")
    assert s.node.atom() == "Mine:BASE"
    assert [u.atom() for u in s.node.all("symbol")] == [
        "BASE_0_1",
        "BASE_1_1",
        "BASE_2_1",
        "BASE_1_2",
    ]


def test_extends_is_flattened_under_the_childs_name(libs):
    s = libs.get("Mine", "CHILD")
    assert s.node.atom() == "Mine:CHILD"
    assert s.node.first("extends") is None
    assert s.node.first("symbol").atom() == "CHILD_0_1"
    props = s.node.properties()
    assert props["Value"] == "CHILD"  # the child's own
    assert props["Reference"] == "U"  # inherited
    assert props["LCSC"] == "C1"  # only the child has it
    assert {p.number for p in s.pins} == {"1", "2", "8"}
    assert '(symbol "Mine:CHILD"' in dump(s.node)


def test_units_pins_and_body(libs):
    s = libs.get("Mine", "BASE")
    assert s.units == 2
    assert [p.number for p in s.unit_pins(1)] == ["1", "8"]
    assert [p.number for p in s.unit_pins(2)] == ["2"]
    vcc = next(p for p in s.pins if p.number == "8")
    assert vcc.hidden and vcc.etype == "power_in" and vcc.angle == 270
    body = s.body(1)
    assert (body.x0, body.y0, body.x1, body.y1) == (-5.08, -2.54, 2.54, 5.08)


def test_de_morgan_alternate_is_ignored(libs):
    assert "3" not in {p.number for p in libs.get("Mine", "BASE").pins}


def test_missing_library_names_the_flag(libs):
    with pytest.raises(ForgeError, match="--sym-lib Nope=PATH"):
        libs.get("Nope", "X")


def test_skidl_no_lib_names_the_symbol_dir(libs):
    # SKiDL writes NO_LIB when it could not open the library a part named,
    # most often because KICAD<n>_SYMBOL_DIR is unset: say so, not
    # "pass --sym-lib NO_LIB=PATH", which no library answers.
    with pytest.raises(ForgeError, match="SYMBOL_DIR") as e:
        libs.get("NO_LIB", "PWR_FLAG")
    assert "PWR_FLAG" in str(e.value)
    assert "--sym-lib NO_LIB" not in str(e.value)


def test_missing_symbol(libs):
    with pytest.raises(ForgeError, match="not found in library"):
        libs.get("Mine", "NOPE")


def test_sym_lib_args():
    assert parse_sym_lib_args(["A=/x/a.kicad_sym"])["A"].name == "a.kicad_sym"
    with pytest.raises(ForgeError):
        parse_sym_lib_args(["nope"])


@pytest.mark.kicad
def test_system_library_derived_and_power_symbols():
    libs = SymbolLibraries()
    d = libs.get("Diode", "MBR0530")
    assert d.node.properties()["Value"] == "MBR0530"
    assert {p.number for p in d.pins} == {"1", "2"}
    assert libs.get("power", "GND").is_power
    assert not libs.get("Device", "R").is_power
    assert libs.get("Amplifier_Operational", "LM358").units == 3
