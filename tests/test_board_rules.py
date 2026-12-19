"""kforge board rules: a board's design rules, raised to its house's floor."""

import json

import pytest

from kforge import ForgeError
from kforge.board.rules import (
    KICAD_DEFAULTS,
    RULE_LIMITS,
    TEXT_RULE_LABEL,
    raise_rules,
    rule_floors,
)
from kforge.cli import main
from kforge.facts import load_fab_profile
from kforge.gates.base import Context
from kforge.gates.fab_dfm import FabDfm
from kforge.gates.pcb_armed import PcbArmed
from kforge.model import Design, Stackup

HOUSES = ["jlcpcb", "pcbway", "nextpcb"]


def _pcb(layers=2, oz=1.0, via="") -> str:
    """A board file with a stackup kforge can read the copper weight from."""
    names = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    names = names[:1] + names[1 : layers - 1] + names[-1:]
    copper = "".join(
        f'(layer "{n}" (type "copper") (thickness {oz * 0.035:g}))' for n in names
    )
    table = "".join(f'({i} "{n}" signal)' for i, n in enumerate(names))
    return (
        f"(kicad_pcb (version 20241229) (layers {table})"
        f' (setup (stackup {copper} (copper_finish "HASL"))) {via})'
    )


def _repo(tmp_path, rules=None, fab="jlcpcb", **board):
    (tmp_path / "b.kicad_pcb").write_text(_pcb(**board))
    if rules is not None:
        (tmp_path / "b.kicad_pro").write_text(
            json.dumps(
                {
                    "board": {"design_settings": {"rules": rules, "defaults": {}}},
                    "meta": {"filename": "b.kicad_pro", "version": 3},
                    "net_settings": {"classes": []},
                },
                indent=2,
            )
            + "\n"
        )
    if fab:
        (tmp_path / "kforge.toml").write_text(f'[board]\nfab = "{fab}"\n')
    return tmp_path / "b.kicad_pcb"


def _rules(tmp_path) -> dict:
    pro = json.loads((tmp_path / "b.kicad_pro").read_text())
    return pro["board"]["design_settings"]["rules"]


ZERO = dict.fromkeys(KICAD_DEFAULTS, 0.0)


def test_every_rule_under_the_floor_is_raised_to_it(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO))
    report = raise_rules(pcb, tmp_path)
    floors = rule_floors(load_fab_profile("jlcpcb"), 2, 1.0)
    # The text floor goes in the .kicad_dru (intended change: it was
    # min_text_thickness, which KiCad 11 holds every silk line to).
    label = {"min_text_thickness": TEXT_RULE_LABEL}
    assert {c.rule: c.floor for c in report.raised} == {
        label.get(rule, rule): floor for rule, (floor, _) in floors.items()
    }
    got = _rules(tmp_path)
    for rule, (floor, _) in floors.items():
        if rule not in label:
            assert got[rule] == floor, rule
    # JLCPCB's 2-layer 1 oz floor, and the connection rule takes the track's.
    assert got["min_clearance"] == 0.1 and got["min_connection"] == 0.1


def test_a_rule_stricter_than_the_house_is_never_loosened(tmp_path):
    strict = {**ZERO, "min_clearance": 0.3, "min_track_width": 0.25}
    pcb = _repo(tmp_path, rules=strict)
    report = raise_rules(pcb, tmp_path)
    got = _rules(tmp_path)
    assert got["min_clearance"] == 0.3 and got["min_track_width"] == 0.25
    assert {"min_clearance", "min_track_width"} <= {c.rule for c in report.kept}
    assert "min_clearance" not in {c.rule for c in report.raised}


def test_a_rule_the_file_does_not_state_is_kicads_default_not_zero(tmp_path):
    """KiCad takes 0.2 mm for a min_track_width the project does not state.
    Writing JLCPCB's 0.1 there would loosen the board's rule."""
    pcb = _repo(tmp_path, rules={})
    raise_rules(pcb, tmp_path)
    got = _rules(tmp_path)
    assert "min_track_width" not in got
    assert got["min_clearance"] == 0.1  # KiCad's own is 0


