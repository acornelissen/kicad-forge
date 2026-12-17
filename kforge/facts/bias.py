"""How much capacitance a ceramic capacitor keeps under DC bias.

A class II ceramic (X5R, X7R) loses capacitance as the voltage across it
rises, and the smaller the case for its value, the more it loses: a 10 uF
0402 at 5 V can keep less than half its marked value. A datasheet that
states a minimum after derating (kforge.facts.parts, `effective_uf`) can
only be checked with the capacitor's own curve.

One file for each capacitor, named for its LCSC number, in the shipped store
(kforge/facts/bias/) or a board repo's own kforge.facts/bias/:

    lcsc = "C15850"
    mpn = "CL05A106MQ5NUNC"
    source = "Samsung Electro-Mechanics characteristic data for CL05A106MQ5NUNC, DC-bias curve at 25 C"
    verified_on = "2026-12-17"
    points = [[0, 10.0], [1.8, 6.1], [3.3, 3.9], [5.0, 2.6]]

`points` is the curve as (volts DC, microfarads left), from 0 V up, read
from the manufacturer's data for that exact part number. Between two points
the capacitance is read on the straight line joining them. Past the last
point the curve says nothing, and nothing is guessed: the gate says the
curve stops short.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from kforge import ForgeError
from kforge.model import lcsc_number


@dataclass(frozen=True)
class BiasFact:
    lcsc: str
    mpn: str
    source: str
    verified_on: str
    points: tuple[tuple[float, float], ...]  # (volts, uF), volts rising from 0
    path: Path | None = None

    @property
    def top_volts(self) -> float:
        return self.points[-1][0]

    def uf_at(self, volts: float) -> float | None:
        """The capacitance left at `volts` DC, or None above the curve."""
        volts = abs(volts)
        for (v0, c0), (v1, c1) in pairwise(self.points):
            if v0 <= volts <= v1:
                return c0 + (c1 - c0) * (volts - v0) / (v1 - v0)
        return None


def _points(raw, where: str) -> tuple[tuple[float, float], ...]:
    shape = f"{where}: write points = [[0, UF], [VOLTS, UF], ...], volts rising from 0"
    if not isinstance(raw, list) or len(raw) < 2:
        raise ForgeError(shape)
    points = []
    for p in raw:
        if (
            not isinstance(p, list)
            or len(p) != 2
            or any(isinstance(n, bool) or not isinstance(n, (int, float)) for n in p)
        ):
            raise ForgeError(shape)
        points.append((float(p[0]), float(p[1])))
    if points[0][0] != 0:
        raise ForgeError(
            f"{where}: the curve starts at 0 V, with the capacitance there"
        )
    for (v0, _), (v1, _) in pairwise(points):
        if v1 <= v0:
            raise ForgeError(
                f"{where}: the curve's volts must rise, and {v1:g} follows {v0:g}"
            )
    if any(c <= 0 for _, c in points):
        raise ForgeError(f"{where}: a capacitance on the curve must be above 0")
    return tuple(points)


def read_bias_fact(path: Path) -> BiasFact:
    """One curve file, checked: a curve that cannot be traced to the
    manufacturer's data is refused by name."""
    where = path.name
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ForgeError(f"{where}: {e}") from e
    lcsc = lcsc_number(data.get("lcsc"), where)
    if lcsc is None or f"{lcsc}.toml" != path.name:
        raise ForgeError(f"{where}: lcsc must be the LCSC number the file is named for")
    for key in ("mpn", "source", "verified_on"):
        if not str(data.get(key, "")).strip():
            raise ForgeError(
                f"{where}: needs {key}; a curve nobody can check against the "
                "manufacturer's data is not a fact"
            )
    unknown = set(data) - {"lcsc", "mpn", "source", "verified_on", "points"}
    if unknown:
        raise ForgeError(f"{where}: unknown key(s) {sorted(unknown)}")
    return BiasFact(
        lcsc=lcsc,
        mpn=str(data["mpn"]).strip(),
        source=str(data["source"]).strip(),
        verified_on=str(data["verified_on"]),
        points=_points(data.get("points"), where),
        path=path,
    )


def load_bias_facts(repo: Path | None = None) -> dict[str, BiasFact]:
    """Every curve kforge ships, overlaid with the repo's own: a curve in
    the repo's kforge.facts/bias/ replaces the shipped one for that part."""
    from kforge.facts import _root, overlay_root

    facts: dict[str, BiasFact] = {}
    for root in (_root(), overlay_root(repo)):
        folder = root / "bias" if root is not None else None
        if folder is None or not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.toml")):
            fact = read_bias_fact(Path(str(path)))
            facts[fact.lcsc] = fact
    return facts
