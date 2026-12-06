"""A check switched off is not a check that passed.

KiCad lets a project set any DRC or ERC category to "ignore", and an ignored
category reports nothing. PCB-ARMED looked for three such categories. With
clearance, shorting_items, unconnected_items, track_width and
connection_width set to ignore, eleven real violations became a pass and
PCB-ARMED passed too.
"""

import json

import pytest

from kforge.gates.base import Context
from kforge.gates.drc_types import KICAD_IGNORES_BY_DEFAULT, OWNED
from kforge.gates.erc import FabErc, SchErc
from kforge.gates.pcb_armed import PcbArmed
from kforge.gates.pcb_drc_other import PcbDrcOther

RULES = {
    "min_connection": 0.25,
    "min_track_width": 0.2,
    "min_hole_to_hole": 0.25,
    "min_clearance": 0.2,
    "min_resolved_spokes": 2,
}


def _board(tmp_path, severities):
    (tmp_path / "b.kicad_pcb").write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'
    )
    settings = {"rules": RULES, "rule_severities": severities}
    (tmp_path / "b.kicad_pro").write_text(
        json.dumps({"board": {"design_settings": settings}})
    )
    return Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")


COPPER = [
    "clearance",
    "shorting_items",
    "unconnected_items",
    "track_width",
    "connection_width",
]


def test_the_reported_case_copper_checks_ignored_is_refused(tmp_path):
    ctx = _board(tmp_path, dict.fromkeys(COPPER, "ignore"))
    r = PcbArmed().run(ctx)
    assert r.status == "fail"
    assert sorted(f.key for f in r.findings) == sorted(COPPER)
    assert "PCB-DRC never sees" in r.findings[0].detail


@pytest.mark.parametrize("category", sorted(set(OWNED) - set(KICAD_IGNORES_BY_DEFAULT)))
def test_any_category_a_gate_owns_must_not_be_ignored(tmp_path, category):
    r = PcbArmed().run(_board(tmp_path, {category: "ignore"}))
    assert [f.key for f in r.findings] == [category]
    assert OWNED[category] in r.findings[0].detail


def test_what_kicad_itself_leaves_off_in_a_new_project_is_not_a_finding(tmp_path):
    """missing_courtyard and track_not_centered_on_via are "ignore" in every
    project KiCad 10 creates. Refusing them would refuse every board; they
    are counted in the evidence, so the gap is stated, not hidden."""
    r = PcbArmed().run(
        _board(tmp_path, dict.fromkeys(KICAD_IGNORES_BY_DEFAULT, "ignore"))
    )
    assert r.status == "pass"
    assert "2 left off by KiCad's own default" in r.evidence
    assert set(KICAD_IGNORES_BY_DEFAULT) == {
        "missing_courtyard",
        "track_not_centered_on_via",
    }


def test_a_warning_or_error_severity_is_armed(tmp_path):
    r = PcbArmed().run(
        _board(tmp_path, {"clearance": "error", "silk_overlap": "warning"})
    )
    assert r.status == "pass"


def test_an_ignored_category_can_be_accepted_with_a_reason(tmp_path):
    from kforge.gates.overrides import Override

    ctx = _board(tmp_path, {"lib_footprint_mismatch": "ignore"})
    ctx.overrides = [
        Override(
            gate="PCB-ARMED",
            key="lib_footprint_mismatch",
            because="footprints edited on purpose, rev B",
            date="2026-12-06",
        )
    ]
    r = PcbArmed().run(ctx)
    assert r.status == "pass" and [f.key for f in r.accepted] == [
        "lib_footprint_mismatch"
    ]


def _report(*ignored):
    return {
        "violations": [],
        "ignored_checks": [{"key": k, "description": k} for k in ignored],
    }


def _with_drc(ctx, report):
    ctx._drc = report
    return ctx


def test_a_check_kicad_ran_ignored_that_the_project_does_not_explain_is_refused(
    tmp_path,
):
    """What KiCad says it skipped is the truth of the run. If that names a
    category a gate owns and the project file does not, something outside
    the file switched it off, and nothing else would say so."""
    ctx = _with_drc(
        _board(tmp_path, {}), _report("clearance", *KICAD_IGNORES_BY_DEFAULT)
    )
    r = PcbDrcOther().run(ctx)
    assert [f.key for f in r.findings] == ["ignored:clearance"]
    assert "PCB-DRC" in r.findings[0].detail


def test_an_ignore_the_project_file_states_is_pcb_armeds_finding_alone(tmp_path):
    ctx = _with_drc(_board(tmp_path, {"clearance": "ignore"}), _report("clearance"))
    assert PcbDrcOther().run(ctx).status == "pass"
    assert [f.key for f in PcbArmed().run(ctx).findings] == ["clearance"]


def test_an_ignored_category_no_gate_owns_is_left_alone(tmp_path):
    ctx = _with_drc(_board(tmp_path, {}), _report("footprint_type_mismatch"))
    assert PcbDrcOther().run(ctx).status == "pass"


SCH = "(kicad_sch (version 20260306))"
KICAD_ERC_DEFAULTS = (
    "single_global_label",
    "four_way_junction",
    "simulation_model_issue",
    "footprint_filter",
)


def _erc(tmp_path, *ignored):
    (tmp_path / "b.kicad_sch").write_text(SCH)
    ctx = Context(repo=tmp_path, sch=tmp_path / "b.kicad_sch")
    ctx._erc = {
        "sheets": [],
        "ignored_checks": [{"key": k, "description": k} for k in ignored],
    }
    return ctx


def test_an_erc_check_switched_off_is_refused_at_the_sch_stage(tmp_path):
    r = SchErc().run(_erc(tmp_path, "pin_not_connected", "power_pin_not_driven"))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == [
        "ignored:pin_not_connected",
        "ignored:power_pin_not_driven",
    ]
    # The count of violations is not thrown off by the checks that are off.
    assert r.evidence == (
        "0 ERC violations, 0 refused, 0 tolerated, 2 check(s) switched off"
    )


def test_the_erc_checks_kicad_leaves_off_by_default_are_not_findings(tmp_path):
    assert SchErc().run(_erc(tmp_path, *KICAD_ERC_DEFAULTS)).status == "pass"


def test_fab_erc_refuses_its_own_check_being_switched_off(tmp_path):
    """FAB-ERC exists for one category, a label on a single pin. Ignoring
    that one switches the whole gate off."""
    r = FabErc().run(_erc(tmp_path, "isolated_pin_label", "pin_not_connected"))
    assert [f.key for f in r.findings] == ["ignored:isolated_pin_label"]
