import math

import pytest

from kforge import ForgeError
from kforge.facts import load_fab_profile
from kforge.gates.base import Context
from kforge.gates.fab_dfm import FabDfm
from kforge.model import Design, Stackup, Track, Via
from tests.typing_helpers import must

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'

# Comfortably inside every house's capability, so a test that isn't about a
# particular limit doesn't trip one by accident.
GOOD_RULES = {
    "min_track_width": 0.2,
    "min_clearance": 0.2,
    "min_through_hole_diameter": 0.3,
    "min_via_diameter": 0.45,
    "min_hole_to_hole": 0.5,
    "min_text_height": 1.2,
    "min_text_thickness": 0.2,
}


def _stackup(layers=4, oz=1.0, thickness=1.6):
    names = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")[:layers]
    return Stackup(
        copper_layers=names,
        copper_finish="ENIG",
        copper_thickness_mm={n: oz * 0.035 for n in names},
        board_thickness_mm=thickness,
    )


def _track(width):
    return Track(
        start_x_mm=0,
        start_y_mm=0,
        end_x_mm=1,
        end_y_mm=0,
        width_mm=width,
        layer="F.Cu",
        net="N",
    )


def _ctx(
    tmp_path,
    *,
    fab="jlcpcb",
    rules=None,
    stackup=None,
    tracks=(),
    vias=(),
    parts=(),
    zones=(),
):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    if fab:
        (tmp_path / "kforge.toml").write_text(f'[board]\nfab = "{fab}"\n')
    design = Design(
        source=tmp_path / "b.kicad_pcb",
        kind="pcb",
        rules=dict(GOOD_RULES if rules is None else rules),
        stackup=stackup or _stackup(),
        tracks=tuple(tracks),
        vias=tuple(vias),
        parts={p.ref: p for p in parts},
        zones=tuple(zones),
    )
    ctx = Context(repo=tmp_path, pcb=design.source)
    ctx._pcb_design = design
    return ctx


def test_na_without_pcb(tmp_path):
    assert FabDfm().run(Context(repo=tmp_path)).status == "na"


def test_na_when_no_fab_house_is_declared(tmp_path):
    """Same stance as PCB-PLANE and FAB-STACKUP: kforge cannot infer which
    house a board is going to, and will not guess one."""
    r = FabDfm().run(_ctx(tmp_path, fab=None))
    assert r.status == "na"
    assert "kforge.toml" in r.evidence


def test_unknown_fab_house_is_an_error_not_a_silent_pass(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, fab="nosuchhouse"))
    assert r.status == "fail"
    assert any("nosuchhouse" in f.detail for f in r.findings)


def test_board_inside_every_limit_passes(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, tracks=[_track(0.25)], vias=[Via(0, 0, 0.3)]))
    assert r.status == "pass", r.findings
    assert "JLCPCB" in r.evidence


def test_design_rule_looser_than_the_house_is_a_finding(tmp_path):
    """A DRC that permits 0.05mm tracks cannot vouch for a board at a house
    whose floor is 0.09mm - the rule has to be at least as strict as the
    process, or a clean DRC means nothing about manufacturability."""
    rules = dict(GOOD_RULES, min_track_width=0.05)
    r = FabDfm().run(_ctx(tmp_path, rules=rules, tracks=[_track(0.25)]))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["min_track_width"]
    assert "0.09" in r.findings[0].detail


def test_actual_geometry_below_the_house_floor_is_a_finding(tmp_path):
    """Rules can be strict and the copper still wrong. A track laid before the
    rule was tightened keeps its old width, and an autorouter necks tracks
    down below the rule to squeeze through: ICARUS's Freerouting pass put 301
    segments under JLCPCB's 0.09mm floor on a board whose own rule said 0.1."""
    r = FabDfm().run(_ctx(tmp_path, tracks=[_track(0.25), _track(0.06)]))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["track_width"]
    assert "0.06" in r.findings[0].detail


def test_via_drill_below_the_house_floor_is_a_finding(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, vias=[Via(0, 0, 0.1)]))
    assert r.status == "fail"
    # On the default 4-layer board a 0.1 mm via is past the price as well.
    assert [f.key.split("@")[0] for f in r.findings] == ["via_drill", "kelvin_test"]


def test_thicker_copper_selects_a_coarser_class(tmp_path):
    """2oz copper cannot hold 0.09mm traces at JLCPCB; the same board that
    passes at 1oz must fail at 2oz."""
    thin = _ctx(
        tmp_path,
        rules=dict(GOOD_RULES, min_track_width=0.1),
        stackup=_stackup(oz=1.0),
        tracks=[_track(0.25)],
    )
    assert FabDfm().run(thin).status == "pass"

    heavy = _ctx(
        tmp_path,
        rules=dict(GOOD_RULES, min_track_width=0.1),
        stackup=_stackup(oz=2.0),
        tracks=[_track(0.25)],
    )
    r = FabDfm().run(heavy)
    assert r.status == "fail"
    assert any("0.15" in f.detail for f in r.findings)


def test_undeclared_copper_weight_is_reported_not_assumed(tmp_path):
    """The ICARUS coupon's stackup carries no copper thickness at all. Guessing
    1oz would answer the orderability question with a coin flip."""
    bare = Stackup(
        copper_layers=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"),
        copper_finish="ENIG",
        copper_thickness_mm={},
        board_thickness_mm=0.8,
    )
    r = FabDfm().run(_ctx(tmp_path, stackup=bare, tracks=[_track(0.25)]))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["copper_weight"]


def test_copper_heavier_than_any_class_is_reported_not_approximated(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, stackup=_stackup(oz=6.0), tracks=[_track(0.25)]))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["copper_weight"]
    assert "6" in r.findings[0].detail


