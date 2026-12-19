"""Which gate owns which of KiCad's DRC categories.

An allowlist is fail-OPEN. Both DRC-consuming gates used to carry a private
tuple of the categories they cared about and discard the rest before anyone
looked, so a category KiCad added - or one nobody thought of - arrived as
silence. Silence from a kforge gate reads as approval.

That was not hypothetical. track_width was missing from PCB-DRC's tuple, and
the gate passed a board carrying a 0.05mm track under its own 0.1mm rule.
Sweeping every board on hand for what the two gates
then discarded turned up 257 lib_footprint_mismatch, 25 silk_edge_clearance,
2 starved_thermal on a board whose thermal-relief RULE kforge already checks,
2 text_thickness and 1 invalid_outline. KiCad 10 names 63 categories. kforge
looked at eight. KiCad 11 names 78 (pcbnew/drc/drc_item.cpp, 11.0.0-rc1).

So the routing lives here, in one reviewable table, and it is fail-closed at
both ends:

  * OWNED names the gate that answers that category's question. A gate asks
    this module for its categories instead of carrying its own list.
  * DEFERRED names, with a reason, the categories no gate claims yet. They
    are not dropped - PCB-DRC-OTHER reports them.
  * A category in NEITHER table still reaches PCB-DRC-OTHER, because that
    gate reports whatever is left rather than what it recognises. Adding a
    category to KiCad cannot widen the hole; it can only make a test fail
    here, which is the prompt to triage it.

The model is ICARUS's. Their fab_preflight.py inverted the same structure
after an allowlist waved past four floating ground planes, 37 duplicated
vias and a mask bridge on a real board.
"""

from __future__ import annotations

import hashlib

# Copper and physical defects: the board does not work as drawn.
_PCB_DRC = (
    "annular_width",
    "assertion_failure",  # a custom rule's (assertion ...) does not hold
    "clearance",
    "connection_width",
    "copper_edge_clearance",
    "copper_outside_board",  # KiCad 11
    "copper_sliver",
    "courtyards_overlap",
    "creepage",
    "drill_out_of_range",
    "footprint_scaled_with_pads",  # KiCad 11: pads drawn at another size
    "hole_aspect_ratio",  # KiCad 11
    "hole_clearance",
    "hole_near_hole",
    "hole_to_hole",
    "holes_co_located",
    "isolated_copper",
    "item_on_disabled_layer",
    "items_not_allowed",
    "malformed_courtyard",
    "malformed_microvia_stack_span",  # KiCad 11, with the four below
    "microvia_crosses_core",
    "microvia_drill_out_of_range",
    "microvia_spans_dielectrics",
    "microvia_stack_depth",
    "microvia_stack_not_filled",
    "missing_courtyard",
    "net_conflict",
    "npth_inside_courtyard",
    "padstack",
    "padstack_invalid",
    "pth_inside_courtyard",
    "shorting_items",
    "solder_mask_bridge",
    "starved_thermal",
    "through_hole_pad_without_hole",
    "too_many_vias",
    "track_dangling",
    "track_not_centered_on_via",
    "track_on_post_machined_layer",
    "track_width",
    "tracks_crossing",
    "unconnected_items",  # KiCad's own array, not a violation entry
    "via_dangling",
    "via_diameter",
    "via_stitch_overlap",  # KiCad 11
    "zones_intersect",  # KiCad 10; gone from 11
)

# Anything that puts ink where it does not belong, or unreadably.
_PCB_SILK = (
    # KiCad 11's name for text_thickness, which it also holds silk lines to:
    # a stroke under the board's minimum (min_silk_line_width, seeded from
    # min_text_thickness when a KiCad 10 project is opened) may not print.
    "line_width",
    "mirrored_text_on_front_layer",
    "nonmirrored_text_on_back_layer",
    "silk_edge_clearance",
    "silk_over_copper",
    "silk_overlap",
    "text_height",
    "text_on_edge_cuts",
    "text_thickness",  # KiCad 10; line_width in 11
)

# The board's footprints against the libraries they came from.
_PCB_LIB = (
    "lib_footprint_issues",
    "lib_footprint_mismatch",
)

OWNED: dict[str, str] = {
    **{t: "PCB-DRC" for t in _PCB_DRC},
    **{t: "PCB-SILK" for t in _PCB_SILK},
    **{t: "PCB-LIB" for t in _PCB_LIB},
}

