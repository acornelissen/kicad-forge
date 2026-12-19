"""Reading a .kicad_dru's clearance rules."""

import pytest

from kforge import ForgeError
from kforge.model.dru import Item, read_rules

TRACK = Item("Track", "SIG", "Default")


def _pad(net="GND", ref="U3", netclass="Default"):
    return Item("Pad", net, netclass, ref)


def _rule(condition, mm="0.3mm", layer=""):
    return read_rules(
        f'(version 1)\n(rule "r" {layer}(constraint clearance (min {mm}))'
        f' (condition "{condition}"))'
    )


def test_only_clearance_rules_are_read():
    rules = read_rules(
        '(version 1)\n(rule "a" (constraint hole_clearance (min 0.28mm))'
        " (condition \"A.Pad_Type == 'Through-hole'\"))"
    )
    assert not rules


def test_a_rule_matches_either_way_round():
    rules = _rule("A.Type == 'Pad' && B.NetName == 'SIG'")
    assert rules.clearance(TRACK, _pad(), "F.Cu") == 0.3
    assert rules.clearance(_pad(), TRACK, "F.Cu") == 0.3


def test_the_last_matching_rule_wins():
    rules = read_rules(
        '(version 1)\n(rule "wide" (constraint clearance (min 0.5mm)))'
        '\n(rule "near U3" (constraint clearance (min 0.1mm))'
        " (condition \"A.memberOfFootprint('U*')\"))"
    )
    assert rules.clearance(TRACK, _pad(), "F.Cu") == 0.1
    assert rules.clearance(TRACK, _pad(ref="R1"), "F.Cu") == 0.5


@pytest.mark.parametrize(
    ("condition", "matches"),
    [
        ("A.NetClass == 'rf'", True),  # case is ignored, as KiCad does
        ("A.NetClass == 'RF' || B.NetClass == 'RF'", True),
        ("!(A.Type == 'Zone') && A.NetName != 'GND'", True),
        ("A.Reference == 'U3' && B.Reference == 'U3'", False),
        ("(A.NetName == 'S*') && (B.NetName == 'G?D')", True),
    ],
)
def test_the_conditions_it_reads(condition, matches):
    pad = _pad(netclass="RF")
    assert (_rule(condition).clearance(TRACK, pad, "F.Cu") is not None) == matches


def test_a_layer_clause_limits_the_rule():
    rules = _rule("A.NetName == 'SIG'", layer="(layer outer) ")
    assert rules.clearance(TRACK, _pad(), "F.Cu") == 0.3
    assert rules.clearance(TRACK, _pad(), "In1.Cu") is None


def test_mils_are_read_as_mils():
    assert _rule("A.NetName == 'SIG'", mm="10mil").clearance(
        TRACK, _pad(), "F.Cu"
    ) == pytest.approx(0.254)


@pytest.mark.parametrize(
    "condition",
    [
        "A.insideArea('X')",
        "A.Pad_Type == 'SMD'",
        "A.NetName > 'x'",
        "A.memberOfFootprint('${C}')",
    ],
)
def test_a_condition_it_cannot_read_is_refused_by_name(condition):
    with pytest.raises(ForgeError, match="rule 'r': kforge cannot read"):
        _rule(condition)


# --- the floor a board's silkscreen text strokes are held to

KFORGE_TEXT = (
    '(rule "kforge: silkscreen text strokes" (layer "?.Silkscreen")'
    " (condition \"A.Type != 'Graphic'\") (constraint text_thickness (min 0.15mm)))"
)


def _floor(rules: str, project=0.08):
    from kforge.model.dru import silk_text_floor

    return silk_text_floor(f"(version 1)\n{rules}", project)


def test_without_custom_rules_the_project_rule_holds_text():
    assert _floor("") == (0.08, None)
    assert _floor("", project=None) == (None, None)


def test_kforge_s_rule_holds_text_in_place_of_the_project_rule():
    """KiCad tries a custom rule before the board setup one, so the
    project's minimum no longer reaches silkscreen text."""
    assert _floor(KFORGE_TEXT, project=0.05) == (
        0.15,
        "kforge: silkscreen text strokes",
    )


def test_a_later_rule_can_hold_some_text_to_less():
    later = '(rule "thin" (constraint line_width (min 0.1mm)) (condition "A.Reference == \'U1\'"))'
    assert _floor(KFORGE_TEXT + "\n" + later) == (0.1, "thin")


def test_an_earlier_rule_is_overridden_by_kforge_s():
    earlier = '(rule "thin" (constraint text_thickness (min 0.1mm)))'
    assert _floor(earlier + "\n" + KFORGE_TEXT)[0] == 0.15


def test_a_text_rule_without_a_minimum_or_ignored_holds_nothing():
    no_min = '(rule "max only" (constraint text_thickness (max 1mm)))'
    ignored = '(rule "off" (severity ignore) (constraint text_thickness (min 0.2mm)))'
    assert _floor(KFORGE_TEXT + no_min)[0] == 0
    assert _floor(KFORGE_TEXT + ignored)[0] == 0


def test_a_rule_on_another_layer_is_not_silkscreen_text():
    copper = '(rule "cu" (layer "F.Cu") (constraint text_thickness (min 0.1mm)))'
    assert _floor(KFORGE_TEXT + copper)[0] == 0.15


def test_kforge_s_rule_edited_to_hold_less_text_no_longer_stands_alone():
    """Narrowed, the rule leaves some text to the project's minimum."""
    edited = KFORGE_TEXT.replace("A.Type != 'Graphic'", "A.Reference == 'U1'")
    assert _floor(edited, project=0.08)[0] == 0.08