def test_board_thickness_allows_float_noise_in_the_stackup_sum(tmp_path):
    """KiCad sums the stackup's layers into the board thickness; dyad.ink's
    half-b summed to 0.799999 mm and read as unsupported against 0.8."""
    r = FabDfm().run(_ctx(tmp_path, stackup=_stackup(thickness=0.799999)))
    assert "board_thickness" not in [f.key.split("@")[0] for f in r.findings]


def test_unsupported_board_thickness_is_a_finding(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, stackup=_stackup(thickness=1.45)))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["board_thickness"]


def test_open_questions_are_never_checked(tmp_path):
    """jlcpcb.toml records min_annular_ring_mm as an open question because the
    vendor's own numbers contradict each other. An open fact must not turn
    into a pass/fail."""
    rules = dict(GOOD_RULES, min_via_annular_width=0.01)
    r = FabDfm().run(_ctx(tmp_path, rules=rules, tracks=[_track(0.25)]))
    assert r.status == "pass", r.findings
    assert "open question(s) not checked" in r.evidence


def test_the_same_board_can_differ_between_houses(tmp_path):
    """The whole point of profiles: 0.8mm silk text is fine at PCBWay and
    below JLCPCB's 1.0mm floor."""
    rules = dict(GOOD_RULES, min_text_height=0.8)
    assert FabDfm().run(_ctx(tmp_path, fab="pcbway", rules=rules)).status == "pass"
    r = FabDfm().run(_ctx(tmp_path, fab="jlcpcb", rules=rules))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["min_text_height"]


def test_findings_cite_the_source_so_a_number_can_be_argued_with(tmp_path):
    rules = dict(GOOD_RULES, min_track_width=0.05)
    r = FabDfm().run(_ctx(tmp_path, rules=rules, tracks=[_track(0.25)]))
    assert "jlcpcb.com" in r.findings[0].detail


def test_profile_requires_provenance():
    """An unprovenanced capability number is exactly the silently-wrong data
    the facts store exists to prevent."""
    p = load_fab_profile("jlcpcb")
    assert p.source.startswith("https://")
    assert p.verified_on == "2026-08-19"


def test_unknown_profile_names_itself():
    with pytest.raises(ForgeError, match="nosuchhouse"):
        load_fab_profile("nosuchhouse")


def test_mil_to_mm_rounding_is_not_a_finding(tmp_path):
    """PCBWay publishes 6 mil spacing, which is 0.1524mm. A board drawn to
    0.15mm satisfies that in every sense that matters, and flagging the 2.4um
    is how a gate trains people to ignore it."""
    rules = dict(GOOD_RULES, min_clearance=0.15, min_text_thickness=0.15)
    r = FabDfm().run(_ctx(tmp_path, fab="pcbway", rules=rules))
    assert r.status == "pass", r.findings


def test_a_real_process_difference_still_lands(tmp_path):
    """The tolerance absorbs rounding, not capability: 0.13mm against
    PCBWay's 0.1524mm floor is a genuine 22um shortfall."""
    rules = dict(GOOD_RULES, min_clearance=0.13, min_text_thickness=0.15)
    r = FabDfm().run(_ctx(tmp_path, fab="pcbway", rules=rules))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["min_clearance"]


def test_a_finding_does_not_print_its_own_key_twice(tmp_path):
    """The geometry checks read "smallest via drill on the board via_drill is
    0.1mm" - the key, then the same words again."""
    r = FabDfm().run(_ctx(tmp_path, vias=[Via(0, 0, 0.1)]))
    assert r.findings[0].key.split("@")[0] == "via_drill"
    assert "via_drill" not in r.findings[0].detail
    assert r.findings[0].detail.startswith("the smallest via drill on the board is")


def test_evidence_says_how_much_came_from_the_board(tmp_path):
    """Of the limits checked, exactly one - the via drill - is measured from
    the board; the rest are read off the design rules. "11 limit(s) checked"
    read as eleven properties of the copper."""
    r = FabDfm().run(_ctx(tmp_path, tracks=[_track(0.25)], vias=[Via(0, 0, 0.3)]))
    assert "measured from the board" in r.evidence
    assert "design rules" in r.evidence


def test_process_notes_are_not_pass_fail_limits(tmp_path):
    """A board cannot fail a tolerance. JLCPCB's routing tolerance and cost
    cliffs are published and worth carrying - ICARUS sized their depaneling
    keepout from the +/-0.2mm rout figure - but a gate that failed a board
    against one would be inventing a rule the vendor never stated."""
    from kforge.facts import load_fab_profile

    p = load_fab_profile("jlcpcb")
    assert "rout_tolerance" in p.process_notes
    # Nothing in process_notes leaks into the checked limits.
    assert not set(p.process_notes) & set(p.limits)

    r = FabDfm().run(_ctx(tmp_path, tracks=[_track(0.25)], vias=[Via(0, 0, 0.3)]))
    assert r.status == "pass", r.findings
    assert "rout_tolerance" not in r.evidence


def test_pcbway_standard_numbers_come_from_the_standard_table():
    """PCBWay publishes a separate Advanced PCB table whose normal-process
    drill minimum is 0.20mm - looser than the Standard table's 0.15mm,
    because it is a different product line rather than a tighter tier. Mixing
    the two would put a number in this profile that its own label denies."""
    from kforge.facts import load_fab_profile

    p = load_fab_profile("pcbway")
    assert p.process == "standard"
    assert p.limits["min_drill_mm"] == 0.15
    assert p.limits["min_annular_ring_mm"] == 0.15


