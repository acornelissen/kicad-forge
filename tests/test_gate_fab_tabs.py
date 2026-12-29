"""FAB-TABS: a snap-off tab is as wide as the fab house needs it.

dyad.ink Rev B's rails and ICARUS's coupon panel were held by 3 mm tabs
where JLCPCB asks for 5 mm, and no gate looked.

The panel here is a 40 x 30 board, a 2 mm routed gap on its right from
x = 40 to 42 and a 5 mm rail past it, joined by one tab centred on
(41, 15).
"""

import math
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.facts import load_fab_profile
from kforge.gates import all_gates
from kforge.gates.base import Context
from kforge.gates.fab_tabs import FabTabs
from kforge.gates.overrides import Override
from kforge.model import Design, EdgeArc, EdgeSegment, Land, Part


def _turn(x, y, degrees):
    a = math.radians(degrees)
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def _loop(points, turn=0.0):
    pts = [_turn(x, y, turn) for x, y in points]
    return tuple(
        EdgeSegment(*a, *b) for a, b in zip(pts, pts[1:] + pts[:1], strict=True)
    )


def _panel(width=5.0, turn=0.0):
    """Board, gap and rail, with a tab `width` wide."""
    up, down = 15 - width / 2, 15 + width / 2
    return _loop(
        [(0, 0), (40, 0), (40, up), (42, up), (42, 0), (47, 0), (47, 30), (42, 30),
         (42, down), (40, down), (40, 30), (0, 30)],
        turn,
    )  # fmt: skip


def _holes(x=40.1, y=15.0, n=5, pitch=0.8, drill=0.5, turn=0.0, kind="np_thru_hole"):
    """A column of holes centred on (x, y), one part to a hole."""
    out = {}
    for i in range(n):
        at = _turn(x, y + (i - (n - 1) / 2) * pitch, turn)
        ref = f"MB{len(out) + 1}@{x:g},{y:g}"
        land = Land("", 0, 0, drill, drill, "circle", pad_type=kind, drill_mm=drill)
        out[ref] = Part(ref=ref, x_mm=at[0], y_mm=at[1], rotation_deg=0, side="F",
                        lands=(land,))  # fmt: skip
    return out


def _run(tmp_path, edges, parts=None, arcs=(), fab="jlcpcb", overrides=()):
    if fab:
        (tmp_path / "kforge.toml").write_text(f'[board]\nfab = "{fab}"\n')
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    ctx = Context(repo=tmp_path, pcb=pcb, overrides=list(overrides))
    ctx._pcb_design = Design(
        source=Path("b.kicad_pcb"),
        kind="pcb",
        parts=_holes() if parts is None else parts,
        edge_segments=edges,
        edge_arcs=arcs,
    )
    return FabTabs().run(ctx)


def test_a_tab_at_the_published_width_passes(tmp_path):
    r = _run(tmp_path, _panel(5.0))
    assert r.status == "pass"
    assert (
        "1 snap-off tab(s), the narrowest 5.00 mm against JLCPCB's 5 mm" in r.evidence
    )
    assert "holes 0.50 mm across and 0.30 mm apart, not judged" in r.evidence


def test_a_3_mm_tab_fails_at_jlcpcb(tmp_path):
    r = _run(tmp_path, _panel(3.0), _holes(n=3))
    (f,) = r.findings
    assert f.key.startswith("tab@")
    assert "3.00 mm wide at its narrowest, under JLCPCB's 5 mm" in f.detail
    assert f.at[0][1] == pytest.approx(15.0)
    assert any("0.5 to 0.8 mm" in n for n in r.notes)


@pytest.mark.parametrize("turn", [0, 30, 45, 90, 200])
def test_the_width_does_not_depend_on_which_way_the_panel_lies(tmp_path, turn):
    r = _run(tmp_path, _panel(4.0, turn), _holes(turn=turn))
    (f,) = r.findings
    assert "4.00 mm wide" in f.detail


@pytest.mark.parametrize("x", [39.8, 40.0, 41.0, 42.0, 42.2])
def test_the_row_may_sit_anywhere_across_the_tab(tmp_path, x):
    """On the gap, on either edge, or a third of a hole into the board."""
    r = _run(tmp_path, _panel(4.0), _holes(x=x))
    (f,) = r.findings
    assert "4.00 mm wide" in f.detail


def test_slot_ends_cut_round_are_measured_where_the_tab_is_narrowest(tmp_path):
    """A 2 mm cutter leaves the tab 5 mm wide only at the gap's middle."""
    edges = _loop([(0, 0), (47, 0), (47, 30), (0, 30)]) + (
        EdgeSegment(40, 2, 40, 11.5), EdgeSegment(42, 2, 42, 11.5),
        EdgeSegment(40, 2, 42, 2), EdgeSegment(40, 18.5, 40, 28),
        EdgeSegment(42, 18.5, 42, 28), EdgeSegment(40, 28, 42, 28),
    )  # fmt: skip
    ends = (
        EdgeArc(41, 11.5, 1.0, 0.0, math.pi, True),
        EdgeArc(41, 18.5, 1.0, math.pi, 2 * math.pi, True),
    )
    r = _run(tmp_path, edges, arcs=ends)
    assert r.status == "pass"
    assert "narrowest 5.00 mm" in r.evidence


