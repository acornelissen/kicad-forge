from kforge.kicad import drc_violation_cap


def test_default_cap_is_199():
    assert drc_violation_cap("silk_over_copper") == 199
    assert drc_violation_cap("shorting_items") == 199
    assert drc_violation_cap("via_dangling") == 199


def test_unconnected_items_uses_the_499_extended_cap():
    assert drc_violation_cap("unconnected_items") == 499


def test_clearance_cap_is_unknown_not_499():
    """Retracted 2026-08-16: clearance does not reliably cap at 499 -
    reproduced directly against a real board (505 and 502 reported across
    two different rule thresholds, neither matching a known constant).
    Must return None, not a guessed value."""
    assert drc_violation_cap("clearance") is None