# Categories no gate claims yet, each with the reason it is waiting. These
# are REPORTED by PCB-DRC-OTHER - deferred means "kforge has no opinion on
# this yet", never "kforge ignores this".
DEFERRED: dict[str, str] = {
    "invalid_outline": (
        "PCB-OUTLINE answers this question by parsing Edge.Cuts geometry "
        "directly (a board with parts and none fails there), and should not "
        "grow a DRC dependency for one category"
    ),
    "track_angle": (
        "acid-trap geometry - a DFM question FAB-DFM should own once it "
        "measures geometry rather than rules"
    ),
    "unresolved_variable": (
        "an unexpanded ${...} in any field, not specific to one gate's layer"
    ),
    "footprint": "KiCad's generic footprint-error bucket; needs a real case to triage",
    **{
        t: (
            "KiCad's catch-all for a check with no category of its own; its "
            "text says what it is, and PCB-DRC-OTHER shows that text"
        )
        for t in ("generic_error", "generic_warning")
    },
    # Schematic/board parity. KiCad reports these through its own
    # schematic_parity array, which PCB-PARITY already reads; should any also
    # arrive as violations, PCB-DRC-OTHER says so rather than dropping them.
    **{
        t: (
            "schematic/board parity, which KiCad reports through its own "
            "schematic_parity array and PCB-PARITY reads"
        )
        for t in (
            "duplicate_footprints",
            "extra_footprint",
            "footprint_filters_mismatch",
            "footprint_symbol_field_mismatch",
            "footprint_symbol_mismatch",
            "footprint_type_mismatch",
            "missing_footprint",
        )
    },
    # High-speed design intent. kforge has no length/impedance model yet, and
    # no gate that would own these.
    **{
        t: (
            "length, skew and differential-pair tuning; kforge has no "
            "high-speed model yet"
        )
        for t in (
            "diff_pair_gap_out_of_range",
            "diff_pair_uncoupled_length_too_long",
            "length_out_of_range",
            "missing_tuning_profile",
            "net_chain_return_path",  # KiCad 11's net chains, with the two below
            "net_chain_stub_length",
            "net_chain_tuning_profiles",
            "skew_out_of_range",
            "track_segment_length",
            "tuning_profile_track_geometries",
        )
    },
}

KNOWN = frozenset(OWNED) | frozenset(DEFERRED)


# Categories set to "ignore" in every project KiCad 10 creates (read from a
# project KiCad 10.0.3 wrote, 2026-12-06). An ignored category reports
# nothing, so each of these is a real gap in what DRC sees. They are not
# refused, because that would refuse every board made with KiCad's own
# settings; PCB-ARMED counts them in its evidence so the gap is stated.
# Anything else a gate owns, set to ignore, is a check someone switched off.
KICAD_IGNORES_BY_DEFAULT: dict[str, str] = {
    "missing_courtyard": "a footprint with no courtyard, which courtyards_overlap cannot then see",
    "track_not_centered_on_via": "a track that ends off the centre of its via",
}


def ignored_in(report: dict) -> frozenset[str]:
    """The categories KiCad says it left out of a DRC or ERC run."""
    return frozenset(c.get("key", "") for c in report.get("ignored_checks", []))


def owned_by(gate_id: str) -> frozenset[str]:
    """The categories this gate answers for."""
    return frozenset(t for t, g in OWNED.items() if g == gate_id)


def owner(violation_type: str) -> str | None:
    """The gate that owns this category, or None when nothing claims it -
    in which case PCB-DRC-OTHER reports it."""
    return OWNED.get(violation_type)


def placed(v: dict) -> tuple[tuple[float, float], ...]:
    """Where KiCad puts the first item a violation names that has a place,
    for a finding's `at`: millimetres on the page, the numbers the board
    file itself holds. Empty when the violation names no such item, as
    copper_sliver does not (PCB-DRC finds that one itself)."""
    for item in v.get("items", []):
        pos = item.get("pos")
        if isinstance(pos, dict) and "x" in pos and "y" in pos:
            return ((float(pos["x"]), float(pos["y"])),)
    return ()


def finding_key(vtype: str, about: str, digest: str) -> str:
    """The key a DRC finding is recorded and accepted under: its category,
    the nets or part its text names when it names any, and a fingerprint of
    its content.

    A violation that names nothing used to carry its position in KiCad's
    list in that middle slot. One unrelated violation ahead of it moved the
    position, and the override recorded against it stopped matching.
    The fingerprint already tells one from another.
    """
    return f"{vtype}:{about}:{digest}" if about else f"{vtype}:{digest}"


def violation_digest(vtype: str, v: dict) -> str:
    """A short fingerprint of one DRC violation's own content, for its
    override key: type, description and each item's description, so two
    distinct violations on the same parts or nets never share a key.

    The items are sorted first. KiCad lists a pair in whichever order its
    DRC met them, and that changes between runs on an unchanged pair: a
    re-sync that moved neither part listed U1 before R2, and the accepted
    silk_overlap:R2+U1 override stopped matching.
    """
    parts = [vtype, v.get("description", "")]
    parts += sorted(i.get("description", "") for i in v.get("items", []))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:8]