def test_nothing_else_in_the_project_file_changes(tmp_path):
    pcb = _repo(tmp_path, rules={**ZERO, "min_resolved_spokes": 2, "max_error": 0.005})
    before = json.loads((tmp_path / "b.kicad_pro").read_text())
    raise_rules(pcb, tmp_path)
    after = json.loads((tmp_path / "b.kicad_pro").read_text())
    assert after["net_settings"] == before["net_settings"]
    assert after["meta"] == before["meta"]
    assert after["board"]["design_settings"]["defaults"] == {}
    assert after["board"]["design_settings"]["rules"]["min_resolved_spokes"] == 2
    assert list(after) == list(before)  # in the order KiCad wrote it


def test_a_board_already_at_the_floor_is_not_written(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO))
    raise_rules(pcb, tmp_path)
    pro = tmp_path / "b.kicad_pro"
    text, stamp = pro.read_text(), pro.stat().st_mtime_ns
    report = raise_rules(pcb, tmp_path)
    assert report.raised == [] and not report.written
    assert (pro.read_text(), pro.stat().st_mtime_ns) == (text, stamp)


def test_a_board_with_no_project_file_gets_one_holding_the_rules(tmp_path):
    pcb = _repo(tmp_path)
    report = raise_rules(pcb, tmp_path)
    assert report.written
    got = _rules(tmp_path)
    assert got["min_clearance"] == 0.1 and got["min_connection"] == 0.1


def test_heavier_copper_takes_the_coarser_class(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO), oz=2.0)
    report = raise_rules(pcb, tmp_path)
    light = rule_floors(load_fab_profile("jlcpcb"), 2, 1.0)["min_track_width"][0]
    assert report.oz == pytest.approx(2.0)
    assert _rules(tmp_path)["min_track_width"] > light


def test_the_house_can_be_named_on_the_command_line(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO), fab=None)
    with pytest.raises(ForgeError, match=r"no fab house.*--fab"):
        raise_rules(pcb, tmp_path)
    assert raise_rules(pcb, tmp_path, house="pcbway").house.startswith("PCBWay")


def test_a_board_with_no_copper_weight_is_sent_to_stackup(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal) (2 "B.Cu" signal)))'
    )
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "jlcpcb"\n')
    with pytest.raises(ForgeError, match="kforge board stackup"):
        raise_rules(tmp_path / "b.kicad_pcb", tmp_path)
    assert not (tmp_path / "b.kicad_pro").exists()


def test_a_weight_the_house_publishes_no_class_for_is_refused(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO), oz=9.0)
    with pytest.raises(ForgeError, match="publishes no track and spacing limits"):
        raise_rules(pcb, tmp_path)
    assert _rules(tmp_path) == ZERO


