from kforge.sch.library import find_symbol_libraries, load_symbol_library

GOOD_SYMBOL_LIB = """(kicad_symbol_lib
  (version 20211014)
  (generator kicad)
  (symbol "R_0402"
    (property "Reference" "R" (id 0) (at 0 0 0))
    (property "Value" "R_0402" (id 1) (at 0 0 0))
    (property "Footprint" "myproj:R_0402" (id 2) (at 0 0 0))
    (property "Datasheet" "~" (id 3) (at 0 0 0))
    (fp_filters "R_0402*")
    (symbol "R_0402_0_1"
      (rectangle (start -1 -1) (end 1 1))
    )
  )
)"""

MISSING_FILTERS_LIB = """(kicad_symbol_lib
  (version 20211014)
  (generator easyeda2kicad)
  (symbol "FC-B1010RGBT-HG"
    (property "Reference" "LED" (id 0) (at 0 0 0))
    (property "Value" "FC-B1010RGBT-HG" (id 1) (at 0 0 0))
    (property "Footprint" "icarus:LED-ARRAY" (id 2) (at 0 0 0))
    (property "Datasheet" "https://lcsc.com/x" (id 3) (at 0 0 0))
    (symbol "FC-B1010RGBT-HG_0_1"
      (circle (center 0 0) (radius 1))
    )
  )
)"""

MISSING_FIELDS_LIB = """(kicad_symbol_lib
  (version 20211014)
  (generator kicad)
  (symbol "U1"
    (property "Reference" "U" (id 0) (at 0 0 0))
    (property "Value" "" (id 1) (at 0 0 0))
    (fp_filters "U*")
  )
)"""


def test_load_symbol_library_good(tmp_path):
    f = tmp_path / "good.kicad_sym"
    f.write_text(GOOD_SYMBOL_LIB)
    lib = load_symbol_library(f)
    assert len(lib.symbols) == 1
    sym = lib.symbols[0]
    assert sym.name == "R_0402"
    assert sym.has_fp_filters is True
    assert sym.properties["Reference"] == "R"


def test_load_symbol_library_sub_units_not_counted_as_top_level(tmp_path):
    f = tmp_path / "good.kicad_sym"
    f.write_text(GOOD_SYMBOL_LIB)
    lib = load_symbol_library(f)
    names = [s.name for s in lib.symbols]
    assert "R_0402_0_1" not in names


def test_load_symbol_library_missing_filters(tmp_path):
    f = tmp_path / "icarus.kicad_sym"
    f.write_text(MISSING_FILTERS_LIB)
    lib = load_symbol_library(f)
    assert lib.symbols[0].has_fp_filters is False


def test_find_symbol_libraries_globs_and_excludes_backups(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "a.kicad_sym").write_text(GOOD_SYMBOL_LIB)
    history = tmp_path / ".history"
    history.mkdir()
    (history / "old.kicad_sym").write_text(GOOD_SYMBOL_LIB)

    found = find_symbol_libraries(tmp_path)
    assert found == [tmp_path / "lib" / "a.kicad_sym"]


def test_find_symbol_libraries_empty_repo(tmp_path):
    assert find_symbol_libraries(tmp_path) == []


def test_footprint_filters_as_kicad_writes_them_count(tmp_path):
    """KiCad 6 onwards stores footprint filters as a `ki_fp_filters`
    property, and KiCad 10's own Device library does exactly that. Only the
    bare `(fp_filters ...)` node was recognised, so every correctly made
    symbol failed SYM-KLC."""
    f = tmp_path / "kicad10.kicad_sym"
    f.write_text(
        '(kicad_symbol_lib (version 20251024) (generator "kicad_symbol_editor")'
        ' (symbol "R" (property "Reference" "R") (property "Value" "R")'
        ' (property "ki_fp_filters" "R_*")))'
    )
    assert load_symbol_library(f).symbols[0].has_fp_filters is True


def test_an_empty_ki_fp_filters_property_is_no_filter(tmp_path):
    f = tmp_path / "empty.kicad_sym"
    f.write_text(
        '(kicad_symbol_lib (version 20251024) (generator "x")'
        ' (symbol "R" (property "Reference" "R") (property "ki_fp_filters" "")))'
    )
    assert load_symbol_library(f).symbols[0].has_fp_filters is False
