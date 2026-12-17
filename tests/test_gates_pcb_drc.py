import pytest

from kforge.gates.base import Context
from kforge.gates.pcb_drc import PcbDrc

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'


def _board(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    return tmp_path / "b.kicad_pcb"


def test_na_without_pcb(tmp_path):
    r = PcbDrc().run(Context(repo=tmp_path))
    assert r.status == "na"


def test_passes_a_clean_report(tmp_path, monkeypatch):
    from kforge.gates import base

    monkeypatch.setattr(
        base, "drc_json", lambda pcb: {"violations": [], "unconnected_items": []}
    )
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "pass"


def test_ignores_untracked_violation_types(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "silk_over_copper",
                "description": "irrelevant to this gate",
                "items": [],
            },
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "pass"


def test_flags_a_real_shorting_items_violation(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "shorting_items",
                "description": "Items shorting two nets (nets /A1_CS11 and /A1_CS5)",
                "items": [
                    {"description": "Track [/A1_CS11] on In2.Cu, length 1.6 mm"},
                    {"description": "Via [/A1_CS5] on F.Cu - B.Cu"},
                ],
                "severity": "error",
            }
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    assert len(r.findings) == 1
    key = r.findings[0].key
    assert key.startswith("shorting_items:")
    assert "A1_CS11" in key
    assert "A1_CS5" in key


def test_flags_clearance_and_via_dangling_and_connection_width(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "clearance",
                "description": "Clearance violation (clearance 0.1mm; actual 0.098mm)",
                "items": [{"description": "Pad 2 [/A1_SW6] of D181 on F.Cu"}],
            },
            {
                "type": "via_dangling",
                "description": "Via is not connected or connected on only one layer",
                "items": [{"description": "Via [/B_SW6] on F.Cu - B.Cu"}],
            },
            {
                "type": "connection_width",
                "description": "Copper connection too narrow",
                "items": [{"description": "Pad 2 [/B_GND] of J4 on B.Cu"}],
            },
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    types = {f.key.split(":")[0] for f in r.findings}
    assert types == {"clearance", "via_dangling", "connection_width", "unverifiable"}


def test_flags_a_track_narrower_than_the_board_rule(tmp_path, monkeypatch):
    """ICARUS's 2026-08-23 report said PCB-DRC did not catch a track
    Freerouting had necked below the rule. The mechanism they gave - that
    KiCad only ever reports connection_width - does not reproduce; KiCad
    reports track_width. The conclusion was right anyway, and this is why:
    this gate never tracked that type, so the violation was thrown away
    before anyone looked at it.

    connection_width does not cover it. That fires on min_connection, and a
    board is free to set min_connection slacker than min_track_width - at
    which case, measured against KiCad 10, the only violation raised for a
    0.05mm track under a 0.1mm rule is track_width, and this gate passed."""
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "track_width",
                "description": (
                    "Track width (board setup constraints min width 0.1000 mm; "
                    "actual 0.0500 mm)"
                ),
                "items": [{"description": "Track [/SW1] on F.Cu"}],
            }
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    assert r.findings[0].key.startswith("track_width:")
    assert "0.0500 mm" in r.findings[0].detail