def _flex_ctx(tmp_path, *, layers=1, thickness=0.11, rules=None, extra=""):
    """A hinge-flex board in a repo whose other boards are rigid: its own
    [boards.<name>] table names the flex process and its real layer count.
    KiCad keeps F.Cu and B.Cu on every board, so the stackup says 2."""
    board = tmp_path / "hinge-flex"
    board.mkdir()
    (board / "hinge-flex.kicad_pcb").write_text(MINI_PCB)
    (tmp_path / "kforge.toml").write_text(
        '[board]\nfab = "jlcpcb"\n\n'
        f'[boards.hinge-flex]\nfab = "jlcpcb-flex"\nlayers = {layers}\n{extra}'
    )
    design = Design(
        source=board / "hinge-flex.kicad_pcb",
        kind="pcb",
        rules=dict(rules or {"min_track_width": 0.2, "min_clearance": 0.2}),
        stackup=_stackup(layers=2, oz=1.0, thickness=thickness),
    )
    ctx = Context(repo=tmp_path, pcb=design.source)
    ctx._pcb_design = design
    return ctx


def test_a_board_s_own_table_picks_its_fab_house(tmp_path):
    """0.11 mm is no rigid thickness at JLCPCB, but it is a flex one: the
    board is held to the process its own table names."""
    r = FabDfm().run(_flex_ctx(tmp_path))
    assert r.status == "pass", r.findings
    assert "JLCPCB flex" in r.evidence


def test_flex_thickness_is_looked_up_for_the_declared_layer_count(tmp_path):
    """0.2 mm is a 2-layer flex thickness, not a 1-layer one. The declared
    layer count wins over KiCad's, which is always at least 2."""
    r = FabDfm().run(_flex_ctx(tmp_path, thickness=0.2))
    (f,) = [f for f in r.findings if f.key == "board_thickness"]
    assert "1 layer" in f.detail and "0.07, 0.11, 0.12, 0.14" in f.detail


def test_a_layer_count_with_no_published_thickness_is_a_finding(tmp_path):
    r = FabDfm().run(_flex_ctx(tmp_path, layers=3))
    assert any(f.key == "board_thickness" for f in r.findings)


def test_copper_to_edge_rule_is_held_to_the_house_s_floor(tmp_path):
    rules = {
        "min_track_width": 0.2,
        "min_clearance": 0.2,
        "min_copper_edge_clearance": 0.2,
    }
    r = FabDfm().run(_flex_ctx(tmp_path, rules=rules))
    (f,) = r.findings
    assert f.key.split("@")[0] == "min_copper_edge_clearance" and "0.3mm" in f.detail


def test_flex_track_class_follows_copper_weight(tmp_path):
    """1 oz flex is 4/4 mil (0.1016 mm); 0.09 mm passes the rigid
    multilayer class but not this one."""
    r = FabDfm().run(
        _flex_ctx(tmp_path, rules={"min_track_width": 0.09, "min_clearance": 0.2})
    )
    assert [f.key.split("@")[0] for f in r.findings] == ["min_track_width"]


def test_pcbway_hdi_is_a_separately_sourced_process():
    """HDI is its own product page at PCBWay, so its numbers carry their own
    citation rather than borrowing the standard page's."""
    p = load_fab_profile("pcbway")
    assert p.hdi is not None
    assert p.hdi.source == "https://www.pcbway.com/hdi-pcb.html"
    assert p.hdi.verified_on == "2026-10-03"
    assert p.hdi.limits["min_laser_drill_mm"] == 0.1
    assert p.hdi.limits["max_laser_drill_mm"] == 0.2
    assert must(p.hdi.copper_class(1.0, 4)).limits["min_track_width_mm"] == 0.065
    # Not published, so not invented.
    assert "min_laser_annular_ring_mm" in p.hdi.open_questions
    assert "min_laser_annular_ring_mm" not in p.hdi.limits


def test_a_house_without_an_hdi_table_declares_no_hdi_process():
    assert load_fab_profile("jlcpcb").hdi is None


def test_an_hdi_table_without_provenance_is_refused(tmp_path, monkeypatch):
    from kforge import facts

    (tmp_path / "fab").mkdir()
    (tmp_path / "fab" / "acme.toml").write_text(
        'name = "Acme"\nsource = "https://acme.example"\nverified_on = "2026-10-03"\n'
        "[hdi.limits]\nmin_laser_drill_mm = 0.1\n"
    )
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    with pytest.raises(ForgeError, match=r"\[hdi\] missing provenance 'source'"):
        load_fab_profile("acme")


def _laser(drill=0.1):
    return Via(0, 0, drill, kind="micro", top_layer="F.Cu", bottom_layer="In1.Cu")


def test_laser_vias_at_a_house_with_no_hdi_process_fail(tmp_path):
    """JLCPCB builds through holes only. A board with microvias cannot be
    ordered there however the rest of it measures."""
    r = FabDfm().run(_ctx(tmp_path, tracks=[_track(0.25)], vias=[_laser()]))
    assert r.status == "fail"
    (f,) = [f for f in r.findings if f.key == "hdi"]
    assert "board has 1 laser or blind/buried via(s)" in f.detail
    assert "JLCPCB declares no HDI process" in f.detail


def test_a_laser_via_is_not_held_to_the_mechanical_drill_floor(tmp_path):
    """The 0.10 mm laser vias of a 1+2+1 board are PCBWay HDI's standard
    4 mil; only the through vias answer to the 0.15 mm mechanical floor."""
    r = FabDfm().run(
        _ctx(
            tmp_path,
            fab="pcbway",
            stackup=_stackup(thickness=0.8),
            tracks=[_track(0.25)],
            vias=[_laser(0.1), Via(0, 0, 0.15)],
        )
    )
    assert r.status == "pass", r.findings
    assert "PCBWay HDI" in r.evidence


