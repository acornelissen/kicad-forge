import tomllib

import pytest

from kforge import ForgeError
from kforge.gates.overrides import load_overrides, record_override


def test_roundtrip(tmp_path):
    assert load_overrides(tmp_path) == []
    o = record_override(
        tmp_path, "FAB-LAND", "R7", "measured against datasheet rev C, fig 8"
    )
    assert (tmp_path / "kforge.overrides.toml").exists()
    loaded = load_overrides(tmp_path)
    assert loaded == [o]
    assert loaded[0].because.startswith("measured")
    assert loaded[0].date  # dated, always


def test_append_preserves_existing(tmp_path):
    record_override(tmp_path, "A", "x", "one")
    record_override(tmp_path, "B", "y", "two")
    assert [o.gate for o in load_overrides(tmp_path)] == ["A", "B"]


def test_hostile_because_round_trips(tmp_path):
    """A because string with a backslash and an embedded double-quote must
    survive record_override() -> load_overrides() unmangled, and the file
    written must be valid TOML the whole way through (tomllib.loads must
    not raise)."""
    hostile = 'measured per C:\\datasheets\\rev C fig 8, says "270 deg"'
    record_override(tmp_path, "FAB-ROT", "C205990", hostile)
    f = tmp_path / "kforge.overrides.toml"
    # The file itself must parse as valid TOML, independent of our own
    # loader, so a hand-rolled escaper bug can't hide behind a lenient
    # load_overrides() implementation.
    tomllib.loads(f.read_text())
    loaded = load_overrides(tmp_path)
    assert loaded[0].because == hostile


def test_because_with_newline_is_rejected(tmp_path):
    with pytest.raises(ForgeError):
        record_override(tmp_path, "FAB-ROT", "C205990", "line one\nline two")


def test_an_override_scoped_to_a_board_only_applies_there(tmp_path):
    """One repo can hold several boards. dyad.ink's hinge flex had to accept
    FAB-DFM board_thickness (0.11 mm is not a rigid JLCPCB thickness); left
    repo-wide, that entry would also have silenced a wrong thickness on the
    rigid boards. An entry recorded for a board applies to that board only;
    an entry with no board applies everywhere, as before."""
    from kforge.gates.overrides import for_board

    record_override(tmp_path, "FAB-DFM", "board_thickness", "flex", board="hinge-flex")
    record_override(tmp_path, "PCB-DRC", "old", "repo-wide")
    loaded = load_overrides(tmp_path)
    assert [o.board for o in loaded] == ["hinge-flex", ""]
    assert [o.key for o in for_board(loaded, "hinge-flex")] == [
        "board_thickness",
        "old",
    ]
    assert [o.key for o in for_board(loaded, "main")] == ["old"]


def _result(gate, status, accepted=(), evidence="checked"):
    from kforge.gates.base import CheckResult, Finding

    return CheckResult(
        gate_id=gate,
        status=status,
        origin="test",
        evidence=evidence,
        accepted=[Finding(key=k, detail="") for k in accepted],
    )


def _o(gate, key, board="main"):
    from kforge.gates.overrides import Override

    return Override(gate=gate, key=key, because="why", date="2026-10-01", board=board)


def test_an_override_that_matched_nothing_is_dead():
    """Four overrides sat in one repo matching no violation on any board,
    found only by hand while re-keying."""
    from kforge.gates import dead_overrides

    live, dead = _o("PCB-DRC", "a"), _o("PCB-DRC", "b")
    results = [_result("PCB-DRC", "pass", accepted=["a"])]
    assert dead_overrides([live, dead], results) == [dead]


def test_only_gates_that_ran_can_prove_an_override_dead():
    """A gate that was NA, raised, or is not in this stage looked at
    nothing, so its overrides say nothing about the board."""
    from kforge.gates import RAISED, dead_overrides

    overrides = [_o("PCB-SILK", "x"), _o("FAB-LAND", "y"), _o("SRC-LIVE", "z")]
    results = [
        _result("PCB-SILK", "na"),
        _result("FAB-LAND", "fail", evidence=RAISED),
    ]
    assert dead_overrides(overrides, results) == []


def test_a_repo_wide_override_is_never_called_dead():
    """It may be live on a board this run did not gate."""
    from kforge.gates import dead_overrides

    results = [_result("PCB-DRC", "pass")]
    assert dead_overrides([_o("PCB-DRC", "a", board="")], results) == []
