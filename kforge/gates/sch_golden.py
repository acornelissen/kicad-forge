"""SCH-GOLDEN: the board is wired the way the design document says.

Origin: ERC and SCH-NETCHECK both pass on a board whose SPI clock is wired to
the wrong side of its series resistor. Presence of a net proves nothing about
which pins are on it.

This gate refuses WRONG connections only: a pin on a net it was never listed
for, a member that could mean two pins, a pin declared no-connect that is
wired. It stays silent about nets that are merely not captured yet, because a
golden net spans sheets and a board captured one sheet at a time would fail
from the first commit to the last. FAB-GOLDEN is where completeness is
demanded.
"""

from kforge.gates.base import Finding, finish, na
from kforge.gates.golden_common import evaluate, tally

# Kinds that mean something is wired wrongly, as opposed to not yet wired.
BLOCKING = frozenset({"short", "ambiguous", "no-connect"})


class SchGolden:
    id = "SCH-GOLDEN"
    what = "the schematic is wired the way the golden netlist says"
    stages = frozenset({"sch", "layout", "fab"})
    origin = '"a net existing does not prove the right pins are on it"'

    def run(self, ctx):
        issues, why = evaluate(ctx)
        if issues is None:
            return na(self, why)
        findings = [
            Finding(key=i.key, detail=i.detail) for i in issues if i.kind in BLOCKING
        ]
        return finish(self, ctx, findings, f"board {why}: {tally(issues)}")