def test_a_through_via_on_an_hdi_board_still_meets_the_mechanical_floor(tmp_path):
    r = FabDfm().run(
        _ctx(
            tmp_path,
            fab="pcbway",
            stackup=_stackup(thickness=0.8),
            vias=[_laser(0.1), Via(0, 0, 0.1)],
        )
    )
    assert [f.key.split("@")[0] for f in r.findings] == ["via_drill"]
    assert "hdi-pcb.html" in r.findings[0].detail


def test_laser_drill_outside_the_published_range_is_a_finding(tmp_path):
    small = FabDfm().run(_ctx(tmp_path, fab="pcbway", vias=[_laser(0.075)]))
    assert [f.key.split("@")[0] for f in small.findings] == ["laser_drill"]
    assert "0.1mm" in small.findings[0].detail

    big = FabDfm().run(_ctx(tmp_path, fab="pcbway", vias=[_laser(0.25)]))
    assert [f.key.split("@")[0] for f in big.findings] == ["laser_drill_max"]
    assert "above" in big.findings[0].detail


def test_hdi_copper_limits_replace_the_standard_classes(tmp_path):
    """0.09 mm tracks are below PCBWay's standard 1 oz class (0.127) and
    inside its HDI line's 0.065."""
    rules = dict(GOOD_RULES, min_track_width=0.09, min_clearance=0.09)
    std = FabDfm().run(_ctx(tmp_path, fab="pcbway", rules=rules))
    assert {"min_track_width", "min_clearance"} <= {
        f.key.split("@")[0] for f in std.findings
    }

    hdi = FabDfm().run(
        _ctx(tmp_path, fab="pcbway", rules=rules, tracks=[_track(0.09)],
             vias=[_laser()])
    )  # fmt: skip
    assert hdi.status == "pass", hdi.findings


def test_hdi_board_falls_back_to_standard_limits_with_their_own_citation(tmp_path):
    """The HDI page publishes no text height; the standard page's 0.8 mm
    still applies, and the finding cites the page that says so."""
    rules = dict(GOOD_RULES, min_text_height=0.5)
    r = FabDfm().run(_ctx(tmp_path, fab="pcbway", rules=rules, vias=[_laser()]))
    (f,) = r.findings
    assert f.key.split("@")[0] == "min_text_height"
    assert "capabilities.html" in f.detail and "PCBWay's" in f.detail


def test_microvia_drill_rule_is_held_to_the_laser_floor(tmp_path):
    rules = dict(GOOD_RULES, min_microvia_drill=0.075)
    r = FabDfm().run(_ctx(tmp_path, fab="pcbway", rules=rules, vias=[_laser()]))
    assert [f.key.split("@")[0] for f in r.findings] == ["min_microvia_drill"]


def test_through_via_aspect_ratio_is_held_to_the_hdi_ceiling(tmp_path):
    """3.2 mm over a 0.2 mm drill is 16:1, past PCBWay HDI's 14:1."""
    r = FabDfm().run(
        _ctx(
            tmp_path,
            fab="pcbway",
            stackup=_stackup(thickness=3.2),
            vias=[_laser(), Via(0, 0, 0.2)],
        )
    )
    (f,) = r.findings
    assert f.key == "aspect_ratio" and "16:1" in f.detail and "14:1" in f.detail


def test_hdi_tracks_are_checked_when_the_copper_weight_is_undeclared(tmp_path):
    """PCBWay HDI publishes one trace/space figure for its whole 18-70 um
    range, so the weight picks nothing: the copper is still measured, and the
    undeclared weight is still reported."""
    bare = Stackup(
        copper_layers=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"),
        copper_finish="ENIG",
        copper_thickness_mm={},
        board_thickness_mm=0.8,
    )
    r = FabDfm().run(
        _ctx(tmp_path, fab="pcbway", stackup=bare, tracks=[_track(0.05)],
             vias=[_laser()])
    )  # fmt: skip
    assert sorted(f.key.split("@")[0] for f in r.findings) == [
        "copper_weight",
        "track_width",
    ]


def test_hdi_board_measures_mechanical_via_rings_not_the_shared_rule(tmp_path):
    """KiCad's min_via_annular_width holds laser vias too: a 0.30 mm pad on a
    0.10 mm laser drill needs it at 0.10, below PCBWay's mechanical 0.15. On
    an HDI board the through vias' own rings answer to the mechanical figure."""
    rules = dict(GOOD_RULES, min_via_annular_width=0.1)
    ok = FabDfm().run(
        _ctx(tmp_path, fab="pcbway", rules=rules, stackup=_stackup(thickness=0.8),
             vias=[_laser(), Via(0, 0, 0.15, size_mm=0.45)])
    )  # fmt: skip
    assert ok.status == "pass", ok.findings

    thin = FabDfm().run(
        _ctx(tmp_path, fab="pcbway", rules=rules, stackup=_stackup(thickness=0.8),
             vias=[_laser(), Via(0, 0, 0.15, size_mm=0.35)])
    )  # fmt: skip
    assert [f.key.split("@")[0] for f in thin.findings] == ["via_annular_ring"]
    assert "0.1mm" in thin.findings[0].detail


def test_nextpcb_profile_cites_its_page():
    p = load_fab_profile("nextpcb")
    assert p.name == "NextPCB" and p.source.startswith("https://www.nextpcb.com/")


def test_a_copper_class_can_carry_its_own_annular_ring(tmp_path):
    """NextPCB's ring is 3.5 mil at 1 oz and 4.5 mil at 2 oz: the heavier
    copper's own figure applies, not the house's lightest."""
    rules = {**GOOD_RULES, "min_via_annular_width": 0.1}
    r1 = FabDfm().run(_ctx(tmp_path, fab="nextpcb", rules=rules,
                           stackup=_stackup(layers=4, oz=1.0, thickness=1.6)))  # fmt: skip
    assert not any(f.key.split("@")[0] == "min_via_annular_width" for f in r1.findings)
    (tmp_path / "two").mkdir()
    r2 = FabDfm().run(_ctx(tmp_path / "two", fab="nextpcb", rules=rules,
                           stackup=_stackup(layers=4, oz=2.0, thickness=1.6)))  # fmt: skip
    assert any(f.key.split("@")[0] == "min_via_annular_width" for f in r2.findings)


