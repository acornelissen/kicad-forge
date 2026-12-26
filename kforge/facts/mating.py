"""Which parts something mates with: a card, a cable, a plug.

A microSD socket takes a card through its opening; an FPC connector takes
a cable; a USB receptacle takes a plug. Nothing on a board says so, so
DRC, courtyards and every gate passed dyad.ink's main with a capacitor in
front of the microSD socket's opening (2026-10-17). PCB-MATING holds each
such part to a rule area that keeps parts out of its path.

One file for each part, named for its manufacturer and MPN
(kforge.facts.identity), in the shipped store (kforge/facts/mating/) or a
board repo's own kforge.facts/mating/:

    # kforge/facts/mating/Molex__1040310811.toml
    manufacturer = "Molex"
    mpn = "1040310811"
    lcsc = "C585350"
    what = "a microSD card"
    source = "Molex sales drawing SD-104031-001, sheet 1: microSD card socket, push-pull"
    verified_on = "2026-12-17"

`what` is what goes into the part, as the finding names it. Parts on
KiCad's own Connector_Card, Connector_USB and Connector_FFC-FPC footprints
need no fact.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.facts.identity import (
    IDENTITY_KEYS,
    FactIndex,
    Makers,
    PartId,
    load_index,
    load_makers,
    read_part_id,
)

# KiCad's own libraries of parts something mates with, by footprint
# library: a card, a USB plug, a flat cable.
KICAD_LIBRARIES = {
    "Connector_Card": "a card",
    "Connector_USB": "a USB plug",
    "Connector_FFC-FPC": "a flat cable",
}


@dataclass(frozen=True)
class MatingFact:
    ident: PartId
    what: str
    source: str
    verified_on: str
    path: Path | None = None


def read_mating_fact(path: Path, makers: Makers | None = None) -> MatingFact:
    """One mating fact, checked: a fact that cannot be traced to its
    datasheet is refused by name. `makers` names the manufacturers;
    kforge's own list when not given."""
    where = path.name
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ForgeError(f"{where}: {e}") from e
    ident = read_part_id(data, path, makers or load_makers(), "mating")
    for key in ("what", "source", "verified_on"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ForgeError(
                f'{where}: needs {key}; what = "a microSD card" says what goes '
                "in, and a fact nobody can check against the datasheet is not one"
            )
    unknown = set(data) - IDENTITY_KEYS - {"what", "source", "verified_on"}
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)}")
    return MatingFact(
        ident=ident,
        what=data["what"].strip(),
        source=data["source"].strip(),
        verified_on=str(data["verified_on"]),
        path=path,
    )


def load_mating_facts(repo: Path | None = None) -> FactIndex[MatingFact]:
    """Every mating fact kforge ships, overlaid with the repo's own.
    FactIndex.find() finds a board part's."""
    return load_index("mating", "mating", read_mating_fact, repo)


def kicad_library_mates(footprint: str | None) -> str | None:
    """What goes into a part on one of KiCad's own libraries of parts
    something mates with, or None."""
    library = (footprint or "").partition(":")[0]
    return KICAD_LIBRARIES.get(library)
