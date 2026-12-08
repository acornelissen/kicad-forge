"""A KiCad sexpr netlist, read in full, and connectivity comparison.

kforge.model.from_netlist reads only nets, and strips the leading "/" from
their names. Rendering a schematic needs more: every component with its
library source, fields and sheet, and net names exactly as written, because
the "/" is what says a net is local to a sheet.

Two writers produce these files: `kicad-cli sch export netlist --format
kicadsexpr` and SKiDL. SKiDL omits pinfunction and pintype on some nodes;
nothing here reads them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.sexpr import Node, parse

# KiCad names a pin that is on no net "unconnected-(REF-PIN-PadN)".
UNCONNECTED_PREFIX = "unconnected-("

# Names a tool made up because nobody named the net: KiCad's Net-(D1-K),
# SKiDL's N$12. Only connectivity is compared for these, never the name.
_UNNAMED = re.compile(r"^(Net-\(.*\)|N\$\d+)$")

# Fields that the component already carries as its own attributes.
_STANDARD_FIELDS = {"Reference", "Value", "Footprint", "Datasheet", "Description"}


@dataclass(frozen=True)
class Component:
    ref: str
    value: str
    footprint: str
    lib: str
    part: str
    sheet: str  # "/" for the root, "/power/" for a sheet called power
    datasheet: str = ""
    description: str = ""
    fields: tuple[tuple[str, str], ...] = ()  # everything else, in order
    dnp: bool = False
    exclude_from_bom: bool = False
    exclude_from_board: bool = False
    # Where the part is in the drawn schematic, as KiCad writes it on the
    # part's footprint: the sheet symbols down to it, then its own symbol,
    # "/<sheet>/<symbol>". Empty unless KiCad's schematic editor wrote the
    # netlist: SKiDL's identifiers are its own and match no symbol.
    path: str = ""
    sheet_file: str = ""  # the file the part's sheet is drawn in


@dataclass(frozen=True)
class NetlistNet:
    name: str
    nodes: tuple[tuple[str, str], ...]  # (ref, pin), sorted

    @property
    def leaf(self) -> str:
        return self.name.rsplit("/", 1)[-1] if self.name.startswith("/") else self.name

    @property
    def is_unconnected(self) -> bool:
        return self.leaf.startswith(UNCONNECTED_PREFIX)

    @property
    def is_named(self) -> bool:
        return not _UNNAMED.match(self.leaf) and not self.is_unconnected


@dataclass
class Netlist:
    components: dict[str, Component] = field(default_factory=dict)
    nets: list[NetlistNet] = field(default_factory=list)
    source: str = ""

    def sheets(self) -> list[str]:
        """Every sheet path in use, parents before children, root first."""
        paths = {"/"}
        for c in self.components.values():
            parts = c.sheet.strip("/").split("/") if c.sheet != "/" else []
            for i in range(1, len(parts) + 1):
                paths.add("/" + "/".join(parts[:i]) + "/")
        return sorted(paths, key=lambda p: (p.count("/"), p))


def _text(node: Node | None, default: str = "") -> str:
    if node is None or not node.atoms():
        return default
    return node.atom()


# The tool KiCad's schematic editor names itself as in a netlist it writes.
_KICAD_TOOL = "Eeschema"


def _symbol_path(comp: Node, sheetpath: Node | None) -> str:
    """The sheet's identifiers, then the first of the part's own: a part of
    several units goes by its first unit, on a footprint as here."""
    own = comp.first("tstamps")
    first = own.atom().split()[:1] if own is not None and own.atoms() else []
    sheets = _text(sheetpath.first("tstamps")) if sheetpath is not None else ""
    if not first or not sheets.startswith("/") or not sheets.endswith("/"):
        return ""
    return sheets + first[0]


def _component(
    comp: Node, sheet_files: dict[str, str] | None = None, drawn: bool = False
) -> Component:
    ref = _text(comp.first("ref"))
    if not ref:
        raise ForgeError("netlist has a component with no ref")
    src = comp.first("libsource")
    if src is None:
        raise ForgeError(f"{ref}: no libsource, so no symbol to draw it with")
    fields = []
    datasheet, description = "", _text(comp.first("description"))
    fnode = comp.first("fields")
    for f in fnode.all("field") if fnode is not None else []:
        name = _text(f.first("name"))
        value = f.atom(0) if f.atoms() else ""
        if name == "Datasheet":
            datasheet = value
        elif name == "Description":
            description = value
        elif name not in _STANDARD_FIELDS:
            fields.append((name, value))
    flags = {_text(p.first("name")) for p in comp.all("property")}
    sheetpath = comp.first("sheetpath")
    sheet = _text(sheetpath.first("names"), "/") if sheetpath is not None else "/"
    if not sheet.startswith("/") or not sheet.endswith("/"):
        raise ForgeError(f"{ref}: sheet path {sheet!r} is not /.../")
    return Component(
        ref=ref,
        value=_text(comp.first("value")),
        footprint=_text(comp.first("footprint")),
        lib=_text(src.first("lib")),
        part=_text(src.first("part")),
        sheet=sheet,
        datasheet=datasheet if datasheet != "~" else "",
        description=description,
        fields=tuple(fields),
        dnp="dnp" in flags,
        exclude_from_bom="exclude_from_bom" in flags,
        exclude_from_board="exclude_from_board" in flags,
        path=_symbol_path(comp, sheetpath) if drawn else "",
        sheet_file=(sheet_files or {}).get(sheet, "") if drawn else "",
    )


def read_netlist(text: str, source: str = "") -> Netlist:
    root = parse(text)
    if root.head != "export":
        raise ForgeError(f"not a KiCad sexpr netlist: root is ({root.head} ...)")
    out = Netlist(source=source)
    design = root.first("design")
    drawn = design is not None and _text(design.first("tool")).startswith(_KICAD_TOOL)
    sheet_files = {}
    for sheet in design.all("sheet") if design is not None else []:
        block = sheet.first("title_block")
        if block is not None:
            sheet_files[_text(sheet.first("name"))] = _text(block.first("source"))
    comps = root.first("components")
    for comp in comps.all("comp") if comps is not None else []:
        c = _component(comp, sheet_files, drawn)
        if c.ref in out.components:
            raise ForgeError(f"{c.ref} appears twice in the netlist")
        out.components[c.ref] = c
    nets = root.first("nets")
    for net in nets.all("net") if nets is not None else []:
        name = _text(net.first("name"))
        if not name:
            raise ForgeError("netlist has a net with no name")
        nodes = tuple(
            sorted(
                (_text(nd.first("ref")), _text(nd.first("pin")))
                for nd in net.all("node")
            )
        )
        out.nets.append(NetlistNet(name=name, nodes=nodes))
    return out


def load_netlist_file(path: Path) -> Netlist:
    return read_netlist(path.read_text(), source=path.name)


def compare(expected: Netlist, actual: Netlist) -> list[str]:
    """Every way `actual` is not connected like `expected`. Empty means same.

    Components must match on ref, value, footprint and library source. Nets
    match on their set of (ref, pin) members; a named net must also keep its
    name. KiCad's unconnected-(...) nets are single pins on no net at all, so
    they are left out on both sides: which pins are free follows from every
    other net matching.
    """
    problems = []
    for ref in sorted(set(expected.components) | set(actual.components)):
        e, a = expected.components.get(ref), actual.components.get(ref)
        if e is None or a is None:
            problems.append(f"{ref}: only in {'actual' if e is None else 'expected'}")
            continue
        for attr in ("value", "footprint", "lib", "part"):
            if getattr(e, attr) != getattr(a, attr):
                problems.append(
                    f"{ref}: {attr} {getattr(e, attr)!r} became {getattr(a, attr)!r}"
                )

    def groups(nl: Netlist) -> dict[frozenset, NetlistNet]:
        return {frozenset(n.nodes): n for n in nl.nets if not n.is_unconnected}

    eg, ag = groups(expected), groups(actual)
    for nodes, net in sorted(eg.items(), key=lambda kv: kv[1].name):
        got = ag.get(nodes)
        if got is None:
            problems.append(
                f"net {net.name}: members {sorted(nodes)} not found together"
            )
        elif net.is_named and got.name != net.name:
            problems.append(f"net {net.name}: came back named {got.name}")
    for nodes, net in sorted(ag.items(), key=lambda kv: kv[1].name):
        if nodes not in eg:
            problems.append(
                f"net {net.name}: {sorted(nodes)} is not a net in the input"
            )
    return problems
