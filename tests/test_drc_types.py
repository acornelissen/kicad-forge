"""The DRC category registry: every category has a home, or a stated reason
it does not yet."""

import json

import pytest

from kforge.gates.drc_types import DEFERRED, KNOWN, OWNED, owned_by, owner

# Every DRC category KiCad 10 names, taken from the rule_severities blocks of
# the real .kicad_pro files on hand (16 projects, KiCad 5 through 10). This is
# a fixture, not a guess: when KiCad adds a category the sweep below finds it
# and this list is what says so.
KICAD_10_CATEGORIES = (
    "annular_width",
    "clearance",
    "connection_width",
    "copper_edge_clearance",
    "copper_sliver",
    "courtyards_overlap",
    "creepage",
    "diff_pair_gap_out_of_range",
    "diff_pair_uncoupled_length_too_long",
    "drill_out_of_range",
    "duplicate_footprints",
    "extra_footprint",
    "footprint",
    "footprint_filters_mismatch",
    "footprint_symbol_field_mismatch",
    "footprint_symbol_mismatch",
    "footprint_type_mismatch",
    "hole_clearance",
    "hole_near_hole",
    "hole_to_hole",
    "holes_co_located",
    "invalid_outline",
    "isolated_copper",
    "item_on_disabled_layer",
    "items_not_allowed",
    "length_out_of_range",
    "lib_footprint_issues",
    "lib_footprint_mismatch",
    "malformed_courtyard",
    "microvia_drill_out_of_range",
    "mirrored_text_on_front_layer",
    "missing_courtyard",
    "missing_footprint",
    "missing_tuning_profile",
    "net_conflict",
    "nonmirrored_text_on_back_layer",
    "npth_inside_courtyard",
    "padstack",
    "pth_inside_courtyard",
    "shorting_items",
    "silk_edge_clearance",
    "silk_over_copper",
    "silk_overlap",
    "skew_out_of_range",
    "solder_mask_bridge",
    "starved_thermal",
    "text_height",
    "text_on_edge_cuts",
    "text_thickness",
    "through_hole_pad_without_hole",
    "too_many_vias",
    "track_angle",
    "track_dangling",
    "track_not_centered_on_via",
    "track_on_post_machined_layer",
    "track_segment_length",
    "track_width",
    "tracks_crossing",
    "tuning_profile_track_geometries",
    "unconnected_items",
    "unresolved_variable",
    "via_dangling",
    "zones_intersect",
)


def test_every_kicad_category_is_owned_or_deferred_with_a_reason():
    """The whole point of the registry. A category missing from both tables
    is one kforge has never thought about - which is exactly how track_width
    came to be silently discarded."""
    missing = sorted(set(KICAD_10_CATEGORIES) - KNOWN)
    assert not missing, f"no gate owns and nothing defers: {missing}"


def test_nothing_is_both_owned_and_deferred():
    assert not (set(OWNED) & set(DEFERRED))


def test_every_deferral_states_a_reason():
    for category, reason in DEFERRED.items():
        assert len(reason) > 20, f"{category} defers without saying why"


def test_owned_by_partitions_the_owned_set():
    gates = {"PCB-DRC", "PCB-SILK", "PCB-LIB"}
    assert set(OWNED.values()) == gates
    assert sum(len(owned_by(g)) for g in gates) == len(OWNED)


def test_owner_returns_none_for_an_unknown_category():
    """An unknown category is not an error here - PCB-DRC-OTHER reports
    whatever is left, so a category KiCad adds tomorrow is caught at run
    time and triaged here at leisure."""
    assert owner("a_category_kicad_has_not_invented_yet") is None


def test_copper_to_edge_is_a_copper_question_not_a_silk_one():
    """ICARUS read '2 silk/copper-edge violations' and went looking at the
    silkscreen; both were copper near the board edge. The wording was fixed
    first, but the category was in the wrong gate."""
    assert owner("copper_edge_clearance") == "PCB-DRC"


@pytest.mark.corpus
def test_no_real_project_names_a_category_the_registry_has_never_heard_of(corpus):
    """Future-proofing against a KiCad upgrade: real projects name their
    categories in rule_severities, so a new one shows up here as a prompt to
    triage rather than as silence in the field."""
    seen = set()
    for path in corpus.rglob("*.kicad_pro"):
        if ".history" in str(path):
            continue
        try:
            settings = json.loads(path.read_text())
        except (ValueError, OSError):
            continue
        seen |= set(
            settings.get("board", {})
            .get("design_settings", {})
            .get("rule_severities", {})
        )
    assert seen, "no rule_severities found; the corpus fixture is not what it was"
    assert not sorted(seen - KNOWN)
