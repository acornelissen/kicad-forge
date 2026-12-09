"""Netlist -> Design. Replaces IDEN45's netcheck.py regex with the real
parser; the corpus characterisation test in tests/test_from_netlist.py
proves the two agree."""

from __future__ import annotations

import tempfile
from pathlib import Path

from kforge import ForgeError
from kforge.model import Design, Net
from kforge.sexpr import parse


def parse_netlist(text: str) -> dict[str, Net]:
    root = parse(text)
    nets: dict[str, Net] = {}
    nets_node = root.first("nets")
    if nets_node is None:
        return nets
    for net in nets_node.all("net"):
        name_node = net.first("name")
        if name_node is None:
            raise ForgeError("netlist has a <net> with no <name>: malformed netlist")
        name = name_node.atom().lstrip("/")
        nodes = tuple(
            sorted(
                (nd.first("ref").atom(), nd.first("pin").atom())
                for nd in net.all("node")
            )
        )
        nets[name] = Net(
            name=name, nodes=nodes, functions=_functions(net), types=_types(net)
        )
    return nets


def _types(net) -> tuple[tuple[str, str, str], ...]:
    """(ref, pin, pin type) for every node the netlist types. KiCad adds
    "+no_connect" to the type of a pin marked so; only the type is kept."""
    out = []
    for nd in net.all("node"):
        kind = nd.first("pintype")
        if kind is None or not kind.atoms():
            continue
        out.append(
            (nd.first("ref").atom(), nd.first("pin").atom(), kind.atom().split("+")[0])
        )
    return tuple(sorted(out))


def _functions(net) -> tuple[tuple[str, str, str], ...]:
    """(ref, pin, pin name) for every node whose symbol names its pin.

    KiCad writes the name as "<name>_<pin number>" - CC1_A5, 3V3_2, IO9_10 -
    so the node's own pin number comes off the end. Only that exact suffix:
    a pin genuinely named "2A" on pin 5 reads "2A_5" and must stay "2A".
    """
    out = []
    for nd in net.all("node"):
        fn = nd.first("pinfunction")
        if fn is None:
            continue
        ref = nd.first("ref").atom()
        pin = nd.first("pin").atom()
        name = fn.atom()
        suffix = f"_{pin}"
        name = name.removesuffix(suffix)
        out.append((ref, pin, name))
    return tuple(sorted(out))


def load_netlist(path: Path) -> Design:
    return Design(source=path, kind="netlist", nets=parse_netlist(path.read_text()))


def netlist_from_sch(sch: Path) -> Design:
    from kforge.kicad import export_netlist

    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "sch.net"
        export_netlist(sch, out)
        nets = parse_netlist(out.read_text())
    return Design(source=sch, kind="netlist", nets=nets)