# Holes measured from the board -----------------------


def test_two_holes_closer_than_the_house_allows_are_a_finding(tmp_path):
    """The rule can allow what the house cannot drill: 0.3 mm vias 0.45 mm
    apart leave a 0.15 mm web, under JLCPCB's 0.2 mm. The finding says
    which two holes."""
    vias = [Via(10.0, 20.0, 0.3), Via(10.45, 20.0, 0.3)]
    r = FabDfm().run(_ctx(tmp_path, vias=vias))
    (f,) = [f for f in r.findings if f.key.split("@")[0] == "hole_to_hole"]
    assert "0.15mm" in f.detail and "0.2mm" in f.detail
    assert "via at (10, 20)" in f.detail and "via at (10.45, 20)" in f.detail


def test_holes_far_enough_apart_pass_and_count_as_measured(tmp_path):
    vias = [Via(10.0, 20.0, 0.3), Via(10.6, 20.0, 0.3)]
    r = FabDfm().run(_ctx(tmp_path, vias=vias))
    assert "hole_to_hole" not in [f.key.split("@")[0] for f in r.findings]
    # hole_to_hole, via_drill and the Kelvin-test cost cliff
    assert "(3 measured from the board" in r.evidence


def test_a_through_hole_pad_is_a_hole_too(tmp_path):
    from kforge.model import Land, Part

    pin = Land("1", 0.0, 0.0, 1.7, 1.7, "circle", pad_type="thru_hole", drill_mm=1.0)
    part = Part(ref="J1", x_mm=10.0, y_mm=20.0, rotation_deg=0.0, lands=(pin,))
    r = FabDfm().run(_ctx(tmp_path, vias=[Via(10.75, 20.0, 0.3)], parts=[part]))
    (f,) = [f for f in r.findings if f.key.split("@")[0] == "hole_to_hole"]
    assert "J1 pad 1" in f.detail and "0.1mm" in f.detail


def test_laser_vias_are_not_mechanical_holes(tmp_path):
    vias = [Via(10.0, 20.0, 0.3), Via(10.4, 20.0, 0.1, kind="micro",
            top_layer="F.Cu", bottom_layer="In1.Cu")]  # fmt: skip
    r = FabDfm().run(_ctx(tmp_path, vias=vias))
    assert "hole_to_hole" not in [f.key.split("@")[0] for f in r.findings]


# --- cost cliffs ---


def _pad_part(drill, pad_type="thru_hole"):
    from kforge.model import Land, Part

    return Part(
        ref="U1",
        lands=(
            Land(
                number="9",
                x_mm=0,
                y_mm=0,
                size_x_mm=0.5,
                size_y_mm=0.5,
                shape="circle",
                pad_type=pad_type,
                drill_mm=drill,
            ),
        ),
    )


def test_jlcpcb_publishes_the_kelvin_test_as_a_cost_cliff():
    (cliff,) = load_fab_profile("jlcpcb").cost_cliffs
    assert cliff.key == "kelvin_test"
    assert cliff.min_drill_mm == 0.3 and cliff.min_layers == 4
    assert cliff.source and cliff.cost


def test_a_small_via_on_a_4_layer_jlcpcb_board_is_a_kelvin_test_finding(tmp_path):
    """0.25 mm vias on a 4-layer board took the quote from GBP 8.56 to
    33.44 a board, and FAB-DFM passed it - 0.25 is inside JLCPCB's
    capability, just not inside its price."""
    r = FabDfm().run(_ctx(tmp_path, vias=[Via(0, 0, 0.3), Via(1, 1, 0.25)]))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["kelvin_test"]
    detail = r.findings[0].detail
    assert "0.25" in detail and "0.3" in detail and "Kelvin" in detail


def test_a_thermal_via_pad_counts_as_a_small_hole(tmp_path):
    # KiCad's stock _ThermalVias lands drill 0.2 mm inside the footprint.
    r = FabDfm().run(_ctx(tmp_path, parts=[_pad_part(0.2)]))
    assert [f.key.split("@")[0] for f in r.findings] == ["kelvin_test"]
    assert "U1 pad 9" in r.findings[0].detail


def test_an_unplated_hole_is_not_electrically_tested(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, parts=[_pad_part(0.2, "np_thru_hole")]))
    assert r.status == "pass", r.findings


def test_the_kelvin_test_does_not_apply_to_a_2_layer_board(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, stackup=_stackup(layers=2), vias=[Via(0, 0, 0.25)]))
    assert r.status == "pass", r.findings


def test_a_kelvin_test_finding_can_be_accepted_with_a_reason(tmp_path):
    from kforge.gates.overrides import Override

    ctx = _ctx(tmp_path, vias=[Via(0, 0, 0.25)])
    ctx.overrides = [
        Override("FAB-DFM", "kelvin_test", "BGA fanout needs it", "2026-11-03")
    ]
    r = FabDfm().run(ctx)
    assert r.status == "pass"
    assert [f.key.split("@")[0] for f in r.accepted] == ["kelvin_test"]


# --- silkscreen text strokes: the house floor is a character floor


def _with_dru(tmp_path, rules: str, text_thickness=0.08):
    ctx = _ctx(tmp_path, rules=dict(GOOD_RULES, min_text_thickness=text_thickness))
    (tmp_path / "b.kicad_dru").write_text(f"(version 1)\n{rules}\n")
    return ctx


