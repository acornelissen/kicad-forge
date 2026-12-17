import pytest

from kforge.gates.base import Context
from kforge.gates.fp_klc import FpKlc
from kforge.gates.sym_klc import SymKlc

GOOD_SYMBOL_LIB = """(kicad_symbol_lib
  (version 20211014)
  (generator kicad)
  (symbol "R_0402"
    (property "Reference" "R" (id 0) (at 0 0 0))
    (property "Value" "R_0402" (id 1) (at 0 0 0))
    (property "Footprint" "myproj:R_0402" (id 2) (at 0 0 0))
    (property "Datasheet" "~" (id 3) (at 0 0 0))
    (fp_filters "R_0402*")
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

GOOD_FOOTPRINT = """(footprint "R_0402"
  (version 20240108)
  (layer "F.Cu")
  (fp_line (start -1 -1) (end 1 -1) (stroke (width 0.02) (type default)) (fill none) (layer "F.CrtYd"))
  (model "${KICAD9_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_0402.wrl"
    (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0))
  )
)"""

NO_MODEL_NO_COURTYARD = """(footprint "LED-0201-ipc"
  (version 20240108)
  (layer "F.Cu")
  (pad "1" smd rect (at -0.3 0) (size 0.3 0.3) (layers "F.Cu"))
)"""

LEGACY_ABS_PATH = """(module easyeda2kicad:LED-SMD (layer F.Cu) (tedit 5DC5F6A4)
  (attr smd)
  (model "/home/user/boards/lib/parts.3dshapes/LED-SMD.wrl"
    (at (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0))
  )
)"""


def test_sym_klc_na_without_symbol_libraries(tmp_path):
    r = SymKlc().run(Context(repo=tmp_path))
    assert r.status == "na"


def test_sym_klc_passes_a_well_formed_library(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "good.kicad_sym").write_text(GOOD_SYMBOL_LIB)
    r = SymKlc().run(Context(repo=tmp_path))
    assert r.status == "pass"


def test_sym_klc_flags_missing_footprint_filters(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "icarus.kicad_sym").write_text(MISSING_FILTERS_LIB)
    r = SymKlc().run(Context(repo=tmp_path))
    assert r.status == "fail"
    assert any(f.key.endswith(":filters") for f in r.findings)


def test_sym_klc_flags_missing_required_fields(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "bad.kicad_sym").write_text(MISSING_FIELDS_LIB)
    r = SymKlc().run(Context(repo=tmp_path))
    assert r.status == "fail"
    fields_finding = next(f for f in r.findings if f.key.endswith(":fields"))
    assert "Value" in fields_finding.detail
    assert "Footprint" in fields_finding.detail
    assert "Datasheet" in fields_finding.detail
    assert "Reference" not in fields_finding.detail


def test_fp_klc_na_without_footprint_libraries(tmp_path):
    r = FpKlc().run(Context(repo=tmp_path))
    assert r.status == "na"


def test_fp_klc_passes_a_well_formed_footprint(tmp_path):
    pretty = tmp_path / "proj.pretty"
    pretty.mkdir()
    (pretty / "R_0402.kicad_mod").write_text(GOOD_FOOTPRINT)
    r = FpKlc().run(Context(repo=tmp_path))
    assert r.status == "pass"


def test_fp_klc_flags_missing_model_and_courtyard(tmp_path):
    pretty = tmp_path / "coupon.pretty"
    pretty.mkdir()
    (pretty / "LED-0201-ipc.kicad_mod").write_text(NO_MODEL_NO_COURTYARD)
    r = FpKlc().run(Context(repo=tmp_path))
    assert r.status == "fail"
    keys = {f.key for f in r.findings}
    assert any(k.endswith(":model") for k in keys)
    assert any(k.endswith(":courtyard") for k in keys)


def test_fp_klc_flags_legacy_format_and_absolute_model_path(tmp_path):
    pretty = tmp_path / "old.pretty"
    pretty.mkdir()
    (pretty / "LED-SMD.kicad_mod").write_text(LEGACY_ABS_PATH)
    r = FpKlc().run(Context(repo=tmp_path))
    assert r.status == "fail"
    keys = {f.key for f in r.findings}
    assert any(k.endswith(":legacy") for k in keys)
    assert any(k.endswith(":model-path") for k in keys)


@pytest.mark.icarus_corpus
def test_sym_klc_against_real_icarus_library(icarus):
    """Characterisation, not synthetic. Until 2026-10-03 the corpus's only
    symbol library was an easyeda2kicad cache with no footprint filters and
    every pin unspecified, and this test asserted the gate failed on it. That
    cache is gone; ICARUS's Rev A library had its pins set with `kforge lib
    pins` and a filter added to every symbol, so the gate now passes on the
    real thing - the outcome the gate exists to produce."""
    r = SymKlc().run(Context(repo=icarus))
    assert r.status == "pass", [f.key for f in r.findings]


@pytest.mark.icarus_corpus
def test_fp_klc_against_real_icarus_libraries(icarus):
    """Characterisation against real footprints. Originally (2026-08-16,
    before the ICARUS agent acted on this gate's own findings)
    lib/icarus.pretty had legacy-format footprints with an absolute local
    filesystem path baked into their 3D model reference - both fixed since
    (kicad-cli fp upgrade + rewritten to a repo-relative path), so this
    gate did its job and those two checks no longer fire here. What
    remains true: coupon-mono/coupon.pretty's generated footprints still
    carry no 3D model at all (accepted via override with a named trigger
    to revisit, per the field report - not fixed, deliberately deferred)."""
    r = FpKlc().run(Context(repo=icarus))
    assert r.status == "fail"
    keys = {f.key for f in r.findings}
    assert not any(k.endswith(":legacy") for k in keys)
    assert not any(k.endswith(":model-path") for k in keys)
    assert any(k.endswith(":model") for k in keys)


def _crystal(courtyard):
    """A 3225 crystal: four 1.4 x 1.2 pads at (+/-1.1, +/-0.8), and the
    courtyard rectangle given."""
    x0, y0, x1, y1 = courtyard
    pads = "".join(
        f'  (pad "{n}" smd rect (at {x} {y}) (size 1.4 1.2) (layers "F.Cu" "F.Paste" "F.Mask"))\n'
        for n, (x, y) in enumerate(
            ((-1.1, 0.8), (1.1, 0.8), (1.1, -0.8), (-1.1, -0.8)), 1
        )
    )
    return (
        '(footprint "OSC-SMD_4P"\n  (version 20240108)\n  (layer "F.Cu")\n'
        f"  (fp_rect (start {x0} {y0}) (end {x1} {y1}) (stroke (width 0.05) (type default))"
        ' (fill none) (layer "F.CrtYd"))\n'
        + pads
        + '  (model "${KIPRJMOD}/x.wrl")\n)\n'
    )


def test_fp_klc_flags_pads_outside_their_own_courtyard(tmp_path):
    """Imported footprints drew the courtyard round the body and left the
    pads outside it. KiCad's courtyard DRC cannot see a pad its own
    courtyard misses, and kforge board place packed a crystal's pads onto
    an MCU's that way (KLC F5.3: the courtyard encloses the pads)."""
    pretty = tmp_path / "lib.pretty"
    pretty.mkdir()
    (pretty / "OSC-SMD_4P.kicad_mod").write_text(_crystal((-1.6, -1.25, 1.6, 1.25)))
    r = FpKlc().run(Context(repo=tmp_path))
    (f,) = [f for f in r.findings if f.key.endswith(":pads-outside-courtyard")]
    assert f.key == "OSC-SMD_4P.kicad_mod:pads-outside-courtyard"
    assert "1, 2, 3, 4" in f.detail and "0.2" in f.detail


def test_fp_klc_passes_pads_inside_their_courtyard(tmp_path):
    pretty = tmp_path / "lib.pretty"
    pretty.mkdir()
    (pretty / "OSC-SMD_4P.kicad_mod").write_text(_crystal((-2.05, -1.65, 2.05, 1.65)))
    r = FpKlc().run(Context(repo=tmp_path))
    assert not [f for f in r.findings if f.key.endswith(":pads-outside-courtyard")]


def test_fp_klc_flags_a_pad_a_notched_courtyard_cuts_through(tmp_path):
    """EasyEDA's FH34SRJ-24S (C324726) notched its courtyard round the
    body and ran the notch's edge through pads: every pad sits inside the
    courtyard's bounding box, and kforge lib courtyard rewrites it. The gate
    tests each pad against the outline too, as the fixer does."""
    # An L-shaped courtyard: the top-right quarter is cut out, through pad 3
    # at (1.1, -0.8), which spans x 0.4..1.8 and y -1.4..-0.2.
    notch = (
        "(fp_poly (pts (xy -2.05 -1.65) (xy 1.0 -1.65) (xy 1.0 0) (xy 2.05 0)"
        " (xy 2.05 1.65) (xy -2.05 1.65)) (stroke (width 0.05) (type default))"
        ' (fill none) (layer "F.CrtYd"))'
    )
    text = _crystal((-2.05, -1.65, 2.05, 1.65))
    text = (
        text[: text.index("  (fp_rect")]
        + "  "
        + notch
        + "\n"
        + text[text.index("  (pad") :]
    )
    pretty = tmp_path / "lib.pretty"
    pretty.mkdir()
    (pretty / "OSC-SMD_4P.kicad_mod").write_text(text)
    r = FpKlc().run(Context(repo=tmp_path))
    (f,) = [f for f in r.findings if f.key.endswith(":pads-outside-courtyard")]
    assert "pad(s) 3 " in f.detail
