"""PCB-DRC-OTHER: every DRC category no gate claims, reported rather than
discarded.

This gate exists so that the routing in kforge.gates.drc_types is fail-CLOSED.
Each other DRC gate asks that registry for the categories it owns; whatever
is left over arrives here and is reported. Nothing decides on its own that a
category is uninteresting, and a category KiCad adds in a future release
cannot widen the hole - it lands here, named, on the next run.

Origin: PCB-DRC and PCB-SILK each carried a private
allowlist of the categories they cared about and threw the rest away before
anyone looked. track_width was missing from one of them, so a board carrying
a 0.05mm track under its own 0.1mm rule passed. The
same sweep found 2 starved_thermal on a board whose thermal-relief RULE
kforge already checked, 25 silk_edge_clearance, and an invalid_outline, all
silent. KiCad 10 names 63 categories; kforge looked at eight.

A finding here is not a verdict on the board so much as an admission about
kforge: it says this defect is real to KiCad and kforge has no opinion on it
yet. Deferred categories carry the reason they are waiting. Both are
overridable per finding like anything else - you can always ship, you can
never ship quietly.
"""

from __future__ import annotations

from collections import Counter

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.gates.drc_types import (
    DEFERRED,
    KICAD_IGNORES_BY_DEFAULT,
    OWNED,
    ignored_in,
    placed,
    violation_digest,
)


def _note(vtype: str) -> str:
    """Why findings of this category are here, said once for all of them."""
    reason = DEFERRED.get(vtype)
    if reason:
        return f"{vtype}: no gate owns this category yet: {reason}"
    return (
        f"{vtype}: KiCad reports this category and no kforge gate has ever "
        "heard of it. Reported rather than dropped; triage it into "
        "kforge.gates.drc_types"
    )


class PcbDrcOther:
    id = "PCB-DRC-OTHER"
    what = "every other category KiCad's DRC reports, so that none is dropped unseen"
    stages = frozenset({"layout", "fab"})
    origin = (
        "Two private allowlists discarded 55 of KiCad's "
        "63 DRC categories unseen, one of which was track_width"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        try:
            report = ctx.drc_report()
        except ForgeError as e:
            return unchecked(self, f"kicad-cli unavailable: {e}")

        unclaimed = [
            v for v in report.get("violations", []) if v.get("type") not in OWNED
        ]
        findings = [
            Finding(
                key=f"{v.get('type')}:{violation_digest(v.get('type', ''), v)}",
                detail=v.get("description", "")[:140],
                at=placed(v),
            )
            for v in unclaimed
        ]
        # What KiCad says it skipped is the truth of the run. A category a
        # gate owns, skipped, with no "ignore" in the project file to explain
        # it, was switched off somewhere PCB-ARMED cannot see. One the file
        # does explain is PCB-ARMED's finding, and is not repeated here.
        stated = {k for k, v in ctx.load_pcb().severities.items() if v == "ignore"}
        for key in sorted(ignored_in(report) - stated - set(KICAD_IGNORES_BY_DEFAULT)):
            if key in OWNED:
                findings.append(
                    Finding(
                        key=f"ignored:{key}",
                        detail=(
                            f"KiCad ran DRC with {key} ignored, so {OWNED[key]} "
                            "saw none of it, and the project file does not say "
                            "why. Set its severity in Board Setup"
                        ),
                    )
                )
        counts = Counter(v.get("type") for v in unclaimed)
        breakdown = ", ".join(f"{t} {n}" for t, n in sorted(counts.items()))
        return finish(
            self,
            ctx,
            findings,
            breakdown or "no violations outside the categories kforge's gates own",
            notes=[_note(vtype) for vtype in sorted(counts)],
        )
