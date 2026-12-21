"""The check after stitch and fanout holds what they added to KiCad's DRC.

KiCad's DRC names a different item of one finding from run to run: on
ICARUS rev A, a connection_width finding named a pad and a track in some
runs and the pad and a via stitch had joined in others, so the via's
track was taken out in some runs and kept in others. Which item it names
must not decide what comes out. These tests fake the DRC and need no
KiCad.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import kforge.board
import kforge.kicad

# A group stitch added: a track ending at (34.15, 51.40) mm.
_GROUP = {
    "label": "C40:2",
    "via": None,
    "track": [35_000_000, 51_820_000, 34_150_000, 51_400_000],
}


def _finding(*spots) -> dict:
    return {
        "type": "connection_width",
        "items": [{"description": "x", "pos": {"x": x, "y": y}} for x, y in spots],
    }


_ON_PAD_AND_TRACK = _finding((34.29, 52.36), (34.37, 50.55))  # misses the group
_ON_PAD_AND_VIA = _finding((34.29, 52.36), (34.15, 51.40))  # on the group's end


def _check(monkeypatch, after: list[dict], before: list[dict] = ()):
    """_checked with one DRC run before and one after; the groups it took
    out, and the report."""
    removed: list = []
    monkeypatch.setattr(
        kforge.board, "_remove", lambda pcb, groups, **k: removed.extend(groups)
    )
    runs = [list(before), after]
    monkeypatch.setattr(
        kforge.kicad,
        "drc_json",
        lambda pcb, **k: {"violations": runs.pop(0), "unconnected_items": []},
    )
    pcb = Path("b.kicad_pcb")
    spots = kforge.board._checked_spots(pcb)
    result = {"vias": 0, "tracks": 1, "unplaced": [], "added": [dict(_GROUP)]}
    report = kforge.board._checked(pcb, result, spots)
    return report, removed


@pytest.mark.parametrize("finding", [_ON_PAD_AND_TRACK, _ON_PAD_AND_VIA])
def test_a_finding_takes_out_the_same_groups_whichever_item_drc_names(
    monkeypatch, finding
):
    """Every group within reach of any item of a new finding goes, so the
    two versions of rev A's finding take out the same group."""
    report, removed = _check(monkeypatch, [finding])
    assert removed == [_GROUP]
    assert report.unplaced == ["C40:2 (DRC)"] and report.tracks == 0


def test_a_finding_far_from_every_group_takes_none_out(monkeypatch):
    far = _finding((5.0, 5.0), (5.5, 5.0))
    report, removed = _check(monkeypatch, [far])
    assert removed == [] and report.unplaced == []


def test_a_finding_on_the_board_before_takes_none_out(monkeypatch):
    report, removed = _check(monkeypatch, [_ON_PAD_AND_VIA], [_ON_PAD_AND_VIA])
    assert removed == [] and report.unplaced == []
