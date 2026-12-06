"""The legibility check must catch what it claims to, or a clean result
on a rendered sheet proves nothing."""

import pytest

from kforge.sch.overlap import label_box, outside_frame, overlaps, text_box

HEAD = """(kicad_sch (version 20260306) (generator "kforge") (paper "A4")
(lib_symbols
  (symbol "Device:R"
    (symbol "R_0_1" (rectangle (start -1.016 -2.54) (end 1.016 2.54)))
    (symbol "R_1_1"
      (pin passive line (at 0 3.81 270) (length 1.27)
        (name "" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
      (pin passive line (at 0 -3.81 90) (length 1.27)
        (name "" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27))))))))
"""


def _sheet(tmp_path, body):
    p = tmp_path / "s.kicad_sch"
    p.write_text(HEAD + body + ")")
    return p


def test_two_labels_on_top_of_each_other_are_caught(tmp_path):
    p = _sheet(
        tmp_path,
        '(label "AAAA" (at 50 50 0) (effects (font (size 1.27 1.27))))'
        '(label "BBBB" (at 51 50 0) (effects (font (size 1.27 1.27))))',
    )
    assert overlaps(p) == ["label 'AAAA' overlaps label 'BBBB'"]


def test_labels_on_adjacent_pins_are_fine(tmp_path):
    p = _sheet(
        tmp_path,
        '(label "AAAA" (at 50 50.8 0) (effects (font (size 1.27 1.27))))'
        '(label "BBBB" (at 50 53.34 0) (effects (font (size 1.27 1.27))))',
    )
    assert overlaps(p) == []


def test_a_field_on_a_symbol_body_is_caught(tmp_path):
    p = _sheet(
        tmp_path,
        '(symbol (lib_id "Device:R") (at 100 100 0) (unit 1)'
        ' (property "Reference" "R1" (at 100 100 0) (effects (font (size 1.27 1.27))))'
        ' (property "Value" "10k" (at 110 100 0) (effects (font (size 1.27 1.27)))))',
    )
    assert overlaps(p) == ["body of R1 overlaps Reference 'R1' of R1"]


def test_rotated_symbol_body_turns_with_it(tmp_path):
    # Device:R at 90 degrees is 7.62 mm wide and 2 mm tall, so a field
    # 3 mm above its centre is clear, where it would not be upright.
    p = _sheet(
        tmp_path,
        '(symbol (lib_id "Device:R") (at 100 100 90) (unit 1)'
        ' (property "Reference" "R1" (at 100 97 90) (effects (font (size 1.27 1.27)))))',
    )
    assert overlaps(p) == []


def test_frame_and_title_block(tmp_path):
    p = _sheet(
        tmp_path,
        '(label "EDGE" (at 5 50 0) (effects (font (size 1.27 1.27))))'
        '(label "TITLE" (at 250 190 0) (effects (font (size 1.27 1.27))))'
        '(label "FINE" (at 50 50 0) (effects (font (size 1.27 1.27))))',
    )
    found = outside_frame(p)
    assert found == [
        "label 'EDGE' is outside the frame",
        "label 'TITLE' is on the title block",
    ]


def test_box_shapes():
    b = text_box("AB", 10, 10, 0, 1.27, set())
    assert b.width == pytest.approx(2 * 1.27) and abs(b.x0 + b.x1 - 20) < 1e-9
    up = label_box("label", "AB", 10, 10, 90, 1.27)
    assert up.y1 == 10 and up.y0 < 10 and up.x1 == 10
    g = label_box("global_label", "AB", 10, 10, 180, 1.27)
    assert g.x1 == 10 and g.y0 == 10 - 1.27 and g.y1 == 10 + 1.27
