"""PCB-LIB and PCB-DRC-OTHER: the two gates that close the fail-open hole."""

import pytest

from kforge import ForgeError
from kforge.gates.base import Context
from kforge.gates.pcb_drc_other import PcbDrcOther
from kforge.gates.pcb_lib import PcbLib

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'


def _board(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    return tmp_path / "b.kicad_pcb"


def _mismatch(footprint, library, ref):
    return {
        "type": "lib_footprint_mismatch",
        "description": (
            f"Footprint '{footprint}' does not match copy in library '{library}'"
        ),
        "items": [{"description": f"Footprint {ref}", "pos": {"x": 1.0, "y": 2.0}}],
    }


def _patch(monkeypatch, report):
    from kforge.gates import base

    monkeypatch.setattr(base, "drc_json", lambda pcb: report)


def test_lib_na_without_pcb(tmp_path):
    assert PcbLib().run(Context(repo=tmp_path)).status == "na"


def test_lib_passes_a_board_whose_footprints_match(tmp_path, monkeypatch):
    _patch(monkeypatch, {"violations": [], "unconnected_items": []})
    r = PcbLib().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "pass"


def test_lib_keys_one_finding_per_footprint_not_per_placement(tmp_path, monkeypatch):
    """The measurement that decided this gate's shape. L45 v3 raises 81
    lib_footprint_mismatch violations from TWO footprints; 67Back raises 63
    from 15. The mismatch is a property of the footprint, not of each part
    placed with it, so keying per placement would demand 81 override entries
    to say one thing - and nobody writes 81, they stop running the gate."""
    report = {
        "violations": [
            _mismatch("C_1206_3216Metric", "Capacitor_SMD", f"C{i}") for i in range(80)
        ]
        + [_mismatch("JST_XH_S3B", "Connector_JST", "J1")],
        "unconnected_items": [],
    }
    _patch(monkeypatch, report)
    r = PcbLib().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    keys = [f.key for f in r.findings]
    assert keys == [
        "Capacitor_SMD:C_1206_3216Metric",
        "Connector_JST:JST_XH_S3B",
    ]
    assert "80" in r.findings[0].detail  # the count it stands for


def test_lib_refuses_when_kicad_cli_is_unavailable(tmp_path, monkeypatch):
    # This was once n/a: a gate that could not look must not
    # count toward a green verdict.
    from kforge.gates import base

    def unavailable(pcb):
        raise ForgeError("kicad-cli not found")

    monkeypatch.setattr(base, "drc_json", unavailable)
    r = PcbLib().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["unchecked"]
    assert "kicad-cli" in r.findings[0].detail


def test_other_reports_a_category_no_gate_claims(tmp_path, monkeypatch):
    """The fail-closed guarantee. A category KiCad adds tomorrow, that no
    gate has ever heard of, must not arrive as silence."""
    report = {
        "violations": [
            {
                "type": "a_category_kicad_has_not_invented_yet",
                "description": "something kforge has never seen",
                "items": [],
            }
        ],
        "unconnected_items": [],
    }
    _patch(monkeypatch, report)
    r = PcbDrcOther().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    assert r.findings[0].key.startswith("a_category_kicad_has_not_invented_yet:")
    (note,) = r.notes  # said once for the category, not on each finding
    assert note.startswith("a_category_kicad_has_not_invented_yet: ")
    assert "no kforge gate has ever heard of it" in note
    assert "drc_types" in note  # where to triage it


def test_other_reports_a_deferred_category_with_its_reason(tmp_path, monkeypatch):
    """Deferred means kforge has no opinion yet, never that kforge ignores it.
    The result carries the reason, once, so the reader can judge it."""
    report = {
        "violations": [
            {
                "type": "invalid_outline",
                "description": "Board has malformed outline",
                "items": [],
            }
        ],
        "unconnected_items": [],
    }
    _patch(monkeypatch, report)
    r = PcbDrcOther().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    assert r.findings[0].detail == "Board has malformed outline"
    (note,) = r.notes
    assert note.startswith("invalid_outline: ") and "PCB-OUTLINE" in note


def test_other_stays_quiet_about_categories_that_have_an_owner(tmp_path, monkeypatch):
    """Every owned category is reported by its own gate. This one repeating
    them would double every finding on the board."""
    report = {
        "violations": [
            {"type": "shorting_items", "description": "short", "items": []},
            {"type": "silk_over_copper", "description": "silk", "items": []},
            {"type": "lib_footprint_mismatch", "description": "lib", "items": []},
        ],
        "unconnected_items": [],
    }
    _patch(monkeypatch, report)
    r = PcbDrcOther().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "pass"


@pytest.mark.corpus
@pytest.mark.kicad
def test_corpus_lib_collapses_a_real_board(corpus):
    """Against the real file: L45 v3's 81 violations are two footprints."""
    board = next(corpus.rglob("LED Sourcev3.kicad_pcb"), None)
    if board is None:
        pytest.skip("L45 v3 not in this corpus")
    r = PcbLib().run(Context(repo=board.parent, pcb=board))
    assert r.status == "fail"
    assert len(r.findings) < 5, [f.key for f in r.findings]
