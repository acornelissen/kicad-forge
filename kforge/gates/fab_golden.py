"""FAB-GOLDEN: every net the design document promised is whole.

Origin: SCH-GOLDEN deliberately tolerates a half-captured board so that
per-sheet capture has something to turn green. That tolerance must not survive
to the order. This gate runs at fab only, and refuses anything the golden
netlist still does not account for.
"""

from kforge.gates.base import Finding, finish, na
from kforge.gates.golden_common import evaluate, tally

BLOCKING = frozenset({"missing", "partial"})


class FabGolden:
    id = "FAB-GOLDEN"
    what = "every net in the golden netlist is complete"
    stages = frozenset({"fab"})
    origin = '"nothing ships half-wired"'

    def run(self, ctx):
        issues, why = evaluate(ctx)
        if issues is None:
            return na(self, why)
        findings = [
            Finding(key=i.key, detail=i.detail) for i in issues if i.kind in BLOCKING
        ]
        return finish(self, ctx, findings, f"board {why}: {tally(issues)}")
