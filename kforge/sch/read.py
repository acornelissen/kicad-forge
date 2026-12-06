"""Read half of kforge/sch. The writer is kforge/sch/render.py."""

from __future__ import annotations

from dataclasses import dataclass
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
from kforge.sexpr import parse


@dataclass(frozen=True)
class LibSymbol:
    name: str
    sub_units: tuple[str, ...]


@dataclass
class SchSymbol:
    ref: str
    lib_id: str
    properties: dict[str, str]


@dataclass
class SchDocument:
    path: Path
    lib_symbols: list[LibSymbol]
    symbols: list[SchSymbol]


def load_sch(path: Path) -> SchDocument:
    root = parse(path.read_text())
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
        symbols.append(
            SchSymbol(
                ref=props.get("Reference", "?"),
                lib_id=lib_id_node.atom(),
                properties=props,
            )
        )
    return SchDocument(path=path, lib_symbols=libs, symbols=symbols)


def load_hierarchy(path: Path) -> list[SchDocument]:
    """The root sheet and every sheet below it, each file once. A sheet's
    file is found from its Sheetfile property, relative to its parent."""
    docs: list[SchDocument] = []
    seen: set[Path] = set()
    todo = [Path(path)]
    while todo:
        p = todo.pop(0).resolve()
        if p in seen or not p.exists():
            continue
        seen.add(p)
        docs.append(load_sch(p))
        for sheet in parse(p.read_text()).all("sheet"):
            child = sheet.properties().get("Sheetfile")
            if child:
                todo.append(p.parent / child)
    return docs


def to_design(doc: SchDocument | list[SchDocument]) -> Design:
    """Parts from one sheet, or from a whole hierarchy (load_hierarchy)."""
    docs = doc if isinstance(doc, list) else [doc]
    d = Design(source=docs[0].path, kind="sch")
    for s in (s for doc in docs for s in doc.symbols):
        if s.ref.startswith("#"):
            continue
        d.parts[s.ref] = Part(
            ref=s.ref,
            value=s.properties.get("Value"),
            mpn=pick(s.properties, MPN_KEYS),
            lcsc=lcsc_number(pick(s.properties, LCSC_KEYS), s.ref),
            manufacturer=pick(s.properties, MANUFACTURER_KEYS),
            footprint=s.properties.get("Footprint") or None,
        )
    return d