def test_a_dry_run_reports_and_writes_nothing(tmp_path, capsys):
    pcb = _repo(tmp_path, rules=dict(ZERO))
    before = (tmp_path / "b.kicad_pro").read_bytes()
    code = main(
        ["board", "rules", "--pcb", str(pcb), "--repo", str(tmp_path), "--dry-run"]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "min_clearance" in out and "0 -> 0.1 mm" in out
    assert "would raise" in out and "was not changed" in out
    assert (tmp_path / "b.kicad_pro").read_bytes() == before


def test_the_command_says_what_it_raised_and_what_it_kept(tmp_path, capsys):
    pcb = _repo(tmp_path, rules={"min_clearance": 0.0, "min_track_width": 0.25})
    assert main(["board", "rules", "--pcb", str(pcb), "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("JLCPCB")
    assert "2 layers, 1 oz copper:" in out.splitlines()[0]
    assert "min_clearance" in out and "0 -> 0.1 mm" in out
    assert "0.25 kept; the floor is 0.1 mm" in out
    assert "not set (KiCad takes 0.3) kept" in out  # min_through_hole_diameter
    assert "b.kicad_pro" in out.splitlines()[-2]
    assert "kforge gate --stage layout" in out.splitlines()[-1]
    # A second run has nothing to do, and says so.
    assert main(["board", "rules", "--pcb", str(pcb), "--repo", str(tmp_path)]) == 0
    assert "was not changed" in capsys.readouterr().out


# --- the floors are the ones the gates check


def _design(tmp_path, rules, layers, oz):
    names = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    names = names[:1] + names[1 : layers - 1] + names[-1:]
    return Design(
        source=tmp_path / "b.kicad_pcb",
        kind="pcb",
        rules=dict(rules),
        stackup=Stackup(
            copper_layers=names,
            copper_finish="HASL",
            copper_thickness_mm={n: oz * 0.035 for n in names},
            board_thickness_mm=1.6,
        ),
    )


def _rule_findings(tmp_path, house, rules, layers, oz):
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    (tmp_path / "kforge.toml").write_text(f'[board]\nfab = "{house}"\n')
    ctx = Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")
    ctx._pcb_design = _design(tmp_path, rules, layers, oz)
    result = FabDfm().run(ctx)
    return {
        f.key.split("@")[0]
        for f in result.findings
        if f.detail.startswith("design rule")
    }, result


@pytest.mark.parametrize("house", HOUSES)
@pytest.mark.parametrize("layers, oz", [(2, 1.0), (4, 1.0), (2, 2.0)])
def test_fab_dfm_finds_nothing_in_rules_raised_to_the_floor(
    tmp_path, house, layers, oz
):
    """The command and the gate must agree, or the fix a finding names does
    not clear it."""
    try:
        floors = rule_floors(load_fab_profile(house), layers, oz)
    except ForgeError:
        pytest.skip(f"{house} publishes no class for {layers} layers at {oz} oz")
    zero, result = _rule_findings(tmp_path, house, ZERO, layers, oz)
    checked = set(floors) - {"min_connection"}  # PCB-ARMED's, not this gate's
    assert zero == checked
    assert any("kforge board rules" in n for n in result.notes)

    at_floor = {rule: floor for rule, (floor, _) in floors.items()}
    found, result = _rule_findings(tmp_path, house, at_floor, layers, oz)
    assert found == set()
    assert not any("kforge board rules" in n for n in result.notes)

    # And each rule on its own: a step under its floor is that rule's finding.
    for rule in sorted(checked):
        under = {**at_floor, rule: at_floor[rule] - 0.02}
        assert _rule_findings(tmp_path, house, under, layers, oz)[0] == {rule}, rule


def test_pcb_armed_passes_a_board_whose_rules_were_raised(tmp_path):
    pcb = _repo(tmp_path, rules={**ZERO, "min_resolved_spokes": 2})
    ctx = Context(repo=tmp_path, pcb=pcb)
    before = PcbArmed().run(ctx)
    assert before.status == "fail"
    assert any("kforge board rules" in n for n in before.notes)
    raise_rules(pcb, tmp_path)
    after = PcbArmed().run(Context(repo=tmp_path, pcb=pcb))
    assert after.status == "pass" and after.notes == []


def test_every_rule_with_a_floor_has_a_kicad_default():
    assert set(RULE_LIMITS) == set(KICAD_DEFAULTS)


# --- KiCad 11 renamed min_text_thickness


def _kicad11_project(tmp_path, rules):
    """A project as KiCad 11 saves it: design settings at schema 4, where
    min_text_thickness became min_silk_line_width (board_design_settings.cpp,
    migrateSchema3to4) and also bounds every silk line."""
    pcb = _repo(tmp_path, rules={})
    pro = json.loads((tmp_path / "b.kicad_pro").read_text())
    pro["board"]["design_settings"] = {"meta": {"version": 4}, "rules": rules}
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro, indent=2) + "\n")
    return pcb


def test_a_kicad_11_project_s_silk_line_rule_is_read_as_text_thickness(tmp_path):
    from kforge.model.from_pcb import load_project_rules

    _kicad11_project(tmp_path, {"min_silk_line_width": 0.1})
    rules, _ = load_project_rules(tmp_path / "b.kicad_pro")
    assert rules["min_text_thickness"] == 0.1


def test_fab_dfm_holds_a_kicad_11_silk_line_rule_to_the_floor(tmp_path):
    """Read only under its KiCad 10 name, the rule of an 11 project was not
    there, and FAB-DFM skipped it: a 0.1 mm silk minimum passed a 0.15 mm
    house."""
    at_floor = {
        rule: floor
        for rule, (floor, _) in rule_floors(load_fab_profile("jlcpcb"), 2, 1.0).items()
        if rule != "min_text_thickness"
    }
    pcb = _kicad11_project(tmp_path, {**at_floor, "min_silk_line_width": 0.1})
    result = FabDfm().run(Context(repo=tmp_path, pcb=pcb))
    keys = {f.key.split("@")[0] for f in result.findings}
    assert "min_text_thickness" in keys


def _dru(tmp_path) -> str:
    return (tmp_path / "b.kicad_dru").read_text()


def _text_floor(tmp_path, project=None):
    from kforge.model.dru import silk_text_floor

    return silk_text_floor(_dru(tmp_path), project)[0]


# --- the house's floor for silkscreen text is a character floor
#
# Intended change: kforge used to raise min_text_thickness (KiCad 11:
# min_silk_line_width) to the floor. KiCad 11 holds every silk line to that
# rule, and KiCad's own footprints draw silk at 0.12 mm, so the floor now
# goes in a .kicad_dru rule that holds text only, on KiCad 10 and 11 alike.


def test_the_text_floor_goes_in_a_text_only_rule_not_the_project(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO))
    report = raise_rules(pcb, tmp_path)
    assert _text_floor(tmp_path) == 0.15
    assert '(layer "?.Silkscreen")' in _dru(tmp_path)
    assert "A.Type != 'Graphic'" in _dru(tmp_path)
    assert "min_text_thickness" not in _rules(tmp_path)
    assert any(".kicad_dru" in c.rule for c in report.raised)