def _text_rule(mm):
    from kforge.model.dru import text_rule

    return text_rule(mm)


def test_kforge_s_text_rule_stands_for_the_project_s_minimum(tmp_path):
    """The house floor lives in the .kicad_dru, where it holds text only;
    the project's own minimum (which KiCad 11 holds silk lines to) may be
    lower."""
    result = FabDfm().run(_with_dru(tmp_path, _text_rule(0.15), text_thickness=0.08))
    assert result.status == "pass", [f.detail for f in result.findings]


def test_a_text_rule_under_the_house_floor_is_a_finding(tmp_path):
    result = FabDfm().run(_with_dru(tmp_path, _text_rule(0.1), text_thickness=0.2))
    found = {f.key: f.detail for f in result.findings}
    assert "min_text_thickness@0.1" in found
    assert "b.kicad_dru" in found["min_text_thickness@0.1"]


def test_a_later_rule_that_lowers_text_is_a_finding(tmp_path):
    later = '(rule "thin" (condition "A.Reference == \'U1\'") (constraint text_thickness (min 0.1mm)))'
    result = FabDfm().run(_with_dru(tmp_path, _text_rule(0.15) + later))
    assert "min_text_thickness@0.1" in {f.key for f in result.findings}


def test_an_unreadable_kicad_dru_is_refused_not_passed(tmp_path):
    result = FabDfm().run(_with_dru(tmp_path, '(rule "broken"'))
    assert result.status == "fail"
    assert "kicad_dru" in {f.key for f in result.findings}


# Houses added from their published pages, 2026-12-26 --------------------


def _stackup_n(layers, oz=1.0, thickness=1.6):
    names = ("F.Cu", *(f"In{i}.Cu" for i in range(1, layers - 1)), "B.Cu")
    return Stackup(
        copper_layers=names,
        copper_finish="ENIG",
        copper_thickness_mm={n: oz * 0.035 for n in names},
        board_thickness_mm=thickness,
    )


@pytest.mark.parametrize(
    "house,layers,thickness",
    [
        ("aisler", 4, 1.6),
        ("aisler-hasl", 2, 1.6),
        ("eurocircuits", 4, 1.55),
        ("oshpark", 4, 1.6),
        ("seeed", 4, 1.6),
    ],
)
def test_a_new_house_passes_a_board_inside_its_published_limits(
    tmp_path, house, layers, thickness
):
    p = load_fab_profile(house)
    assert p.source.startswith("https://") and p.verified_on == "2026-12-26"
    assert p.parts_by == "mpn"
    r = FabDfm().run(
        _ctx(tmp_path, fab=house, stackup=_stackup_n(layers, thickness=thickness))
    )
    assert r.status == "pass", [f.detail for f in r.findings]


def _keys(r):
    return {f.key.split("@")[0] for f in r.findings}


def test_osh_park_rules_follow_the_service_its_layer_count_buys(tmp_path):
    """OSH Park's 2-layer service holds 6 mil tracks, its 4-layer 5 mil, and
    only its 6-layer drills 8 mil: one board's limits depend on which
    service its layer count lands in."""
    rules = dict(GOOD_RULES, min_track_width=0.127, min_clearance=0.127)
    (tmp_path / "a").mkdir()
    two = FabDfm().run(
        _ctx(tmp_path / "a", fab="oshpark", rules=rules, stackup=_stackup_n(2))
    )
    assert {"min_track_width", "min_clearance"} <= _keys(two)
    (tmp_path / "b").mkdir()
    four = FabDfm().run(
        _ctx(tmp_path / "b", fab="oshpark", rules=rules, stackup=_stackup_n(4))
    )
    assert not {"min_track_width", "min_clearance"} & _keys(four)

    via = [Via(0, 0, 0.2032)]
    (tmp_path / "c").mkdir()
    r4 = FabDfm().run(
        _ctx(tmp_path / "c", fab="oshpark", stackup=_stackup_n(4), vias=via)
    )
    assert "via_drill" in _keys(r4)
    (tmp_path / "d").mkdir()
    r6 = FabDfm().run(
        _ctx(tmp_path / "d", fab="oshpark", stackup=_stackup_n(6), vias=via)
    )
    assert "via_drill" not in _keys(r6)


def test_aisler_hasl_is_stricter_than_its_enig(tmp_path):
    """AISLER's rules change with the finish, so the HASL build is its own
    profile: 6 mil spacing holds there, 5 mil only on ENIG."""
    rules = dict(GOOD_RULES, min_clearance=0.125)
    (tmp_path / "e").mkdir()
    enig = FabDfm().run(
        _ctx(tmp_path / "e", fab="aisler", rules=rules, stackup=_stackup_n(2))
    )
    assert "min_clearance" not in _keys(enig)
    (tmp_path / "h").mkdir()
    hasl = FabDfm().run(
        _ctx(tmp_path / "h", fab="aisler-hasl", rules=rules, stackup=_stackup_n(2))
    )
    assert "min_clearance" in _keys(hasl)


def test_eurocircuits_tool_figures_are_held_on_finished_holes():
    """Eurocircuits measures holes by drill tool, 0.10 mm over a plated
    hole's finished size; KiCad measures finished holes. Its 0.25 mm tool
    web and 0.100 mm OAR are 0.35 and 0.15 mm on finished holes."""
    limits = load_fab_profile("eurocircuits").limits
    assert limits["min_hole_to_hole_mm"] == 0.35
    assert limits["min_annular_ring_mm"] == 0.15


# Same-net spacing. The field note's case: two parallel power tracks 0.7925mm
# apart on centre, 0.40 and 0.80mm wide, 0.1925mm between their edges.


