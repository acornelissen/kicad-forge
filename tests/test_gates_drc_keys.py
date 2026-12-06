"""Override keys for KiCad DRC findings must name the violation, not the
order KiCad happened to list its items in this run."""

import pytest

from kforge.gates.base import Context
from kforge.gates.pcb_drc import PcbDrc
from kforge.gates.pcb_drc_other import PcbDrcOther
from kforge.gates.pcb_parity import PcbParity
from kforge.gates.pcb_silk import PcbSilk

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'


def _keys(tmp_path, monkeypatch, gate, array, vtype, items):
    from kforge.gates import base

    report = {"violations": [], "unconnected_items": [], "schematic_parity": []}
    report[array] = [{"type": vtype, "description": "d", "items": items}]
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = gate.run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    return [f.key for f in r.findings if not f.key.startswith("unverifiable:")]


@pytest.mark.parametrize(
    "gate,array,vtype,a,b",
    [
        (PcbSilk(), "violations", "silk_overlap",
         "Segment of R2 on F.Silkscreen", "Segment of U1 on F.Silkscreen"),
        (PcbDrc(), "violations", "clearance",
         "Pad 1 [/A] of R1 on F.Cu", "Track [/B] on F.Cu"),
        (PcbDrcOther(), "violations", "duplicate_footprints",
         "Footprint R1 on F.Cu", "Footprint R1 on B.Cu"),
        (PcbParity(), "schematic_parity", "footprint_symbol_mismatch",
         "Footprint R1", "Symbol R1"),
    ],
)  # fmt: skip
def test_a_finding_s_key_does_not_depend_on_item_order(
    tmp_path, monkeypatch, gate, array, vtype, a, b
):
    """After a re-sync that moved neither part, DRC listed U1 before R2 and
    the accepted silk_overlap:R2+U1 override stopped matching."""
    first = _keys(tmp_path, monkeypatch, gate, array, vtype,
                  [{"description": a}, {"description": b}])  # fmt: skip
    second = _keys(tmp_path, monkeypatch, gate, array, vtype,
                   [{"description": b}, {"description": a}])  # fmt: skip
    assert first and first == second


# --- no list index in a key

# Violations whose text names no net and no part: the ones that fell back to
# their position in KiCad's list.
ANONYMOUS = [
    (PcbDrc(), "violations", "courtyards_overlap"),
    (PcbSilk(), "violations", "silk_over_copper"),
    (PcbParity(), "schematic_parity", "footprint_symbol_mismatch"),
]


def _run(tmp_path, monkeypatch, gate, array, entries, overrides=()):
    from kforge.gates import base

    report = {"violations": [], "unconnected_items": [], "schematic_parity": []}
    report[array] = entries
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    ctx = Context(
        repo=tmp_path, pcb=tmp_path / "b.kicad_pcb", overrides=list(overrides)
    )
    return gate.run(ctx)


def _entry(vtype, text):
    return {"type": vtype, "description": text, "items": [{"description": text}]}


@pytest.mark.parametrize("gate,array,vtype", ANONYMOUS)
def test_a_key_survives_an_unrelated_violation_arriving_before_it(
    tmp_path, monkeypatch, gate, array, vtype
):
    """A violation naming no net was keyed on its place in KiCad's list. One
    unrelated new violation ahead of it turned courtyards_overlap:0:<digest>
    into :1:<digest>, and the override recorded against it went dead."""
    mine = _entry(vtype, "the one that was accepted")
    alone = _run(tmp_path, monkeypatch, gate, array, [mine])
    (key,) = [f.key for f in alone.findings if not f.key.startswith("unverifiable:")]

    other = _entry(vtype, "something new and unrelated")
    both = _run(tmp_path, monkeypatch, gate, array, [other, mine])
    assert key in [f.key for f in both.findings]
    assert key.count(":") == 1  # the category and the fingerprint, no position


def test_an_override_recorded_under_the_old_indexed_key_still_matches(
    tmp_path, monkeypatch
):
    """Board repos hold overrides written as type:<index>:<digest>. They must
    keep accepting what they accepted, and not be reported as dead."""
    from kforge import gates
    from kforge.gates.overrides import Override

    mine = _entry("silk_over_copper", "the one that was accepted")
    r = _run(tmp_path, monkeypatch, PcbSilk(), "violations", [mine])
    (key,) = [f.key for f in r.findings]
    vtype, digest = key.split(":")
    old = Override(
        gate="PCB-SILK",
        key=f"{vtype}:0:{digest}",
        because="logo",
        date="2026-11-01",
        board="b",
    )
    r = _run(tmp_path, monkeypatch, PcbSilk(), "violations", [mine], overrides=[old])
    assert r.status == "pass" and [f.key for f in r.accepted] == [key]
    assert gates.dead_overrides([old], [r]) == []


def test_an_old_indexed_key_for_a_different_violation_does_not_match(
    tmp_path, monkeypatch
):
    from kforge.gates.overrides import Override

    mine = _entry("silk_over_copper", "the one on the board")
    wrong = Override(
        gate="PCB-SILK",
        key="silk_over_copper:0:deadbeef",
        because="x",
        date="2026-11-01",
    )
    r = _run(tmp_path, monkeypatch, PcbSilk(), "violations", [mine], overrides=[wrong])
    assert r.status == "fail" and r.accepted == []


# --- an accept covers one thing, not a category


def test_a_rule_below_the_houses_floor_is_keyed_with_its_value(tmp_path):
    """Accepting a 0.085 mm track kept a later 0.05 mm one accepted, because
    both were the finding "track_width". The value is now part of the key."""
    import json

    from kforge.gates.fab_dfm import FabDfm
    from kforge.gates.overrides import Override

    def run(text_height, overrides=()):
        (tmp_path / "kforge.toml").write_text('[board]\nfab = "jlcpcb"\n')
        (tmp_path / "b.kicad_pcb").write_text(
            '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal) (2 "B.Cu" signal)))'
        )
        rules = {"min_text_height": text_height, "min_text_thickness": 0.15}
        (tmp_path / "b.kicad_pro").write_text(
            json.dumps({"board": {"design_settings": {"rules": rules}}})
        )
        ctx = Context(
            repo=tmp_path, pcb=tmp_path / "b.kicad_pcb", overrides=list(overrides)
        )
        return FabDfm().run(ctx)

    first = run(0.8)
    keys = [f.key for f in first.findings if f.key.startswith("min_text_height")]
    assert keys == ["min_text_height@0.8"]

    accepted = Override(
        gate="FAB-DFM",
        key="min_text_height@0.8",
        because="logo text",
        date="2026-12-06",
    )
    assert "min_text_height@0.8" in [f.key for f in run(0.8, [accepted]).accepted]
    worse = run(0.5, [accepted])
    assert "min_text_height@0.5" in [f.key for f in worse.findings]
    assert worse.accepted == []
