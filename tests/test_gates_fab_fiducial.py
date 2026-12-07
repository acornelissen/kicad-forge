"""FAB-FIDUCIAL: three fiducials on every side that carries assembled SMD parts."""

from kforge import facts
from kforge.gates.base import Context
from kforge.gates.fab_fiducial import FabFiducial
from kforge.gates.overrides import Override


def _fp(ref, lib="Resistor_SMD:R_0603_1608Metric", layer="F.Cu", attr="", pad="smd"):
    attr_s = f"(attr {attr})" if attr else ""
    return (
        f'(footprint "{lib}" (layer "{layer}") (at 10 10 0) {attr_s}'
        f'(property "Reference" "{ref}") (property "Value" "x")'
        f'(pad "1" {pad} rect (at 0 0) (size 0.8 0.9)))'
    )


def _fid(ref, lib="Fiducial:Fiducial_1mm_Mask2mm", layer="F.Cu"):
    return (
        f'(footprint "{lib}" (layer "{layer}") (at 5 5 0) '
        "(attr exclude_from_bom)"
        f'(property "Reference" "{ref}") (property "Value" "Fiducial")'
        '(pad "" smd circle (at 0 0) (size 1 1)))'
    )


def _run(tmp_path, *footprints, toml=None, overrides=()):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        + "\n".join(footprints)
        + ")"
    )
    if toml is not None:
        (tmp_path / "kforge.toml").write_text(toml)
    ctx = Context(repo=tmp_path, pcb=pcb)
    ctx.overrides = list(overrides)
    return FabFiducial().run(ctx)


def _three(layer="F.Cu", prefix="FID"):
    return [_fid(f"{prefix}{i}", layer=layer) for i in (1, 2, 3)]


def test_smd_parts_on_the_front_and_no_fiducials_fails(tmp_path):
    r = _run(tmp_path, _fp("R1"), _fp("R2"))
    assert r.status == "fail"
    (f,) = r.findings
    assert f.key == "fiducials:F"
    assert "2 fitted SMD part(s)" in f.detail
    assert "0 fiducial(s)" in f.detail
    assert "--accept" in f.detail
    assert "front: 2 SMD part(s), 0 fiducial(s)" in r.evidence


def test_three_fiducials_pass(tmp_path):
    r = _run(tmp_path, _fp("R1"), *_three())
    assert r.status == "pass"
    assert r.findings == []
    assert "front: 1 SMD part(s), 3 fiducial(s)" in r.evidence


def test_two_fiducials_is_still_a_finding(tmp_path):
    r = _run(tmp_path, _fp("R1"), _fid("FID1"), _fid("FID2"))
    assert [f.key for f in r.findings] == ["fiducials:F"]
    assert "2 fiducial(s)" in r.findings[0].detail


def test_only_the_side_without_fiducials_fails(tmp_path):
    r = _run(tmp_path, _fp("R1"), _fp("R2", layer="B.Cu"), *_three())
    assert [f.key for f in r.findings] == ["fiducials:B"]


def test_fiducials_count_for_the_side_they_are_on(tmp_path):
    r = _run(tmp_path, _fp("R1"), *_three(layer="B.Cu"))
    assert [f.key for f in r.findings] == ["fiducials:F"]


def test_through_hole_parts_only_is_na(tmp_path):
    r = _run(tmp_path, _fp("J1", lib="Connector:Pin", pad="thru_hole"))
    assert r.status == "na"


def test_a_bare_board_is_na(tmp_path):
    assert _run(tmp_path).status == "na"


def test_no_pcb_is_na(tmp_path):
    assert FabFiducial().run(Context(repo=tmp_path)).status == "na"


def test_a_side_of_dnp_parts_needs_none(tmp_path):
    r = _run(tmp_path, _fp("R1"), _fp("R2", layer="B.Cu", attr="dnp"), *_three())
    assert r.status == "pass"
    assert "back" not in r.evidence


def test_a_side_of_parts_out_of_the_bom_needs_none(tmp_path):
    r = _run(tmp_path, _fp("TP1", attr="exclude_from_bom"))
    assert r.status == "na"


def test_fiducials_are_not_assembled_parts(tmp_path):
    r = _run(tmp_path, *_three())
    assert r.status == "na"


def test_fiducial_found_by_library(tmp_path):
    parts = [_fid(f"X{i}", lib="Fiducial:Anything") for i in (1, 2, 3)]
    assert _run(tmp_path, _fp("R1"), *parts).status == "pass"


def test_fiducial_found_by_footprint_name(tmp_path):
    parts = [_fid(f"X{i}", lib=f"MyLib:Fiducial_{i}") for i in (1, 2, 3)]
    assert _run(tmp_path, _fp("R1"), *parts).status == "pass"


def test_fiducial_found_by_reference(tmp_path):
    parts = [_fid(f"FID{i}", lib="MyLib:Dot") for i in (1, 2, 3)]
    assert _run(tmp_path, _fp("R1"), *parts).status == "pass"


def test_an_ordinary_part_is_not_taken_for_a_fiducial(tmp_path):
    r = _run(tmp_path, _fp("R1"), _fp("R2"), _fp("R3"), _fp("R4"))
    assert r.status == "fail"


def _house(tmp_path, monkeypatch, rails):
    root = tmp_path / "facts"
    (root / "fab").mkdir(parents=True)
    (root / "fab" / "acme.toml").write_text(
        'name = "Acme"\nsource = "https://acme.example"\n'
        'verified_on = "2026-10-09"\n'
        + (f"rail_fiducials = {rails}\n" if rails else "")
    )
    monkeypatch.setattr(facts, "_root", lambda: root)


def test_a_house_that_adds_rail_fiducials_gives_na(tmp_path, monkeypatch):
    _house(tmp_path, monkeypatch, "true")
    r = _run(tmp_path, _fp("R1"), toml='[board]\nfab = "acme"\n')
    assert r.status == "na"
    assert "rail" in r.evidence


def test_a_house_that_does_not_say_still_needs_fiducials(tmp_path, monkeypatch):
    _house(tmp_path, monkeypatch, "")
    r = _run(tmp_path, _fp("R1"), toml='[board]\nfab = "acme"\n')
    assert [f.key for f in r.findings] == ["fiducials:F"]


def test_an_unknown_house_is_carried_on_from(tmp_path):
    r = _run(tmp_path, _fp("R1"), toml='[board]\nfab = "nowhere"\n')
    assert [f.key for f in r.findings] == ["fiducials:F"]


def test_no_shipped_profile_claims_rail_fiducials():
    """A fact needs a source; none has been found for any house."""
    for house in facts.fab_houses():
        assert facts.load_fab_profile(house).rail_fiducials is False


def test_the_finding_can_be_accepted(tmp_path):
    o = Override(
        gate="FAB-FIDUCIAL",
        key="fiducials:F",
        because="assembler panelises with rail fiducials",
        date="2026-10-09",
    )
    r = _run(tmp_path, _fp("R1"), overrides=[o])
    assert r.status == "pass"
    assert [f.key for f in r.accepted] == ["fiducials:F"]
