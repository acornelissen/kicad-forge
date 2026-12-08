from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.sch.netlist import compare, load_netlist_file, read_netlist

FIX = Path(__file__).parent / "fixtures" / "render"


def test_reads_components_sheets_and_raw_net_names():
    nl = load_netlist_file(FIX / "hier.net")
    assert nl.components["U2"].lib == "Amplifier_Operational"
    assert nl.components["R3"].sheet == "/amp/bias/"
    assert nl.sheets() == ["/", "/amp/", "/power/", "/amp/bias/"]
    names = {n.name for n in nl.nets}
    assert "/amp/BIAS" in names and "GND" in names  # the "/" is kept


def test_skidl_netlist_without_pinfunction_reads():
    nl = load_netlist_file(FIX / "skidl_spike.net")
    assert nl.components["J3"].sheet == "/epd_panel1/"
    assert dict(nl.components["C101"].fields)["SKiDL Line"] == "circuit.py:46"


def test_net_naming_kinds():
    nl = read_netlist(
        '(export (nets (net (name "/Net-(D1-K)") (node (ref "D1") (pin "1")))'
        '(net (name "N$3") (node (ref "R1") (pin "1")))'
        '(net (name "unconnected-(U1-NC-Pad5)") (node (ref "U1") (pin "5")))'
        '(net (name "/sub/SDA") (node (ref "U1") (pin "1")))))'
    )
    by = {n.name: n for n in nl.nets}
    assert not by["/Net-(D1-K)"].is_named
    assert not by["N$3"].is_named
    assert by["unconnected-(U1-NC-Pad5)"].is_unconnected
    assert by["/sub/SDA"].is_named and by["/sub/SDA"].leaf == "SDA"


def test_rejects_a_duplicate_ref():
    with pytest.raises(ForgeError, match="twice"):
        read_netlist(
            '(export (components (comp (ref "R1") (libsource (lib "D") (part "R")))'
            '(comp (ref "R1") (libsource (lib "D") (part "R")))))'
        )


def test_compare_reports_a_moved_pin_and_a_renamed_net():
    a = read_netlist(
        '(export (nets (net (name "/A") (node (ref "R1") (pin "1")) '
        '(node (ref "R2") (pin "1"))) (net (name "/Net-(R1-Pad2)") '
        '(node (ref "R1") (pin "2")) (node (ref "R2") (pin "2")))))'
    )
    b = read_netlist(
        '(export (nets (net (name "/B") (node (ref "R1") (pin "1")) '
        '(node (ref "R2") (pin "1"))) (net (name "/whatever") '
        '(node (ref "R1") (pin "2")) (node (ref "R2") (pin "2")))))'
    )
    assert compare(a, b) == ["net /A: came back named /B"]
    c = read_netlist(
        '(export (nets (net (name "/A") (node (ref "R1") (pin "1"))) '
        '(net (name "/Net-(R1-Pad2)") (node (ref "R1") (pin "2")) '
        '(node (ref "R2") (pin "2")) (node (ref "R2") (pin "1")))))'
    )
    problems = compare(a, c)
    assert any("not found together" in p for p in problems)
    assert any("is not a net in the input" in p for p in problems)


# --- where a part sits in the schematic: what a board's footprint points at

SHEET = "11111111-1111-4111-8111-111111111111"
R1, R2A, R2B = (
    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
)


def _hier(tool: str) -> str:
    return f"""(export (version "E")
  (design (source "amp.kicad_sch") (tool "{tool}")
    (sheet (number "1") (name "/") (tstamps "/")
      (title_block (title "amp") (source "amp.kicad_sch")))
    (sheet (number "2") (name "/power/") (tstamps "/{SHEET}/")
      (title_block (title "power") (source "power.kicad_sch"))))
  (components
    (comp (ref "R1") (value "10k")
      (footprint "Resistor_SMD:R_0603_1608Metric")
      (libsource (lib "Device") (part "R"))
      (sheetpath (names "/") (tstamps "/"))
      (tstamps "{R1}"))
    (comp (ref "R2") (value "1k")
      (footprint "Resistor_SMD:R_0603_1608Metric")
      (libsource (lib "Device") (part "R"))
      (sheetpath (names "/power/") (tstamps "/{SHEET}/"))
      (tstamps "{R2A}" "{R2B}")))
  (nets
    (net (code "1") (name "A") (node (ref "R1") (pin "1")) (node (ref "R2") (pin "1")))
    (net (code "2") (name "B") (node (ref "R1") (pin "2")) (node (ref "R2") (pin "2")))))
"""


def test_a_kicad_netlist_says_where_each_part_is_in_the_schematic():
    from kforge.sch.netlist import read_netlist

    parts = read_netlist(_hier("Eeschema 10.0.8")).components
    # KiCad's own form: the sheet symbols down to the part, then the part's
    # symbol. A part of several units goes by its first.
    assert parts["R1"].path == f"/{R1}"
    assert parts["R2"].path == f"/{SHEET}/{R2A}"
    assert (parts["R1"].sheet, parts["R1"].sheet_file) == ("/", "amp.kicad_sch")
    assert (parts["R2"].sheet, parts["R2"].sheet_file) == (
        "/power/",
        "power.kicad_sch",
    )


def test_another_tools_netlist_gives_no_schematic_path():
    """SKiDL writes identifiers of its own. They are not the drawn
    schematic's, and a footprint pointed at them matches no symbol."""
    from kforge.sch.netlist import read_netlist

    parts = read_netlist(_hier("SKiDL (2.3.0)")).components
    assert parts["R1"].path == "" and parts["R2"].path == ""
