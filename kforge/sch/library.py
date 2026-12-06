"""Standalone .kicad_sym symbol LIBRARY files - distinct from a
schematic's own (lib_symbols ...) cache (kforge.sch.read.load_sch). Same
node shape (kicad_sch's lib_symbols entries and a library file's top-level
symbols are structurally identical - only the root differs:
kicad_symbol_lib vs kicad_sch), but library files are what KLC-style
checks (kforge.gates.sym_klc) actually target.

root.all("symbol") only returns direct children, so it naturally yields
top-level symbols and never a nested sub-unit ("NAME_0_1") - no
special-casing needed, same reason kforge.sch.read.load_sch's sub_units
extraction works the same way.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from kforge.config import COPIES
from kforge.sexpr import parse

# .history/: editor/backup snapshots. -bak, .autosave: manual/editor
# backups. Mirrors kforge.cli.discover.EXCLUDE.
EXCLUDE = (".history", "-bak", ".autosave", *COPIES)


@dataclass
class LibrarySymbol:
    name: str
    properties: dict[str, str]
    has_fp_filters: bool
    unspecified_pins: tuple[str, ...] = ()  # pin numbers, across every unit


@dataclass
class SymbolLibrary:
    path: Path
    symbols: list[LibrarySymbol]


def load_symbol_library(path: Path) -> SymbolLibrary:
    root = parse(path.read_text())
    symbols = [
        LibrarySymbol(
            name=sym.atom(),
            properties=sym.properties(),
            has_fp_filters=_has_fp_filters(sym),
            unspecified_pins=_unspecified_pins(sym),
        )
        for sym in root.all("symbol")
    ]
    return SymbolLibrary(path=path, symbols=symbols)


def _unspecified_pins(sym) -> tuple[str, ...]:
    pins = [p for unit in sym.all("symbol") for p in unit.all("pin")] + sym.all("pin")
    return tuple(
        p.first("number").atom() if p.first("number") else "?"
        for p in pins
        if p.atoms() and p.atom() == "unspecified"
    )


def _has_fp_filters(sym) -> bool:
    """KiCad 6 onwards writes filters as a `ki_fp_filters` property; the bare
    `(fp_filters ...)` node is the older form. Either counts, if non-empty."""
    if sym.first("fp_filters") is not None:
        return True
    return bool(sym.properties().get("ki_fp_filters", "").strip())


def find_symbol_libraries(repo: Path) -> list[Path]:
    return sorted(
        p for p in repo.rglob("*.kicad_sym") if not any(x in str(p) for x in EXCLUDE)
    )
