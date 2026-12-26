"""A two-pad polarised part fits at 0 and at 180 alike once its pads are
centred, so pairing EasyEDA's pads with KiCad's by number measured a
reversed LED with a 0.009 mm residual. These tests hold verify-rotation to
pairing by polarity role where both symbols name it, and to refusing a
pairing whose lands disagree.

The replies in tests/fixtures/easyeda are EasyEDA's own for two 2835 LEDs,
from the JLCEDA/EasyEDA Official Library, trimmed to the symbol's pins and
the footprint's pads:

- C440448 (TOGIALED TJ-S2835UG2W8TLC2G-A5): pad 1 is the small pad and its
  symbol pin is "+", pad 2 the large one and "-". The large pad is the
  cathode, as on KiCad's LED_PLCC_2835, whose pad 1 is K.
- C49435764 (HONGLITRONIC HL-AS-2835D15FC...): pad 1 is the large pad and
  "A", pad 2 the small one and "K". The large pad is the anode, so no angle
  puts it on LED_PLCC_2835 the right way round.
"""

from pathlib import Path

from kforge.cli.rotation_verify import run_verify_rotation
from kforge.facts import load_nonpolar, load_rotations, resolve_placement
from kforge.gates.base import Context
from kforge.gates.fab_rot import FabRot
from kforge.model.from_pcb import load_pcb
from kforge.model.rotation_match import fact_pads, land_size_conflict, pair_pads
from kforge.source.easyeda import component_footprint
from tests.typing_helpers import must

FIXTURES = Path(__file__).parent / "fixtures" / "easyeda"

# KiCad's LED_SMD:LED_PLCC_2835 as a board holds it: pad 1 (K) 2.2 x 2.2 on
# the left, pad 2 (A) 1.25 x 2.2 on the right. KiCad's LED symbol names pin
# 1 K and pin 2 A, and a board file keeps that name on the pad.
LED_PCB = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))
  (footprint "LED_SMD:LED_PLCC_2835" (layer "F.Cu") (at 10 10 0)
    (property "Reference" "D1") (property "Value" "LED")
    (property "LCSC" "{lcsc}")
    (pad "1" smd rect (at -0.9 0) (size 2.2 2.2) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 1 "Net-(D1-K)"){k})
    (pad "2" smd rect (at 1.375 0) (size 1.25 2.2) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 2 "VLED"){a})))
"""
NAMED = {"k": ' (pinfunction "K") (pintype "passive")',
         "a": ' (pinfunction "A") (pintype "passive")'}  # fmt: skip
UNNAMED = {"k": "", "a": ""}


def _board(tmp_path, lcsc, names=NAMED):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(LED_PCB.format(lcsc=lcsc, **names))
    return load_pcb(p)


def _reply(lcsc):
    text = (FIXTURES / f"{lcsc}.json").read_text()
    return lambda url: text


def test_board_pads_keep_their_symbol_pin_names(tmp_path):
    part = _board(tmp_path, "C440448").parts["D1"]
    assert {land.number: land.pin_function for land in part.lands} == {
        "1": "K",
        "2": "A",
    }


def test_easyeda_reply_gives_pad_sizes_and_pin_names():
    fp = component_footprint("C440448", fetch=_reply("C440448"))
    sizes = {n: (round(sx, 3), round(sy, 3)) for n, sx, sy in fp.sizes}
    assert sizes == {"1": (1.5, 2.2), "2": (2.2, 2.2)}
    assert dict(fp.pin_names) == {"1": "+", "2": "-"}


def test_reversed_led_is_measured_by_role(tmp_path):
    """C440448's shipped fact said 180, which puts EasyEDA's anode (pad 1)
    on KiCad's cathode pad. Paired by role, the LED measures 0."""
    design = _board(tmp_path, "C440448")
    result = run_verify_rotation(
        design, "D1", fetch=_reply("C440448"), existing_rotation=180
    )
    assert result.match.correction_deg == 0
    assert result.paired_by == "polarity role"
    assert result.agrees is False
    assert result.match.residual_mm is not None and result.match.residual_mm < 0.02
    ox, oy = result.origin
    assert abs(ox - 0.2375) < 1e-4 and abs(oy) < 1e-6


def test_led_whose_large_pad_is_the_anode_does_not_fit(tmp_path):
    """C49435764's large pad is its anode, LED_PLCC_2835's its cathode. By
    role the centres fit at 0, but each pad lands on one of the other size:
    the footprint does not fit the part, and there is no angle to give."""
    design = _board(tmp_path, "C49435764")
    result = run_verify_rotation(
        design, "D1", fetch=_reply("C49435764"), existing_rotation=180
    )
    assert result.match.correction_deg is None
    assert "does not fit the part" in result.match.note
    assert result.agrees is None