def test_flags_unconnected_items(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [],
        "unconnected_items": [
            {
                "type": "unconnected_items",
                "description": "Missing connection between items",
                "items": [{"description": "Pad 2 [/A2_SW5] of D3163 on F.Cu"}],
            }
        ],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    assert r.findings[0].key.startswith("unconnected_items:")


def _unrouted(*pairs):
    """A DRC report of unrouted connections, each a pair of item texts."""
    return {
        "violations": [],
        "unconnected_items": [
            {
                "type": "unconnected_items",
                "description": "Missing connection between items",
                "items": [{"description": a}, {"description": b}],
            }
            for a, b in pairs
        ],
    }


# KiCad 10.0.8 names a different pair of items for the same unrouted
# connection from one run to the next. Three runs of ICARUS's mono coupon
# gave 68 of them over 45 nets every time, and three different sets of keys.
RUN_1 = _unrouted(
    ("Track [/B_SW8] on In2.Cu, length 1.1 mm", "Pad 2 [/B_SW8] of D7 on F.Cu"),
    ("Via [/B_SW8] on F.Cu - B.Cu", "Pad 1 [/B_SW8] of D9 on F.Cu"),
    ("Pad 2 [/C_CS24] of D3 on F.Cu", "Track [/C_CS24] on F.Cu, length 0.3 mm"),
)
RUN_2 = _unrouted(
    ("Pad 2 [/C_CS24] of D3 on F.Cu", "Track [/C_CS24] on In2.Cu, length 2.0 mm"),
    ("Track [/B_SW8] on F.Cu, length 0.4 mm", "Pad 2 [/B_SW8] of D8 on F.Cu"),
    ("Pad 1 [/B_SW8] of D9 on F.Cu", "Track [/B_SW8] on In1.Cu, length 3.2 mm"),
)


def _drc_of(tmp_path, monkeypatch, report, overrides=()):
    from kforge.gates import base

    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    ctx = Context(repo=tmp_path, pcb=_board(tmp_path), overrides=list(overrides))
    return PcbDrc().run(ctx)


def test_an_unrouted_net_is_one_finding_keyed_on_the_net(tmp_path, monkeypatch):
    r = _drc_of(tmp_path, monkeypatch, RUN_1)
    assert [f.key for f in r.findings] == [
        "unconnected_items:B_SW8",
        "unconnected_items:C_CS24",
    ]
    assert "2 missing connections on B_SW8" in r.findings[0].detail
    assert "1 missing connection on C_CS24" in r.findings[1].detail
    assert "3 unconnected item(s)" in r.evidence


def test_an_unrouted_net_keeps_its_key_from_run_to_run(tmp_path, monkeypatch):
    first = _drc_of(tmp_path, monkeypatch, RUN_1)
    second = _drc_of(tmp_path, monkeypatch, RUN_2)
    assert [f.key for f in first.findings] == [f.key for f in second.findings]


def test_an_accepted_unrouted_net_stays_accepted(tmp_path, monkeypatch):
    from kforge.gates.overrides import Override

    why = [
        Override(gate="PCB-DRC", key=k, because="joined on the mating board", date="2026-12-08")
        for k in ("unconnected_items:B_SW8", "unconnected_items:C_CS24")
    ]  # fmt: skip
    for report in (RUN_1, RUN_2):
        r = _drc_of(tmp_path, monkeypatch, report, overrides=why)
        assert r.status == "pass", r.findings


def test_an_unrouted_connection_that_names_no_net_is_still_reported(
    tmp_path, monkeypatch
):
    report = _unrouted(("Pad 1 of H1 on F.Cu", "Pad 1 of H2 on F.Cu"))
    r = _drc_of(tmp_path, monkeypatch, report)
    assert r.status == "fail" and len(r.findings) == 1
    assert r.findings[0].key.startswith("unconnected_items:")


def test_distinct_violations_same_nets_get_different_keys(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "clearance",
                "description": "Clearance violation A",
                "items": [{"description": "Pad 1 [/NET1] of R1 on F.Cu"}],
            },
            {
                "type": "clearance",
                "description": "Clearance violation B",
                "items": [{"description": "Pad 2 [/NET1] of R1 on F.Cu"}],
            },
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    keys = [f.key for f in r.findings if not f.key.startswith("unverifiable:")]
    assert len(set(keys)) == 2


def test_flags_suspected_truncation_at_the_199_cap(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "shorting_items",
                "description": f"short {i}",
                "items": [{"description": f"Track [/N{i}] on F.Cu"}],
            }
            for i in range(199)
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert any(f.key == "truncated:shorting_items" for f in r.findings)


def test_does_not_flag_truncation_below_the_cap(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "shorting_items",
                "description": f"short {i}",
                "items": [{"description": f"Track [/N{i}] on F.Cu"}],
            }
            for i in range(198)
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert not any(f.key.startswith("truncated:") for f in r.findings)


def test_clearance_is_never_flagged_as_truncated_at_a_guessed_value(
    tmp_path, monkeypatch
):
    """clearance's real cap isn't reliably 199 or 499 (reproduced 2026-08-16
    against a real board: 505 and 502 across two different rule
    thresholds). Landing on either known constant must NOT produce a
    'truncated:clearance' finding - that would assert a specific cap value
    that's known to be wrong."""
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "clearance",
                "description": f"c{i}",
                "items": [{"description": f"Pad 1 [/N{i}] of R1 on F.Cu"}],
            }
            for i in range(199)
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert not any(f.key == "truncated:clearance" for f in r.findings)


