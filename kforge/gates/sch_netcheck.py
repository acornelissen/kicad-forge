import re

from kforge import ForgeError
from kforge.config import CONFIG, load_repo_toml
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.gates.golden_common import golden_board

# KiCad auto-names every genuinely-unconnected pin's synthetic net
# "unconnected-(REF-PIN-PadN)" - these are designer-declared no-connects
# (an explicit no_connect symbol in the schematic), not the "wired
# something wrong" bug class this gate exists to catch. Confirmed against
# the real T45 corpus board's exported netlist: 14 nets, all matching
# this exact prefix.
_NO_CONNECT_RE = re.compile(r"^unconnected-\(")


def _required_nets(repo) -> list[str]:
    data = load_repo_toml(repo, CONFIG)
    return list(data.get("netcheck", {}).get("require", []))


class SchNetcheck:
    id = "SCH-NETCHECK"
    what = "no net is left with one pin, and each net kforge.toml requires exists"
    stages = frozenset({"sch", "layout", "fab"})
    origin = '"ERC passing does not prove connectivity"'

    def run(self, ctx: Context):
        if ctx.sch is None:
            return na(self, "no schematic")
        try:
            design = ctx.netlist()
        except ForgeError as e:
            return unchecked(self, f"netlist export unavailable: {e}")

        required = _required_nets(ctx.repo)
        # A single-pin net the golden netlist names is partial capture: its
        # other members are on sheets not drawn yet, and FAB-GOLDEN demands
        # it whole before ordering. Matched on the leaf, as SCH-GOLDEN does.
        board = golden_board(ctx)
        golden_names = set(board.nets) if board else set()
        findings = []
        total_nodes = 0
        declared_no_connects = 0
        awaiting = 0
        for net in design.nets.values():
            total_nodes += len(net.nodes)
            if len(net.nodes) < 2:
                if _NO_CONNECT_RE.match(net.name):
                    declared_no_connects += 1
                    continue
                if net.name.rsplit("/", 1)[-1] in golden_names:
                    awaiting += 1
                    continue
                findings.append(
                    Finding(key=net.name, detail="net has fewer than 2 nodes")
                )
        present = 0
        for name in required:
            if name in design.nets:
                present += 1
            else:
                findings.append(
                    Finding(key=name, detail="required net missing from netlist")
                )

        return finish(
            self,
            ctx,
            findings,
            f"{len(design.nets)} nets, {total_nodes} nodes, "
            f"{present} required nets present, "
            f"{declared_no_connects} declared no-connects skipped, "
            f"{awaiting} awaiting capture",
        )