def test_without_pin_names_pads_pair_by_number_and_sizes_still_count(tmp_path):
    """No names on the board: pairing falls back to pad numbers. C440448 by
    number puts EasyEDA's small pad 1 on KiCad's large pad 1, so the lands
    disagree and the 180 that number pairing fits is refused."""
    design = _board(tmp_path, "C440448", names=UNNAMED)
    result = run_verify_rotation(design, "D1", fetch=_reply("C440448"))
    assert result.paired_by == "pad number"
    assert result.match.correction_deg is None
    assert "does not fit the part" in result.match.note


def test_number_pairing_still_measures_when_lands_agree(tmp_path):
    """Without names nothing tells C49435764's anode from its cathode, and
    by number its lands agree with KiCad's: the fallback measures as it
    always has."""
    design = _board(tmp_path, "C49435764", names=UNNAMED)
    result = run_verify_rotation(design, "D1", fetch=_reply("C49435764"))
    assert result.paired_by == "pad number"
    assert result.match.correction_deg == 180


def test_pair_pads_by_role_swaps_numbers():
    pairing = pair_pads({"1": "K", "2": "A"}, {"1": "+", "2": "-"})
    assert pairing.refusal is None
    assert pairing.by_role
    assert pairing.renames == {"1": "2", "2": "1"}


def test_pair_pads_needs_names_on_both_sides():
    pairing = pair_pads({"1": "K", "2": "A"}, {"1": "IN", "2": "OUT"})
    assert not pairing.by_role
    assert pairing.renames == {}
    assert pairing.refusal is None


def test_pair_pads_refuses_when_a_number_has_opposite_roles():
    # Two anodes on KiCad's side, so no one pad per role; and pin 2 is the
    # anode on one side and the cathode on the other.
    pairing = pair_pads({"1": "A", "2": "A", "3": "K"}, {"2": "K", "3": "A"})
    assert pairing.refusal is not None


def test_size_check_refuses_lands_of_opposite_sizes():
    kicad = {"1": (2.2, 2.2), "2": (1.25, 2.2)}
    assert land_size_conflict(kicad, {"1": (2.2, 2.2), "2": (1.5, 2.2)}, 0) is None
    assert land_size_conflict(kicad, {"1": (1.5, 2.2), "2": (2.2, 2.2)}, 0)


def test_size_check_turns_easyeda_pads_by_the_correction():
    kicad = {"1": (3.0, 1.0), "2": (3.0, 1.0)}
    across = {"1": (1.0, 3.0), "2": (1.0, 3.0)}
    assert land_size_conflict(kicad, across, 90) is None
    assert land_size_conflict(kicad, across, 0)


def test_shipped_togia_2835_facts_put_the_anode_on_the_anode():
    rotations = load_rotations()
    for lcsc in ("C440448", "C440449"):
        assert must(rotations.on(lcsc, "LED_SMD:LED_PLCC_2835")).rotation == 0


