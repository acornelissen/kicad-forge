"""End-to-end: run the full fab stage against the frozen T45 v6 corpus
board. The corpus is the only board where correct is known, bugs
included - so this asserts the run COMPLETES and that specific gates
report the outcomes we know to be true of that board. It does not
assert shippability: the corpus predates some fixes, and freezing its
exact failure list would couple tests to KiCad's DRC output.
"""

import pytest

from kforge.gates import run_stage
from kforge.gates.base import Context
from kforge.gates.src_live import FETCH_KEY


@pytest.mark.corpus
@pytest.mark.kicad
def test_fab_stage_completes_on_t45(t45, tmp_path):
    ctx = Context(
        repo=tmp_path,  # empty repo: no overrides, no CLAUDE.md
        sch=t45 / "EnlargerTimerv6.0.kicad_sch",
        pcb=t45 / "EnlargerTimerv6.0.kicad_pcb",
        extras={
            FETCH_KEY: lambda url, body: (_ for _ in ()).throw(
                AssertionError("smoke test must not hit the network")
            )
        },
    )
    results = {r.gate_id: r for r in run_stage(ctx, "fab")}

    # Every registered fab gate reported something:
    assert set(results) >= {
        "SCH-SUBUNIT",
        "SCH-NETCHECK",
        "SCH-PARITY",
        "PCB-ARMED",
        "PCB-SILK",
        "FAB-LAYERS",
        "FAB-ROT",
        "FAB-LAND",
        "SRC-LIVE",
        "HARNESS-SYNC",
    }
    # Known truths about T45 v6:
    assert results["SCH-SUBUNIT"].status == "pass"  # it ships; libs are sane
    assert results["PCB-ARMED"].status == "pass"  # min_connection = 0.25
    assert results["HARNESS-SYNC"].status == "na"  # no block, nothing to keep in step
    # SRC-LIVE ran against the injected fetch and failed loudly, not silently:
    assert results["SRC-LIVE"].status == "fail"
    # Every result carries evidence and origin:
    for r in results.values():
        assert r.evidence
        if r.status == "fail":
            assert r.origin