def test_rows_on_both_sides_of_the_gap_are_one_tab(tmp_path):
    parts = _holes(x=40.0) | _holes(x=42.0)
    r = _run(tmp_path, _panel(4.0), parts)
    assert len(r.findings) == 1
    assert "1 snap-off tab(s)" in r.evidence


def test_two_short_rows_close_together_still_measure_across_the_tab(tmp_path):
    # Longer across the gap (1.4 mm) than along the tab (0.8 mm).
    parts = _holes(x=40.3, n=2) | _holes(x=41.7, n=2)
    r = _run(tmp_path, _panel(2.0), parts)
    (f,) = r.findings
    assert "2.00 mm wide" in f.detail


def test_bites_drawn_as_circles_on_edge_cuts_count_and_do_not_cut_the_tab(tmp_path):
    bites = tuple(
        EdgeArc(41, 13.4 + 0.8 * i, 0.25, 0, 0, True, full=True) for i in range(5)
    )
    r = _run(tmp_path, _panel(4.0), {}, arcs=bites)
    (f,) = r.findings
    assert "4.00 mm wide" in f.detail


def test_only_width_is_judged(tmp_path):
    """JLCPCB only recommends the holes' size and spacing."""
    r = _run(tmp_path, _panel(5.0), _holes(drill=1.0, pitch=1.9, n=3))
    assert r.status == "pass"


def test_a_row_of_holes_in_open_board_is_not_a_tab(tmp_path):
    r = _run(tmp_path, _panel(3.0), _holes(x=20))  # a microphone's sound holes
    assert r.status == "na"
    assert "none on a neck of board" in r.evidence


def test_holes_at_the_end_of_a_tongue_are_not_a_tab(tmp_path):
    """Wider board on one side only: nothing hangs from the other."""
    tongue = _loop([(0, 0), (40, 0), (40, 13), (44, 13), (44, 17), (40, 17), (40, 30),
                    (0, 30)])  # fmt: skip
    r = _run(tmp_path, tongue, _holes(x=42, n=3))
    assert r.status == "na"


@pytest.mark.parametrize(
    "parts",
    [{}, _holes(n=1), _holes(n=3, pitch=5.8), _holes(drill=2.2, pitch=3),
     _holes(kind="thru_hole")],
    ids=["none", "one", "a connector's pegs", "mounting holes", "plated"],
)  # fmt: skip
def test_a_board_with_no_row_of_small_unplated_holes_is_na(tmp_path, parts):
    r = _run(tmp_path, _panel(3.0), parts)
    assert r.status == "na"
    assert "no row of small unplated holes" in r.evidence


def test_holes_in_the_gap_itself_are_refused_not_passed(tmp_path):
    """The tab was left out of the outline, so there is nothing to measure."""
    r = _run(tmp_path, _panel(3.0), _holes(x=41, y=25))
    (f,) = r.findings
    assert f.key.startswith("unchecked:holes@")
    assert "off the board" in f.detail


def test_an_outline_that_is_not_closed_is_refused(tmp_path):
    r = _run(tmp_path, _panel(3.0)[:-2])
    assert r.status == "fail"
    assert r.findings[0].key.startswith("unchecked:")


@pytest.mark.parametrize("fab", ["pcbway", "nosuchhouse", None])
def test_without_a_published_width_the_tab_is_measured_but_not_judged(tmp_path, fab):
    r = _run(tmp_path, _panel(3.0), fab=fab)
    assert r.status == "na"
    assert "narrowest 3.00 mm; not judged" in r.evidence


def test_an_accepted_tab_stands(tmp_path):
    key = _run(tmp_path, _panel(4.0)).findings[0].key
    accept = Override(gate="FAB-TABS", key=key, because="as quoted", date="2026-12-29")
    assert _run(tmp_path, _panel(4.0), overrides=[accept]).status == "pass"


def test_no_board_is_na(tmp_path):
    assert FabTabs().run(Context(repo=tmp_path)).status == "na"


def test_it_runs_at_layout_and_fab():
    (gate,) = [g for g in all_gates() if g.id == "FAB-TABS"]
    assert gate.stages == {"layout", "fab"}


def test_jlcpcbs_width_is_the_one_for_tabs_with_holes():
    """4 mm is the page's figure for a tab without them. The spacing its
    pages disagree on is an open question."""
    profile = load_fab_profile("jlcpcb")
    assert profile.mouse_bites is not None
    assert profile.mouse_bites.min_tab_width_mm == 5.0
    assert "mouse_bite_spacing_mm" in profile.open_questions


@pytest.mark.parametrize(
    ("table", "missing"),
    [
        ('min_tab_width_mm = 5.0\nadvice = "a"', "source"),
        ('min_tab_width_mm = 5.0\nsource = "s"', "advice"),
        ('advice = "a"\nsource = "s"', "min_tab_width_mm"),
        ('min_tab_width_mm = 0\nadvice = "a"\nsource = "s"', "min_tab_width_mm"),
    ],
)
def test_a_profile_with_half_a_mouse_bite_fact_is_refused(
    tmp_path, monkeypatch, table, missing
):
    from kforge import facts

    (tmp_path / "fab").mkdir()
    (tmp_path / "fab" / "acme.toml").write_text(
        'name = "Acme"\nsource = "https://acme.example/caps"\n'
        f'verified_on = "2026-12-29"\n[mouse_bites]\n{table}\n'
    )
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    with pytest.raises(ForgeError, match=missing):
        load_fab_profile("acme")
