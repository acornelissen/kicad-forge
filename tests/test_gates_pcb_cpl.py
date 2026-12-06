from kforge.gates.base import Context
from kforge.gates.pcb_cpl import PcbCpl

GOOD_BOARD = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))
  (footprint "R" (layer "F.Cu") (at 0 0)
    (property "Reference" "R1") (property "Value" "10k")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "MountingHole" (layer "F.Cu") (at 5 5)
    (attr board_only exclude_from_pos_files exclude_from_bom)
    (property "Reference" "H1") (property "Value" "M2")
    (pad "" np_thru_hole circle (at 0 0) (size 2.2 2.2) (drill 2.2))))
"""

LEAKING_BOARD = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))
  (footprint "R" (layer "F.Cu") (at 0 0)
    (property "Reference" "R1") (property "Value" "10k")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "MountingHole" (layer "F.Cu") (at 5 5)
    (attr board_only exclude_from_bom)
    (property "Reference" "H1") (property "Value" "M2")
    (pad "" np_thru_hole circle (at 0 0) (size 2.2 2.2) (drill 2.2))))
"""


def _board(tmp_path, text):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(text)
    return p


def test_na_without_pcb(tmp_path):
    r = PcbCpl().run(Context(repo=tmp_path))
    assert r.status == "na"


def test_correctly_excluded_board_only_part_passes(tmp_path):
    r = PcbCpl().run(Context(repo=tmp_path, pcb=_board(tmp_path, GOOD_BOARD)))
    assert r.status == "pass"


def test_board_only_part_missing_exclude_from_pos_fails(tmp_path):
    r = PcbCpl().run(Context(repo=tmp_path, pcb=_board(tmp_path, LEAKING_BOARD)))
    assert r.status == "fail"
    assert r.findings[0].key == "H1"
    assert "exclude_from_pos_files" in r.findings[0].detail


def test_in_bom_part_never_flagged(tmp_path):
    r = PcbCpl().run(Context(repo=tmp_path, pcb=_board(tmp_path, GOOD_BOARD)))
    assert not any(f.key == "R1" for f in r.findings)


ORDERED_NOT_PLACED = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))
  (footprint "R" (layer "F.Cu") (at 0 0)
    (property "Reference" "R1") (property "Value" "10k")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "R" (layer "F.Cu") (at 5 0) (attr smd exclude_from_pos_files)
    (property "Reference" "R3") (property "Value" "330")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "R" (layer "F.Cu") (at 9 0) (attr smd exclude_from_pos_files dnp)
    (property "Reference" "R4") (property "Value" "330")
    (pad "1" smd rect (at 0 0) (size 1 1))))
"""


def test_a_fitted_part_left_out_of_the_position_file_fails(tmp_path):
    """The other half of the pair: in the BOM, not DNP,
    yet excluded from the position file. The house buys it and nothing
    places it. A DNP part is meant to be out of the position file."""
    pcb = _board(tmp_path, ORDERED_NOT_PLACED)
    r = PcbCpl().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["R3"]
    assert "in the BOM" in r.findings[0].detail


def test_a_part_soldered_by_hand_can_be_accepted_with_a_reason(tmp_path):
    from kforge.gates.overrides import Override

    pcb = _board(tmp_path, ORDERED_NOT_PLACED)
    why = Override(
        gate="PCB-CPL", key="R3", because="hand-soldered after test", date="2026-12-06"
    )
    r = PcbCpl().run(Context(repo=tmp_path, pcb=pcb, overrides=[why]))
    assert r.status == "pass" and [f.key for f in r.accepted] == ["R3"]
