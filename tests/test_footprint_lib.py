from kforge.model.footprint_lib import find_footprint_libraries, load_footprint

GOOD_FOOTPRINT = """(footprint "R_0402"
  (version 20240108)
  (generator "pcbnew")
  (layer "F.Cu")
  (fp_line (start -1 -1) (end 1 -1) (stroke (width 0.02) (type default)) (fill none) (layer "F.CrtYd"))
  (model "${KICAD9_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_0402.wrl"
    (offset (xyz 0 0 0))
    (scale (xyz 1 1 1))
    (rotate (xyz 0 0 0))
  )
)"""

NO_MODEL_NO_COURTYARD = """(footprint "LED-0201-ipc"
  (version 20240108)
  (generator "coupon-mono/scripts/land.py")
  (layer "F.Cu")
  (pad "1" smd rect (at -0.3 0) (size 0.3 0.3) (layers "F.Cu"))
)"""

LEGACY_ABS_PATH = """(module easyeda2kicad:LED-SMD (layer F.Cu) (tedit 5DC5F6A4)
  (attr smd)
  (model "/home/user/boards/lib/parts.3dshapes/LED-SMD.wrl"
    (at (xyz 0 0 0))
    (scale (xyz 1 1 1))
    (rotate (xyz 0 0 0))
  )
)"""


def test_load_footprint_good(tmp_path):
    f = tmp_path / "R_0402.kicad_mod"
    f.write_text(GOOD_FOOTPRINT)
    fp = load_footprint(f)
    assert fp.legacy_format is False
    assert fp.has_courtyard is True
    assert fp.model_paths == ("${KICAD9_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_0402.wrl",)


def test_load_footprint_no_model_no_courtyard(tmp_path):
    f = tmp_path / "LED-0201-ipc.kicad_mod"
    f.write_text(NO_MODEL_NO_COURTYARD)
    fp = load_footprint(f)
    assert fp.model_paths == ()
    assert fp.has_courtyard is False


def test_load_footprint_legacy_format_with_absolute_model_path(tmp_path):
    f = tmp_path / "LED-SMD.kicad_mod"
    f.write_text(LEGACY_ABS_PATH)
    fp = load_footprint(f)
    assert fp.legacy_format is True
    assert fp.model_paths == ("/home/user/boards/lib/parts.3dshapes/LED-SMD.wrl",)


def test_find_footprint_libraries_globs_pretty_dirs_and_excludes_backups(tmp_path):
    pretty = tmp_path / "coupon.pretty"
    pretty.mkdir()
    (pretty / "a.kicad_mod").write_text(GOOD_FOOTPRINT)
    bak = tmp_path / "old.pretty-bak"
    bak.mkdir()
    (bak / "b.kicad_mod").write_text(GOOD_FOOTPRINT)

    found = find_footprint_libraries(tmp_path)
    assert found == [pretty / "a.kicad_mod"]


def test_find_footprint_libraries_empty_repo(tmp_path):
    assert find_footprint_libraries(tmp_path) == []
