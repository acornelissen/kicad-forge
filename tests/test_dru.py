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