def test_a_kicad_10_text_minimum_moves_to_the_rule_and_is_never_loosened(tmp_path):
    """On a schema 2 or 3 project min_text_thickness only ever held text;
    KiCad 11 would read it as a minimum for every silk line."""
    pcb = _repo(tmp_path, rules={**ZERO, "min_text_thickness": 0.2})
    report = raise_rules(pcb, tmp_path)
    assert _text_floor(tmp_path) == 0.2
    assert "min_text_thickness" not in _rules(tmp_path)
    assert any("min_text_thickness" in n for n in report.notes)


def test_a_kicad_11_silk_line_minimum_is_left_as_the_project_has_it(tmp_path):
    """min_silk_line_width is a rule for every silk line, which no house
    publishes: kforge neither raises nor lowers it."""
    pcb = _kicad11_project(tmp_path, {"min_silk_line_width": 0.1})
    raise_rules(pcb, tmp_path)
    assert _rules(tmp_path)["min_silk_line_width"] == 0.1
    assert "min_text_thickness" not in _rules(tmp_path)
    assert _text_floor(tmp_path) == 0.15


def test_a_kicad_11_rule_stricter_than_the_house_is_kept(tmp_path):
    """It held text to 0.2 too, and the text rule stands in for it there."""
    pcb = _kicad11_project(tmp_path, {"min_silk_line_width": 0.2})
    report = raise_rules(pcb, tmp_path)
    assert _rules(tmp_path)["min_silk_line_width"] == 0.2
    assert _text_floor(tmp_path) == 0.2
    assert any("min_silk_line_width" in n for n in report.notes)


