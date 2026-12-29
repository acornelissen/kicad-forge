from kforge import ForgeError
from kforge.gates.base import (
    UNCHECKED,
    UNCHECKED_KEY,
    CheckResult,
    Context,
    Finding,
    could_not_check,
    current_key,
)
from kforge.gates.overrides import Override

STAGES = ("sch", "layout", "fab")

# The evidence of a gate that raised instead of finishing its check.
RAISED = "gate raised an error"
RAISED_KEY = "error"


def all_gates() -> list:
    """Import inside the function so each gate module registers as it
    lands, and so a syntax error in one gate names itself at run time."""
    from kforge.gates.erc import FabErc, SchErc
    from kforge.gates.fab_dfm import FabDfm
    from kforge.gates.fab_fiducial import FabFiducial
    from kforge.gates.fab_flex import FabFlex
    from kforge.gates.fab_golden import FabGolden
    from kforge.gates.fab_impedance import FabImpedance
    from kforge.gates.fab_land import FabLand
    from kforge.gates.fab_layers import FabLayers
    from kforge.gates.fab_package import FabPackage
    from kforge.gates.fab_panel import FabPanel
    from kforge.gates.fab_rot import FabRot
    from kforge.gates.fab_stackup import FabStackup
    from kforge.gates.fab_tabs import FabTabs
    from kforge.gates.fp_klc import FpKlc
    from kforge.gates.harness_sync import HarnessSync
    from kforge.gates.pcb_ampacity import PcbAmpacity
    from kforge.gates.pcb_armed import PcbArmed
    from kforge.gates.pcb_body import PcbBody
    from kforge.gates.pcb_cpl import PcbCpl
    from kforge.gates.pcb_cutout import PcbCutout
    from kforge.gates.pcb_drc import PcbDrc
    from kforge.gates.pcb_drc_other import PcbDrcOther
    from kforge.gates.pcb_escape import PcbEscape
    from kforge.gates.pcb_lib import PcbLib
    from kforge.gates.pcb_mating import PcbMating
    from kforge.gates.pcb_outline import PcbOutline
    from kforge.gates.pcb_parity import PcbParity
    from kforge.gates.pcb_place import PcbPlace
    from kforge.gates.pcb_plane import PcbPlane
    from kforge.gates.pcb_silk import PcbSilk
    from kforge.gates.pcb_viapad import PcbViapad
    from kforge.gates.pcb_zonefill import PcbZonefill
    from kforge.gates.sch_datasheet import SchDatasheet
    from kforge.gates.sch_golden import SchGolden
    from kforge.gates.sch_netcheck import SchNetcheck
    from kforge.gates.sch_parity import SchParity
    from kforge.gates.sch_subunit import SchSubunit
    from kforge.gates.src_live import SrcLive
    from kforge.gates.sym_klc import SymKlc

    return [
        SchSubunit(),
        SchNetcheck(),
        SchGolden(),
        SchErc(),
        SchDatasheet(),
        SchParity(),
        SymKlc(),
        PcbArmed(),
        PcbCpl(),
        PcbOutline(),
        PcbSilk(),
        PcbDrc(),
        PcbDrcOther(),
        PcbEscape(),
        PcbLib(),
        PcbMating(),
        PcbBody(),
        PcbCutout(),
        PcbParity(),
        PcbPlace(),
        PcbPlane(),
        PcbAmpacity(),
        PcbViapad(),
        PcbZonefill(),
        FpKlc(),
        FabDfm(),
        FabFlex(),
        FabLayers(),
        FabPanel(),
        FabTabs(),
        FabFiducial(),
        FabRot(),
        FabStackup(),
        FabImpedance(),
        FabLand(),
        FabGolden(),
        FabPackage(),
        FabErc(),
        SrcLive(),
        HarnessSync(),
    ]


def what(gate) -> str:
    """What a gate checks, in a line, for `kforge gate --list`. Its origin
    says why it exists; this says what a pass means."""
    return gate.what


def run_stage(ctx: Context, stage: str) -> list[CheckResult]:
    if stage not in STAGES:
        raise ForgeError(f"unknown stage {stage!r}; stages are {STAGES}")
    results = []
    for g in all_gates():
        if stage not in g.stages:
            continue
        try:
            results.append(g.run(ctx))
        except ForgeError as e:
            # One gate raising must never take down the other nine: a
            # gate-level ForgeError becomes a fail result for that gate
            # alone, so the stage still finishes and still prints a
            # SHIPPABLE / NOT SHIPPABLE line.
            results.append(
                CheckResult(
                    gate_id=g.id,
                    status="fail",
                    origin=g.origin,
                    evidence=RAISED,
                    findings=[Finding(key=RAISED_KEY, detail=str(e))],
                )
            )
    return results


def refused(result: CheckResult) -> bool:
    """The gate did not look: it could not make its check, or it raised."""
    return result.evidence in (RAISED, UNCHECKED)


def is_refusal_key(key: str) -> bool:
    """A key no accept can be recorded against: a gate that raised, could
    not check, or could not check one thing among those it did."""
    return key == RAISED_KEY or could_not_check(key)


def shippable(results: list[CheckResult]) -> bool:
    """Nothing refused, and something was checked. A stage where every gate
    was n/a looked at nothing, and has no verdict to give."""
    return any(r.status == "pass" for r in results) and not any(
        r.status == "fail" for r in results
    )


def dead_overrides(
    overrides: list[Override], results: list[CheckResult]
) -> list[Override]:
    """Board-scoped overrides that matched no finding on this run, among
    the gates that looked at the board: a gate that was NA, raised, could
    not check, or is not in this stage proves nothing about its overrides. A repo-wide
    override (no board) can be live on a board this run did not gate, so
    one run cannot call it dead; in a repo of several boards each of them
    printed as dead on every board but the one it was written for.

    A dead override is clutter, not a defect, so it is reported, never
    failed: it waits to accept an unrelated violation that happens to land
    on its key, and it hides how many real exceptions a board carries.
    """
    ran = {r.gate_id for r in results if r.status != "na" and not refused(r)}
    matched = {(r.gate_id, f.key) for r in results for f in r.accepted}
    # An accept for a thing this run could not check has proved nothing.
    matched |= {
        (r.gate_id, f.key.removeprefix(UNCHECKED_KEY + ":"))
        for r in results
        for f in r.findings
        if could_not_check(f.key)
    }
    return [
        o
        for o in overrides
        if o.board and o.gate in ran and (o.gate, current_key(o.key)) not in matched
    ]
