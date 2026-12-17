"""Which parts something mates with: a card, a cable, a plug.

A microSD socket takes a card through its opening; an FPC connector takes
a cable; a USB receptacle takes a plug. Nothing on a board says so, so
DRC, courtyards and every gate passed dyad.ink's main with a capacitor in
front of the microSD socket's opening (2026-10-17). PCB-MATING holds each
such part to a rule area that keeps parts out of its path.

One file for each part, named for its LCSC number, in the shipped store
(kforge/facts/mating/) or a board repo's own kforge.facts/mating/:

    lcsc = "C585350"
    mpn = "104031-0811"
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
from kforge.model import lcsc_number

# KiCad's own libraries of parts something mates with, by footprint
# library: a card, a USB plug, a flat cable.
KICAD_LIBRARIES = {
    "Connector_Card": "a card",
    "Connector_USB": "a USB plug",
    "Connector_FFC-FPC": "a flat cable",
}


@dataclass(frozen=True)
class MatingFact:
    lcsc: str
    mpn: str
    what: str
    source: str
    verified_on: str
    path: Path | None = None


def read_mating_fact(path: Path) -> MatingFact:
    """One mating fact, checked: a fact that cannot be traced to its
    datasheet is refused by name."""
    where = path.name
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ForgeError(f"{where}: {e}") from e
    lcsc = lcsc_number(data.get("lcsc"), where)
    if lcsc is None or f"{lcsc}.toml" != path.name:
        raise ForgeError(f"{where}: lcsc must be the LCSC number the file is named for")
    for key in ("mpn", "what", "source", "verified_on"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ForgeError(
                f'{where}: needs {key}; what = "a microSD card" says what goes '
                "in, and a fact nobody can check against the datasheet is not one"
            )
    unknown = set(data) - {"lcsc", "mpn", "what", "source", "verified_on"}
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)}")
    return MatingFact(
        lcsc=lcsc,
        mpn=data["mpn"].strip(),
        what=data["what"].strip(),
        source=data["source"].strip(),
        verified_on=str(data["verified_on"]),
        path=path,
    )


def load_mating_facts(repo: Path | None = None) -> dict[str, MatingFact]:
    """Every mating fact kforge ships, overlaid with the repo's own."""
    from kforge.facts import _root, overlay_root

    facts: dict[str, MatingFact] = {}
    for root in (_root(), overlay_root(repo)):
        folder = root / "mating" if root is not None else None
        if folder is None or not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.toml")):
            fact = read_mating_fact(Path(str(path)))
            facts[fact.lcsc] = fact
    return facts


def mates_with(
    lcsc: str | None, footprint: str | None, facts: dict[str, MatingFact]
) -> str | None:
    """What goes into a part, from its fact or its KiCad library, or None
    when nothing says anything does."""
    if lcsc and lcsc in facts:
        return facts[lcsc].what
    library = (footprint or "").partition(":")[0]
    return KICAD_LIBRARIES.get(library)
