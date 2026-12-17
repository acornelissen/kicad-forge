from pathlib import Path

import pytest

from kforge.sch.read import load_sch, to_design

FIX = Path(__file__).parent / "fixtures" / "lib_symbols"


def test_load_good_fixture():
    doc = load_sch(FIX / "good.kicad_sch")
    names = {ls.name for ls in doc.lib_symbols}
    assert "phantomlib:ICARUS_TESTPART" in names
    lib = next(ls for ls in doc.lib_symbols if ls.name == "phantomlib:ICARUS_TESTPART")
    assert lib.sub_units == ("ICARUS_TESTPART_0_1", "ICARUS_TESTPART_1_1")


def test_symbols_carry_properties():
    doc = load_sch(FIX / "good.kicad_sch")
    u99 = next(s for s in doc.symbols if s.ref == "U99")
    assert u99.lib_id == "phantomlib:ICARUS_TESTPART"
    assert u99.properties["Value"] == "ICARUS_TESTPART"


def test_bad_fixture_still_parses():
    # kforge must be able to READ a broken schematic to diagnose it -
    # only kicad-cli refuses it.
    doc = load_sch(FIX / "bad_prefixed_subunits.kicad_sch")
    lib = doc.lib_symbols[-1]
    assert any(":" in s for s in lib.sub_units)


def test_to_design_skips_power_symbols(tmp_path):
    sch = tmp_path / "p.kicad_sch"
    sch.write_text(
        '(kicad_sch (version "20260306") (lib_symbols)'
        ' (symbol (lib_id "power:GND") (property "Reference" "#PWR01"))'
        ' (symbol (lib_id "Device:R") (property "Reference" "R1")'
        '  (property "Value" "10k") (property "LCSC" "C25804")))'
    )
    d = to_design(load_sch(sch))
    assert set(d.parts) == {"R1"}
    assert d.parts["R1"].lcsc == "C25804" and d.kind == "sch"


@pytest.mark.corpus
def test_corpus_t45_loads(t45):
    doc = load_sch(t45 / "EnlargerTimerv6.0.kicad_sch")
    d = to_design(doc)
    assert len(d.parts) > 40  # the T45 has ~84 components
    assert any(p.lcsc for p in d.parts.values())


def _sym(ref, value, paths):
    """A resistor; `paths` gives (sheet path, reference) for each instance."""
    inst = "".join(f'(path "{p}" (reference "{r}") (unit 1))' for p, r in paths)
    return (
        f'(symbol (lib_id "Device:R") (uuid "u-{ref}")'
        f' (property "Reference" "{ref}") (property "Value" "{value}")'
        f' (instances (project "p" {inst})))'
    )


def _sheet(uuid, file):
    return (
        f'(sheet (uuid "{uuid}") (property "Sheetname" "{uuid}")'
        f' (property "Sheetfile" "{file}"))'
    )


def test_a_sheet_placed_twice_gives_each_placement_its_own_parts(tmp_path):
    """Two channels drawn once: KiCad keeps each placement's references in
    the symbol's instances, and the Reference property holds only one."""
    from kforge.sch.read import load_hierarchy

    (tmp_path / "root.kicad_sch").write_text(
        '(kicad_sch (version 20250114) (uuid "ROOT")'
        + _sym("R9", "1k", [("/ROOT", "R9")])
        + _sheet("A", "ch.kicad_sch")
        + _sheet("B", "ch.kicad_sch")
        + ")"
    )
    (tmp_path / "ch.kicad_sch").write_text(
        '(kicad_sch (version 20250114) (uuid "CH")'
        + _sym("R1", "10k", [("/ROOT/A", "R1"), ("/ROOT/B", "R101")])
        + ")"
    )
    parts = to_design(load_hierarchy(tmp_path / "root.kicad_sch")).parts
    assert sorted(parts) == ["R1", "R101", "R9"]
    assert parts["R101"].value == "10k"


def test_a_symbol_without_instances_keeps_its_reference_property(tmp_path):
    from kforge.sch.read import load_hierarchy

    (tmp_path / "root.kicad_sch").write_text(
        '(kicad_sch (version 20250114) (uuid "ROOT")'
        ' (symbol (lib_id "Device:R") (property "Reference" "R3")'
        ' (property "Value" "1k")))'
    )
    assert sorted(to_design(load_hierarchy(tmp_path / "root.kicad_sch")).parts) == [
        "R3"
    ]
