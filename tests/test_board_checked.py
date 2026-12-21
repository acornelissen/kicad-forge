"""The check after stitch and fanout holds what they added to the board as
KiCad checks it.

KiCad's DRC names a different item of one finding from run to run: on
ICARUS rev A, a connection_width finding named a pad and a track in some
runs and the pad and a via stitch had joined in others, so the via's
track was taken out in some runs and kept in others. Which items it names
must not decide what comes out: a neck is kforge's own (kforge.board.
connection_width), and DRC's report only has to agree with it. These tests
fake the DRC and kforge's necks and need no KiCad.

Changed behaviour (2nf.38): a neck's finding used to take out every group
within 3 mm of any item it named, a reach tuned on two boards; now it goes
by where kforge finds the neck.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import pytest

import kforge.board
import kforge.kicad
from kforge import ForgeError
from kforge.board import connection_width as cw

# A group stitch added: a 0.25 mm track ending at (34.15, 51.40) mm.
_GROUP = {
    "label": "C40:2",
    "net": "GND",
    "via": None,
    "track": [35_000_000, 51_820_000, 34_150_000, 51_400_000],
    "layer": "B.Cu",
    "half": 125_000,
}

# kforge's neck at the group's end, 0.0668 mm across.
_NECK = cw.BoardNeck("GND", "B.Cu", (34_100_000, 51_300_000), (34_166_800, 51_300_000))


def _finding(*spots, kind="connection_width", net="GND") -> dict:
    return {
        "type": kind,
        "description": "Copper connection too narrow (board setup constraints "
        "minimum connection width 0.0900 mm; actual 0.0668 mm) (B.Cu)",
        "items": [
            {"description": f"Pad 1 [{net}] of J2 on B.Cu", "pos": {"x": x, "y": y}}
            for x, y in spots
        ],
    }


# Two runs' report of the one neck: a pad 4 mm off and a zone, or the pad
# and the group's own end.
_FAR_ITEMS = _finding((30.15, 51.40), (20.0, 54.0))
_ON_THE_GROUP = _finding((30.15, 51.40), (34.15, 51.40))


def _check(monkeypatch, tmp_path, after: list[dict], necks_after, necks_before=()):
    """_checked with one DRC run before and one after, and kforge's necks
    before and after; the groups it took out, and the report."""
    removed: list = []
    monkeypatch.setattr(
        kforge.board, "_remove", lambda pcb, groups, **k: removed.extend(groups)
    )
    runs = [[], after]
    monkeypatch.setattr(
        kforge.kicad,
        "drc_json",
        lambda pcb, **k: {"violations": runs.pop(0), "unconnected_items": []},
    )
    found: list[Iterable[Any]] = [necks_before, necks_after]

    def necks(pcb, nets):
        listed = list(found.pop(0))
        return cw.Found(listed, set(listed))

    monkeypatch.setattr(cw, "necks", necks)
    monkeypatch.setattr(cw, "zone_nets", lambda pcb: {"GND"})
    monkeypatch.setattr(cw, "fill_reach", lambda pcb: 300_000)
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    monkeypatch.setattr(
        "kforge.board.copper._Board",
        lambda p: type("B", (), {"aliases": {"B.Cu": "B.Cu"}})(),
    )
    before = kforge.board._before(pcb, {"GND"})
    pcb.write_text("(kicad_pcb changed)")
    result = {"vias": 0, "tracks": 1, "unplaced": [], "added": [dict(_GROUP)]}
    report = kforge.board._checked(pcb, result, before)
    return report, removed


@pytest.mark.parametrize("finding", [_FAR_ITEMS, _ON_THE_GROUP])
def test_a_neck_takes_out_the_same_groups_whichever_items_drc_names(
    monkeypatch, tmp_path, finding
):
    """The group at kforge's new neck goes, whether DRC's report named it
    or a pad 4 mm off and a zone; on main the far version kept it."""
    report, removed = _check(monkeypatch, tmp_path, [finding], [_NECK])
    assert removed == [_GROUP]
    assert report.unplaced == ["C40:2 (DRC)"] and report.tracks == 0


def test_a_neck_far_from_every_group_takes_none_out(monkeypatch, tmp_path):
    far = cw.BoardNeck("GND", "B.Cu", (5_000_000, 5_000_000), (5_066_800, 5_000_000))
    report, removed = _check(monkeypatch, tmp_path, [_FAR_ITEMS], [far])
    assert removed == [] and report.unplaced == []


def test_a_neck_on_the_board_before_takes_none_out(monkeypatch, tmp_path):
    report, removed = _check(
        monkeypatch, tmp_path, [_ON_THE_GROUP], [_NECK], necks_before=[_NECK]
    )
    assert removed == [] and report.unplaced == []


def test_a_neck_drc_reports_and_kforge_does_not_find_refuses(monkeypatch, tmp_path):
    """kforge decides on its own necks only while KiCad's report agrees:
    a neck it cannot account for puts the board back and refuses."""
    with pytest.raises(ForgeError, match="neck kforge does not find"):
        _check(monkeypatch, tmp_path, [_ON_THE_GROUP], [])
    assert (tmp_path / "b.kicad_pcb").read_text() == "(kicad_pcb)"


def test_a_spacing_finding_takes_out_the_group_it_names_only(monkeypatch, tmp_path):
    """A clearance finding names the two items it is about, the same every
    run: the group named goes; a group 0.5 mm from what it names stays."""
    named = _finding((34.15, 51.40), (34.0, 51.0), kind="clearance")
    report, removed = _check(monkeypatch, tmp_path, [named], [])
    assert removed == [_GROUP]
    beside = _finding((34.15, 51.90), (34.0, 52.5), kind="clearance")
    report, removed = _check(monkeypatch, tmp_path, [beside], [])
    assert removed == [] and report.unplaced == []
