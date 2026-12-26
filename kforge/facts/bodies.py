"""Body facts: how far a part's body reaches above and below the board.

`kforge board step` measures each part's body in the STEP it exports and
refuses when the model disagrees with its fact. A model can be right in
size and still sit at the wrong height: dyad.ink main's mid-mount USB-C
receptacle came out 0.7 mm deeper than its drawing, under the panel it
had to clear, and nothing checked it.

One file per part, kforge/facts/bodies/<MAKER>__<MPN>.toml, named as
kforge.facts.identity says:

    manufacturer = "..."      # as the datasheet names the maker
    mpn = "..."
    lcsc = "C..."             # optional, as are digikey and mouser
    height_above_mm = 2.4     # the body's top above the face it is mounted on
    height_below_mm = 0.8     # optional: how far it reaches into or past it
    source = "<maker> <part> datasheet, p.<n>, <which drawing>"
    verified_on = "<date>"

Heights are from the face the part is mounted on, so a part on the back
reads the same as on the front. height_below_mm defaults to 0: a surface
part's body does not go into the board. A board repo's own facts in
kforge.facts/bodies/ win over the shipped ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.config import read_toml
from kforge.facts.identity import (
    IDENTITY_KEYS,
    FactIndex,
    Makers,
    PartId,
    load_index,
    load_makers,
    read_part_id,
)

_KEYS = IDENTITY_KEYS | {"height_above_mm", "height_below_mm", "source", "verified_on"}


@dataclass(frozen=True)
class BodyFact:
    ident: PartId
    height_above_mm: float
    height_below_mm: float
    source: str
    verified_on: str
    path: Path | None = None


def _height(data: dict, key: str, where: str, default: float | None = None) -> float:
    value = data.get(key, default)
    if value is None:
        raise ForgeError(f"{where}: needs {key}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ForgeError(f"{where}: {key} must be a length in mm, 0 or more")
    return float(value)


def read_body_fact(path: Path, makers: Makers | None = None) -> BodyFact:
    where = str(path)
    data = read_toml(path)
    unknown = set(data) - _KEYS
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)}")
    ident = read_part_id(data, path, makers or load_makers(), "body")
    for key in ("source", "verified_on"):
        if not str(data.get(key, "")).strip():
            raise ForgeError(
                f"{where}: needs {key}"
                + (
                    ": the datasheet and the page the height is on"
                    if key == "source"
                    else ""
                )
            )
    above = _height(data, "height_above_mm", where)
    if above == 0:
        raise ForgeError(f"{where}: height_above_mm must be more than 0")
    return BodyFact(
        ident=ident,
        height_above_mm=above,
        height_below_mm=_height(data, "height_below_mm", where, 0.0),
        source=str(data["source"]).strip(),
        verified_on=str(data["verified_on"]),
        path=path,
    )


def load_bodies(repo: Path | None = None) -> FactIndex[BodyFact]:
    """Every body fact kforge ships, overlaid with the repo's own, by
    manufacturer and MPN. FactIndex.find() finds a board part's."""
    return load_index("body", "bodies", read_body_fact, repo)