def _wire(x0, y0, x1, y1, width, net="VBUS", layer="F.Cu"):
    return Track(
        start_x_mm=x0,
        start_y_mm=y0,
        end_x_mm=x1,
        end_y_mm=y1,
        width_mm=width,
        layer=layer,
        net=net,
    )


def _slot(narrow=0.40, net="VBUS"):
    return [_wire(0, 0, 10, 0, narrow), _wire(0, 0.7925, 10, 0.7925, 0.80, net=net)]


def _same_net(r):
    return [f for f in r.findings if f.key.startswith("same_net_gap:")]


def test_jlcpcb_publishes_same_net_spacing_with_its_own_source():
    spacing = must(load_fab_profile("jlcpcb").min_same_net_spacing)
    assert spacing.value_mm == 0.25
    assert "Same-net track spacing" in spacing.source and "2026-12-26" in spacing.source


def test_a_same_net_slot_under_the_house_spacing_is_a_finding(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, tracks=_slot()))
    assert r.status == "fail"
    (f,) = _same_net(r)
    assert f.key == "same_net_gap:VBUS@5.0,0.3"
    for said in ("VBUS", "F.Cu", "0.4mm", "0.8mm", "0.1925mm", "0.25mm", "Same-net"):
        assert said in f.detail, said


def test_same_net_tracks_widened_to_overlap_pass(tmp_path):
    """The field note's fix: the 0.40mm branch at 1.05mm overlaps the other
    by 0.1325mm, and copper that overlaps leaves no slot."""
    r = FabDfm().run(_ctx(tmp_path, tracks=_slot(narrow=1.05)))
    assert r.status == "pass", r.findings


def test_tracks_the_spacing_apart_pass(tmp_path):
    tracks = [_wire(0, 0, 10, 0, 0.40), _wire(0, 0.86, 10, 0.86, 0.80)]
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks))
    assert r.status == "pass", r.findings


def test_a_pad_of_the_net_filling_the_slot_passes(tmp_path):
    from kforge.model import Land, Part

    pad = Land(
        number="1",
        x_mm=5,
        y_mm=0.4,
        size_x_mm=12,
        size_y_mm=1.0,
        shape="rect",
        pad_type="smd",
        net="VBUS",
        layers=("F.Cu",),
    )
    part = Part(ref="J1", side="F", lands=(pad,))
    r = FabDfm().run(_ctx(tmp_path, tracks=_slot(), parts=[part]))
    assert r.status == "pass", r.findings


def test_a_pad_of_another_net_does_not_fill_the_slot(tmp_path):
    from kforge.model import Land, Part

    pad = Land(
        number="1",
        x_mm=5,
        y_mm=0.4,
        size_x_mm=12,
        size_y_mm=1.0,
        shape="rect",
        pad_type="smd",
        net="GND",
        layers=("F.Cu",),
    )
    part = Part(ref="J1", side="F", lands=(pad,))
    r = FabDfm().run(_ctx(tmp_path, tracks=_slot(), parts=[part]))
    assert [f.key for f in _same_net(r)] == ["same_net_gap:VBUS@5.0,0.3"]


def test_the_net_s_pour_filling_the_slot_passes(tmp_path):
    from kforge.model import FilledZone

    fill = FilledZone(
        "VBUS", "F.Cu", ((-1, -1), (11, -1), (11, 2), (-1, 2)), -1, -1, 11, 2
    )
    r = FabDfm().run(_ctx(tmp_path, tracks=_slot(), zones=[fill]))
    assert r.status == "pass", r.findings


def test_a_pour_filling_half_the_slot_leaves_the_other_half(tmp_path):
    from kforge.model import FilledZone

    fill = FilledZone(
        "VBUS", "F.Cu", ((-1, -1), (5, -1), (5, 2), (-1, 2)), -1, -1, 5, 2
    )
    r = FabDfm().run(_ctx(tmp_path, tracks=_slot(), zones=[fill]))
    (f,) = _same_net(r)
    x = float(f.key.split("@")[1].split(",")[0])
    assert x > 5


def test_two_tracks_meeting_at_45_degrees_are_not_a_slot(tmp_path):
    """The mouth of a V where two tracks meet narrows to nothing at the
    joint, and is not a slot."""
    d = 10 / math.sqrt(2)
    tracks = [_wire(0, 0, 10, 0, 0.4), _wire(0, 0, d, d, 0.4)]
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks))
    assert r.status == "pass", r.findings


def test_a_curved_track_meeting_a_straight_one_at_45_degrees_is_not_a_slot(
    tmp_path,
):
    """A curved track is measured as straight pieces, each of which is clear
    of the straight track beside the joint; the stretch they are near it in
    runs into the joint, so it is the same V."""
    # Leaves the joint at 45 degrees to the straight track and bends away
    # from it: a quarter circle of radius 3 about (2.121, 2.121).
    c = 3 / math.sqrt(2)
    arc = Track(
        start_x_mm=0,
        start_y_mm=0,
        end_x_mm=0,
        end_y_mm=2 * c,
        width_mm=0.4,
        layer="F.Cu",
        net="VBUS",
        mid_x_mm=c - 3,
        mid_y_mm=c,
    )
    tracks = [_wire(-10, 0, 0, 0, 0.4), arc]
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks))
    assert r.status == "pass", r.findings


def test_a_short_track_joining_two_others_fills_the_gap_between_them(tmp_path):
    tracks = [
        _wire(-5, 0, 0, 0, 0.25),
        _wire(0, 0, 0.3, 0, 0.25),
        _wire(0.3, 0, 5, 0, 0.25),
    ]
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks))
    assert r.status == "pass", r.findings


