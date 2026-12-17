"""Read half of kforge/sch. The writer is kforge/sch/render.py."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from kforge.model import (
    LCSC_KEYS,
    MANUFACTURER_KEYS,
    MPN_KEYS,
    Design,
    Part,
    lcsc_number,
    pick,
)
from kforge.sexpr import parse_file


@dataclass(frozen=True)
class LibSymbol:
    name: str
    sub_units: tuple[str, ...]


@dataclass
class SchSymbol:
    ref: str
    lib_id: str
    properties: dict[str, str]
    # The symbol's reference at each sheet path it is placed at, from its
    # instances block: {"/<root uuid>/<sheet uuid>": "R101"}.
    instances: dict[str, str] = field(default_factory=dict)
    # Every reference the symbol has in the design it was loaded as part
    # of (load_hierarchy): one for each placement of its sheet. A sheet
    # read alone has only its Reference property.
    refs: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.refs:
            self.refs = (self.ref,)


@dataclass
class SchDocument:
    path: Path
    lib_symbols: list[LibSymbol]
    symbols: list[SchSymbol]


def load_sch(path: Path) -> SchDocument:
    root = parse_file(path)
    libs: list[LibSymbol] = []
    lib_node = root.first("lib_symbols")
    if lib_node is not None:
        for sym in lib_node.all("symbol"):
            subs = tuple(s.atom() for s in sym.all("symbol"))
            libs.append(LibSymbol(name=sym.atom(), sub_units=subs))
    symbols: list[SchSymbol] = []
    for sym in root.all("symbol"):
        lib_id_node = sym.first("lib_id")
        if lib_id_node is None:
            continue
        props = sym.properties()
        instances = {
            path.atom(): ref.atom()
            for block in sym.all("instances")
            for project in block.all("project")
            for path in project.all("path")
            if (ref := path.first("reference")) is not None
        }
        symbols.append(
            SchSymbol(
                ref=props.get("Reference", "?"),
                lib_id=lib_id_node.atom(),
                properties=props,
                instances=instances,
            )
        )
    return SchDocument(path=path, lib_symbols=libs, symbols=symbols)


def load_hierarchy(path: Path) -> list[SchDocument]:
    """The root sheet and every sheet below it, each file once. A sheet's
    file is found from its Sheetfile property, relative to its parent.

    One file can be placed as several sheets: two channels drawn once.
    KiCad keeps each placement's references in the symbol's instances,
    keyed by the sheet path from the root, and the Reference property
    holds only one of them. Each symbol's `refs` is its reference at every
    place this hierarchy puts its file."""
    docs: dict[Path, SchDocument] = {}
    placed: dict[Path, list[str]] = {}
    root = Path(path).resolve()
    todo: list[tuple[Path, str]] = [(root, "")]
    while todo:
        p, at = todo.pop(0)
        if not p.exists():
            continue
        tree = parse_file(p)
        if p == root:
            uuid = tree.first("uuid")
            at = f"/{uuid.atom()}" if uuid is not None else ""
        placed.setdefault(p, []).append(at)
        if p in docs:
            continue  # a second placement: its sheets were already queued
        docs[p] = load_sch(p)
        for sheet in tree.all("sheet"):
            child = sheet.properties().get("Sheetfile")
            uuid = sheet.first("uuid")
            if child:
                below = f"{at}/{uuid.atom()}" if uuid is not None else at
                todo.append(((p.parent / child).resolve(), below))
    for p, doc in docs.items():
        for s in doc.symbols:
            refs = [s.instances[at] for at in placed[p] if at in s.instances]
            s.refs = tuple(dict.fromkeys(refs)) or (s.ref,)
    return list(docs.values())


def to_design(doc: SchDocument | list[SchDocument]) -> Design:
    """Parts from one sheet, or from a whole hierarchy (load_hierarchy)."""
    docs = doc if isinstance(doc, list) else [doc]
    d = Design(source=docs[0].path, kind="sch")
    placed = ((sym, ref) for doc in docs for sym in doc.symbols for ref in sym.refs)
    for s, ref in placed:
        if ref.startswith("#"):
            continue
        d.parts[ref] = Part(
            ref=ref,
            value=s.properties.get("Value"),
            mpn=pick(s.properties, MPN_KEYS),
            lcsc=lcsc_number(pick(s.properties, LCSC_KEYS), ref),
            manufacturer=pick(s.properties, MANUFACTURER_KEYS),
            footprint=s.properties.get("Footprint") or None,
        )
    return d