def test_other_custom_rules_are_kept_and_kforge_s_is_replaced(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO))
    mine = '(rule "mine" (constraint clearance (min 0.3mm)) (condition "A.NetName == \'X\'"))'
    (tmp_path / "b.kicad_dru").write_text(f"(version 1)\n{mine}\n")
    raise_rules(pcb, tmp_path)
    once = _dru(tmp_path)
    assert mine in once and once.count("kforge: silkscreen text") == 1
    # kforge's rule goes first, so a later rule of the person's still wins.
    assert once.index("kforge: silkscreen text") < once.index(mine)
    # Raised again by a stricter house, it is replaced, not added twice.
    (tmp_path / "b.kicad_dru").write_text(once.replace("0.15mm", "0.1mm"))
    raise_rules(pcb, tmp_path)
    again = _dru(tmp_path)
    assert again == once


def test_a_board_whose_text_rule_is_at_the_floor_is_not_rewritten(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO))
    raise_rules(pcb, tmp_path)
    dru = tmp_path / "b.kicad_dru"
    stamp = dru.stat().st_mtime_ns
    report = raise_rules(pcb, tmp_path)
    assert not report.written and dru.stat().st_mtime_ns == stamp


@pytest.mark.kicad
def test_kicad_holds_silk_text_to_the_floor_and_not_silk_lines(tmp_path):
    """KiCad's own DRC, on the KiCad installed: a 0.1 mm text stroke under
    the 0.15 mm floor is a violation, a 0.12 mm silk line (KiCad's own
    footprints draw them) is not."""
    from kforge.kicad import drc_json

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        "(kicad_pcb (version 20241229)"
        ' (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user)'
        ' (25 "Edge.Cuts" user))'
        ' (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035))'
        ' (layer "B.Cu" (type "copper") (thickness 0.035))))'
        " (gr_rect (start 0 0) (end 20 20) (stroke (width 0.05) (type solid))"
        ' (fill no) (layer "Edge.Cuts"))'
        " (gr_line (start 2 2) (end 10 2) (stroke (width 0.12) (type solid))"
        ' (layer "F.SilkS"))'
        ' (gr_text "THIN" (at 10 10 0) (layer "F.SilkS")'
        " (effects (font (size 1.2 1.2) (thickness 0.1)))))"
    )
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "jlcpcb"\n')
    # A KiCad 10 project holding text to the floor, as kforge used to.
    (tmp_path / "b.kicad_pro").write_text(
        json.dumps(
            {
                "board": {
                    "design_settings": {
                        "meta": {"version": 3},
                        "rules": {"min_text_thickness": 0.15},
                    }
                },
                "meta": {"filename": "b.kicad_pro", "version": 3},
            }
        )
    )
    raise_rules(pcb, tmp_path)
    found = [
        v["description"]
        for v in drc_json(pcb)["violations"]
        if v["type"] in ("text_thickness", "line_width")
    ]
    assert len(found) == 1, found
    assert "0.1000 mm" in found[0] or "0.1 mm" in found[0], found


def test_kforge_s_rule_never_loosens_text_a_later_rule_does_not_reach(tmp_path):
    """A rule of the person's that lowers some text does not lower what the
    rest of the text is held to."""
    pcb = _repo(tmp_path, rules={**ZERO, "min_text_thickness": 0.2})
    later = '(rule "thin" (condition "A.Reference == \'U1\'") (constraint text_thickness (min 0.1mm)))'
    (tmp_path / "b.kicad_dru").write_text(f"(version 1)\n{later}\n")
    report = raise_rules(pcb, tmp_path)
    from kforge.model.dru import kforge_text_rule_mm

    assert kforge_text_rule_mm(_dru(tmp_path)) == 0.2
    assert any("'thin'" in n and "0.1 mm" in n for n in report.notes)


def test_kforge_s_rule_edited_by_hand_is_not_overwritten(tmp_path):
    pcb = _repo(tmp_path, rules=dict(ZERO))
    edited = (
        '(version 1)\n(rule "kforge: silkscreen text strokes" (layer "F.Silkscreen")'
        " (condition \"A.Type != 'Graphic'\") (constraint text_thickness (min 0.15mm)))\n"
    )
    (tmp_path / "b.kicad_dru").write_text(edited)
    with pytest.raises(ForgeError, match="rename it"):
        raise_rules(pcb, tmp_path)
    assert _dru(tmp_path) == edited