def test_fab_rot_fails_a_part_recorded_incompatible_with_its_footprint(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(LED_PCB.format(lcsc="C49435764", **NAMED))
    r = FabRot().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "fail"
    d1 = next(f for f in r.findings if f.key == "D1")
    assert "does not fit" in d1.detail
    assert "anode" in d1.detail

    part = load_pcb(p).parts["D1"]
    fact = load_rotations().on(part.lcsc, part.footprint)
    placed = resolve_placement(part.footprint, fact, load_nonpolar(), fact_pads(part))
    assert placed.status == "incompatible"


def test_c_is_the_cathode_beside_an_anode_and_nothing_alone():
    # EasyEDA names C908233's pins C and A.
    assert pair_pads({"1": "K", "2": "A"}, {"1": "C", "2": "A"}).by_role
    # A lone C may be a collector: no roles there, so pads pair by number.
    alone = pair_pads({"1": "K", "2": "A"}, {"1": "B", "2": "C", "3": "E"})
    assert not alone.by_role


def test_size_check_passes_lands_drawn_a_little_differently():
    """C82046 on KiCad's D_SOD-123: 0.90 x 1.20 mm pads there, 1.20 x 0.95
    mm on EasyEDA's footprint. The part fits either; not a disagreement."""
    kicad = {"1": (0.9, 1.2), "2": (0.9, 1.2)}
    easyeda = {"1": (1.2, 0.95), "2": (1.2, 0.95)}
    assert land_size_conflict(kicad, easyeda, 0) is None


def test_board_fab_refuses_a_part_recorded_incompatible(tmp_path):
    import pytest

    from kforge import ForgeError
    from kforge.board.fab import cpl_rows

    design = _board(tmp_path, "C49435764")
    with pytest.raises(ForgeError, match="do not fit their footprints"):
        cpl_rows(design, tmp_path)


def test_an_incompatible_fact_is_written_without_an_angle_and_read_back(tmp_path):
    from kforge.facts import RotationFact, render_rotation_toml

    fact = RotationFact(
        lcsc="C1",
        rotation=0,
        measured_by="test",
        residual_mm=0.01,
        verified_on="2026-12-26",
        footprint="LED_SMD:LED_PLCC_2835",
        incompatible="large pad is the anode (datasheet p2)",
    )
    text = render_rotation_toml(fact)
    assert "rotation =" not in text
    d = tmp_path / "kforge.facts" / "rotations"
    d.mkdir(parents=True)
    (d / "C1__LED_PLCC_2835.toml").write_text(text)
    back = load_rotations(tmp_path).on("C1", "LED_SMD:LED_PLCC_2835")
    assert back is not None and back.incompatible == fact.incompatible


def _record(tmp_path, monkeypatch, lcsc, reply, names=NAMED):
    """Run `kforge facts verify-rotation D1 --record` on LED_PCB with EasyEDA's
    reply given; returns (exit code, facts dir of the repo)."""
    from kforge.cli import main
    from kforge.source import easyeda

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(LED_PCB.format(lcsc=lcsc, **names))
    (tmp_path / "kforge.toml").write_text("")
    monkeypatch.setattr(easyeda, "_curl_fetch", reply)
    rc = main(
        ["facts", "verify-rotation", "D1", "--pcb", str(pcb), "--record"]
        + ["--repo", str(tmp_path)]
    )
    return rc, tmp_path / "kforge.facts" / "rotations"


def test_record_writes_an_incompatible_fact_when_the_lands_disagree(
    tmp_path, monkeypatch, capsys
):
    rc, facts_dir = _record(
        tmp_path, monkeypatch, "C49435764", _reply("C49435764"), NAMED
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "recorded as incompatible" in out
    assert [f.name for f in facts_dir.iterdir()] == ["C49435764__LED_PLCC_2835.toml"]
    text = (facts_dir / "C49435764__LED_PLCC_2835.toml").read_text()
    assert "rotation =" not in text

    fact = must(load_rotations(tmp_path).on("C49435764", "LED_SMD:LED_PLCC_2835"))
    shipped = must(load_rotations().on("C49435764", "LED_SMD:LED_PLCC_2835"))
    assert fact.incompatible and fact.footprint == shipped.footprint
    assert fact.pads == shipped.pads
    assert abs(fact.residual_mm - shipped.residual_mm) < 0.02
    # The measured sizes and pin names are in the reason.
    for seen in ("2.30 x 2.35 mm, pin 'A'", "1.20 x 2.35 mm, pin 'K'", "pin 'K'"):
        assert seen in fact.incompatible
    assert "lands disagree" in fact.incompatible


def test_a_recorded_incompatible_fact_fails_fab_rot_with_its_reason(
    tmp_path, monkeypatch
):
    _record(tmp_path, monkeypatch, "C49435764", _reply("C49435764"))
    r = FabRot().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    d1 = next(f for f in r.findings if f.key == "D1")
    assert "does not fit" in d1.detail and "lands disagree" in d1.detail


def test_record_notes_the_fact_it_replaces(tmp_path, monkeypatch):
    from kforge.facts import write_rotation_fact

    (tmp_path / "kforge.toml").write_text("")
    write_rotation_fact(
        lcsc="C49435764",
        rotation=180,
        measured_by="by hand",
        residual_mm=0.01,
        footprint="LED_SMD:LED_PLCC_2835",
        repo=tmp_path,
    )
    _record(tmp_path, monkeypatch, "C49435764", _reply("C49435764"))
    fact = must(load_rotations(tmp_path).on("C49435764", "LED_SMD:LED_PLCC_2835"))
    assert fact.incompatible and fact.contradicts == "previous fact: 180"


def test_record_writes_an_incompatible_fact_when_roles_cannot_be_fitted(
    tmp_path, monkeypatch, capsys
):
    # Pad 1 is the anode on EasyEDA's symbol and the cathode on KiCad's, and
    # EasyEDA's pad 3 is also an anode: no pad pairs with one pad by role.
    text = (FIXTURES / "C49435764.json").read_text()
    names = {"k": ' (pinfunction "A") (pintype "passive")',
             "a": ' (pinfunction "A") (pintype "passive")'}  # fmt: skip
    rc, _ = _record(tmp_path, monkeypatch, "C49435764", lambda u: text, names)
    assert rc == 0, capsys.readouterr().out
    fact = must(load_rotations(tmp_path).on("C49435764", "LED_SMD:LED_PLCC_2835"))
    assert fact.incompatible and "cannot pair the pads" in fact.incompatible


def test_record_writes_nothing_for_a_poor_fit(tmp_path, monkeypatch, capsys):
    import json

    pads = [f"PAD~RECT~{x / 0.254}~{y / 0.254}~1~1~1~i~{n}~i" for n, x, y in
            (("1", 0, 0), ("2", 1.1, 6.0))]  # fmt: skip
    reply = json.dumps(
        {
            "success": True,
            "result": {"packageDetail": {"dataStr": {"shape": pads}}},
        }
    )
    rc, facts_dir = _record(tmp_path, monkeypatch, "C440448", lambda u: reply, UNNAMED)
    out = capsys.readouterr().out
    assert rc == 2
    assert "INCONCLUSIVE" in out and "does not fit" not in out
    assert "recorded as incompatible" not in out
    assert not facts_dir.exists() or not list(facts_dir.iterdir())
