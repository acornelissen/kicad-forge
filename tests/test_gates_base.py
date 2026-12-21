from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.gates import shippable
from kforge.gates.base import CheckResult, Context, Finding, finish
from kforge.gates.overrides import Override


class FakeGate:
    id = "FAKE-GATE"
    stages = frozenset({"sch", "fab"})
    origin = "test"
    what = "a test stub"

    def __init__(self, findings):
        self._f = findings

    def run(self, ctx):
        return finish(self, ctx, self._f, evidence="checked 1 thing")


def ctx(**kw):
    return Context(repo=Path("."), **kw)


def test_finish_pass_when_clean():
    r = FakeGate([]).run(ctx())
    assert r.status == "pass" and r.findings == []


def test_finish_fail_with_findings():
    r = FakeGate([Finding("R7", "land mismatch")]).run(ctx())
    assert r.status == "fail"


def test_override_moves_finding_to_accepted():
    o = Override(gate="FAKE-GATE", key="R7", because="reasoned", date="2026-08-14")
    r = FakeGate([Finding("R7", "land mismatch")]).run(ctx(overrides=[o]))
    assert r.status == "pass"
    assert [f.key for f in r.accepted] == ["R7"]


def test_override_other_gate_does_not_match():
    o = Override(gate="OTHER", key="R7", because="no", date="2026-08-14")
    r = FakeGate([Finding("R7", "x")]).run(ctx(overrides=[o]))
    assert r.status == "fail"


def test_ctx_extra_returns_stored_value():
    c = ctx(extras={"widget_endpoint": "https://example.test"})
    assert c.extra("widget_endpoint") == "https://example.test"


def test_ctx_extra_missing_key_returns_default():
    c = ctx()
    assert c.extra("nope") is None
    assert c.extra("nope", "fallback") == "fallback"


def test_ctx_extra_two_gates_use_independent_keys():
    # A third, fourth, Nth gate-specific hook is a new key in the same
    # dict, never a new Context field - this is the whole point of the
    # extension point.
    c = ctx(extras={"gate_a_hook": 1, "gate_b_hook": "two"})
    assert c.extra("gate_a_hook") == 1
    assert c.extra("gate_b_hook") == "two"


def test_shippable():
    assert shippable([CheckResult("A", "pass", "", ""), CheckResult("B", "na", "", "")])
    assert not shippable([CheckResult("A", "fail", "", "")])


def test_ctx_load_pcb_caches_across_calls(tmp_path, monkeypatch):
    (tmp_path / "b.kicad_pcb").write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'
    )
    from kforge.gates import base

    calls = []
    real_load_pcb = base.load_pcb
    monkeypatch.setattr(
        base, "load_pcb", lambda path: (calls.append(path), real_load_pcb(path))[1]
    )

    c = ctx(pcb=tmp_path / "b.kicad_pcb")
    first = c.load_pcb()
    second = c.load_pcb()

    assert first is second
    assert len(calls) == 1


def test_ctx_load_sch_caches_across_calls(tmp_path, monkeypatch):
    (tmp_path / "s.kicad_sch").write_text("(kicad_sch (version 20241229))")
    from kforge.gates import base

    calls = []
    real_load_sch = base.load_sch
    monkeypatch.setattr(
        base, "load_sch", lambda path: (calls.append(path), real_load_sch(path))[1]
    )

    c = ctx(sch=tmp_path / "s.kicad_sch")
    first = c.load_sch()
    second = c.load_sch()

    assert first is second
    assert len(calls) == 1


def test_drc_report_is_memoized_across_gates(tmp_path, monkeypatch):
    """A stage shares one Context, and every DRC-consuming gate wants the
    same report. drc_json shells out to kicad-cli and runs a full DRC, so
    calling it once per gate ran it three times on the same board before
    this - and the whole point of routing more categories to more gates is
    that a gate costs nothing to add."""
    import kforge.gates.base as mod

    calls = []

    def counting(pcb):
        calls.append(pcb)
        return {"violations": [], "unconnected_items": []}

    monkeypatch.setattr(mod, "drc_json", counting)
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    ctx = Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")
    first = ctx.drc_report()
    second = ctx.drc_report()
    assert first is second
    assert len(calls) == 1


def test_drc_report_does_not_memoize_a_failure(tmp_path, monkeypatch):
    """kicad-cli missing is a condition of the environment, not a fact
    about the board. Caching the exception would make one early failure
    permanent for the rest of the run."""
    import kforge.gates.base as mod

    calls = []

    def failing(pcb):
        calls.append(pcb)
        raise ForgeError("kicad-cli not found")

    monkeypatch.setattr(mod, "drc_json", failing)
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    ctx = Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")
    for _ in range(2):
        with pytest.raises(ForgeError):
            ctx.drc_report()
    assert len(calls) == 2