def test_clearance_always_gets_an_unverifiable_caveat(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "clearance",
                "description": "one real clearance violation",
                "items": [{"description": "Pad 1 [/N1] of R1 on F.Cu"}],
            }
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert any(f.key == "unverifiable:clearance" for f in r.findings)


def test_no_unverifiable_caveat_when_clearance_is_absent(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "shorting_items",
                "description": "a short",
                "items": [{"description": "Track [/N1] on F.Cu"}],
            }
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert not any(f.key.startswith("unverifiable:") for f in r.findings)


@pytest.mark.icarus_corpus
@pytest.mark.kicad
def test_corpus_icarus_coupon_runs(icarus, tmp_path):
    pcb = icarus / "coupon-mono" / "coupon.kicad_pcb"
    r = PcbDrc().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status in ("pass", "fail")  # actively-developed board; just must complete
    assert r.evidence


def test_a_connection_width_finding_says_where_the_neck_is(tmp_path, monkeypatch):
    """Kicad-cli reports a narrow pour neck with only the
    zone's anchor. The finding gets the neck KiCad's own search finds on
    that net and layer, matched by width."""
    from kforge import board
    from kforge.gates import base
    from kforge.model.necks import Neck

    report = {
        "violations": [
            {
                "type": "connection_width",
                "description": "Copper connection too narrow (board setup "
                "constraints minimum connection width 0.1000 mm; actual "
                "0.0668 mm) (F.Cu)",
                "items": [{"description": "Zone 'plane' [GND] on F.Cu"}],
            }
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    asked = []

    def necks(pcb, wanted):
        asked.extend(wanted)
        return {
            ("GND", "F.Cu"): [
                Neck((82_096_000, 113_288_000), (82_096_000, 113_354_800)),
                Neck((10_000_000, 10_000_000), (10_000_000, 10_080_000)),
            ]
        }

    monkeypatch.setattr(board, "board_necks", necks)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert asked == [("GND", "F.Cu", 0.1)]
    (f,) = [f for f in r.findings if f.key.startswith("connection_width")]
    assert f.detail.endswith("; at (82.096, 113.321) mm")


def test_a_neck_that_cannot_be_located_keeps_kicad_s_words(tmp_path, monkeypatch):
    from kforge import ForgeError, board
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "connection_width",
                "description": "Copper connection too narrow (board setup "
                "constraints minimum connection width 0.1000 mm; actual "
                "0.0668 mm) (F.Cu)",
                "items": [{"description": "Zone 'plane' [GND] on F.Cu"}],
            }
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)

    def no_pcbnew(pcb, wanted):
        raise ForgeError("KiCad's bundled Python not found")

    monkeypatch.setattr(board, "board_necks", no_pcbnew)
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    (f,) = [f for f in r.findings if f.key.startswith("connection_width")]
    assert r.status == "fail" and f.detail.endswith("(F.Cu)")


def _slivers(n):
    return [
        {"type": "copper_sliver", "description": "Copper sliver (F.Cu)", "items": []}
        for _ in range(n)
    ]


def test_a_copper_sliver_says_where_kicad_s_own_test_finds_it(tmp_path, monkeypatch):
    """KiCad gives a sliver no position; dyad.ink's was hunted down by hand
    and recorded beside the wrong pad (2026-10-06)."""
    import kforge.board
    from kforge.gates import base

    report = {"violations": _slivers(2), "unconnected_items": []}
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    monkeypatch.setattr(
        kforge.board,
        "board_slivers",
        lambda pcb, layers: {"F.Cu": [(1.0, 2.0), (3.0, 4.0)]},
    )
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert sorted(f.at for f in r.findings) == [((1.0, 2.0),), ((3.0, 4.0),)]


def test_a_sliver_count_that_does_not_match_places_none(tmp_path, monkeypatch):
    import kforge.board
    from kforge.gates import base

    report = {"violations": _slivers(2), "unconnected_items": []}
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    monkeypatch.setattr(
        kforge.board, "board_slivers", lambda pcb, layers: {"F.Cu": [(1.0, 2.0)]}
    )
    r = PcbDrc().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert [f.at for f in r.findings] == [(), ()]