def _qfn_pair(width=0.2, refs=("U1", "U1")):
    """MRBP's U1 pins 44 and 45: two 0.2 x 0.8 mm pads of one net at 0.4 mm
    pitch, a track from each, joined 0.55 mm out by a third."""
    from kforge.model import Land, Part

    def pad(number, x):
        return Land(
            number=number,
            x_mm=x,
            y_mm=0,
            size_x_mm=0.2,
            size_y_mm=0.8,
            shape="rect",
            pad_type="smd",
            net="VBUS",
            layers=("F.Cu",),
        )

    if refs[0] == refs[1]:
        parts = [Part(ref=refs[0], side="F", lands=(pad("45", 0), pad("44", 0.4)))]
    else:
        parts = [
            Part(ref=refs[0], side="F", lands=(pad("1", 0),)),
            Part(ref=refs[1], side="F", lands=(pad("1", 0.4),)),
        ]
    tracks = [
        _wire(0, 0, 0, -0.55, width),
        _wire(0, -0.55, 0.4, -0.55, width),
        _wire(0.4, 0, 0.4, -1.12, width),
    ]
    return tracks, parts


def test_the_gap_between_two_pads_of_one_footprint_is_not_a_slot(tmp_path):
    """Maintainer's decision, 2026-12-27: tracks that end on two adjacent
    pads of a part leave the footprint's own pad gap between them, which
    the house etches between pads of different nets as well."""
    tracks, parts = _qfn_pair()
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks, parts=parts))
    assert _same_net(r) == [], r.findings


def test_tracks_wider_than_their_pads_still_make_a_slot(tmp_path):
    """0.3 mm tracks on 0.2 mm pads leave 0.1 mm between track copper, not
    pad copper: narrower than the footprint made it."""
    tracks, parts = _qfn_pair(width=0.3)
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks, parts=parts))
    assert len(_same_net(r)) == 1


def test_the_gap_between_pads_of_two_parts_is_still_a_slot(tmp_path):
    tracks, parts = _qfn_pair(refs=("R1", "R2"))
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks, parts=parts))
    assert len(_same_net(r)) == 1


def test_a_hairpin_is_a_slot(tmp_path):
    """Two tracks joined at one end by a third: the slot between them is
    closed at that end, and is still a slot."""
    tracks = [
        _wire(-5, 0, 0, 0, 0.4),
        _wire(0, 0, 0, 0.6, 0.4),
        _wire(0, 0.6, -5, 0.6, 0.4),
    ]
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks))
    (f,) = _same_net(r)
    assert "0.2mm" in f.detail


def test_a_slot_joined_at_both_ends_is_still_a_slot(tmp_path):
    """Joined at the ends, the middle of a long run is far from either join."""
    tracks = [*_slot(), _wire(0, 0, 0, 0.7925, 0.4), _wire(10, 0, 10, 0.7925, 0.4)]
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks))
    assert [f.key for f in _same_net(r)] == ["same_net_gap:VBUS@5.0,0.3"]


def test_a_bend_through_a_short_dogleg_is_not_a_slot(tmp_path):
    """A route that turns a corner through two short pieces leaves a notch
    of bare board inside the bend, between tracks that never touch each
    other: dyad.ink's main board has one by a GND pad, 0.11 mm wide. They
    are joined within reach of it, so it is a corner, not a slot."""
    tracks = [
        _wire(47.735, 107.535, 46.768, 107.535, 0.25, net="GND"),
        _wire(46.768, 107.535, 46.768, 107.682, 0.25, net="GND"),
        _wire(46.768, 107.682, 46.985, 107.898, 0.25, net="GND"),
        _wire(46.985, 107.898, 46.985, 108.525, 0.25, net="GND"),
    ]
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks))
    assert r.status == "pass", r.findings


def test_tracks_of_different_nets_are_not_this_check_s_business(tmp_path):
    r = FabDfm().run(_ctx(tmp_path, tracks=_slot(net="GND")))
    assert _same_net(r) == []


def test_tracks_of_one_net_on_different_layers_are_not_a_slot(tmp_path):
    tracks = [
        _wire(0, 0, 10, 0, 0.4),
        _wire(0, 0.7925, 10, 0.7925, 0.8, layer="B.Cu"),
    ]
    r = FabDfm().run(_ctx(tmp_path, tracks=tracks))
    assert _same_net(r) == []


def test_the_slot_s_key_holds_when_unrelated_copper_changes(tmp_path):
    a = FabDfm().run(_ctx(tmp_path, tracks=_slot()))
    b = FabDfm().run(
        _ctx(tmp_path, tracks=[*_slot(), _wire(20, 20, 30, 20, 0.3, net="GND")])
    )
    assert [f.key for f in _same_net(a)] == [f.key for f in _same_net(b)]


def test_a_house_without_same_net_spacing_skips_the_check_and_says_so(tmp_path):
    """No figure is invented for a house that publishes none."""
    assert load_fab_profile("pcbway").min_same_net_spacing is None
    r = FabDfm().run(
        _ctx(tmp_path, fab="pcbway", stackup=_stackup(layers=2), tracks=_slot())
    )
    assert _same_net(r) == []
    assert "same-net track spacing not checked" in r.evidence
    assert "min_same_net_spacing_mm" in r.evidence


def test_a_same_net_spacing_without_a_source_is_refused(tmp_path, monkeypatch):
    from kforge import facts

    (tmp_path / "fab").mkdir()
    (tmp_path / "fab" / "acme.toml").write_text(
        'name = "Acme"\nsource = "https://acme.example/caps"\n'
        'verified_on = "2026-12-26"\n'
        "[min_same_net_spacing_mm]\nvalue = 0.25\n"
    )
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    with pytest.raises(ForgeError, match="min_same_net_spacing_mm"):
        load_fab_profile("acme")
