"""JLCPCB placement files (CPLs) against where kforge places each part.

Two kinds are read. One is the cpl.csv of a package `kforge board fab`
wrote (kforge.board.package), which goes out of date when a rotation fact
kforge ships is corrected. The other is a file some other tool wrote and
left beside the board: IDEN45's own script wrote T45 v6.2's from the
footprints' KiCad origins, so its ESP32 stood 3.65 mm off, and every gate
passed because none read the file.
"""

from __future__ import annotations

import csv
import math
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from kforge import ForgeError
from kforge.config import COPIES, is_kicad_backup

COLUMNS = frozenset({"Designator", "Mid X", "Mid Y", "Layer", "Rotation"})
_NOT_SOURCE = {".git", ".venv", ".history", "node_modules"}

# Two placements closer than this are one. kforge's own file is held to its
# last figure. Another tool may take a part's middle a little differently: a
# SOT-23's is 0.1 mm from EasyEDA's origin, and nothing comes of it. 0.15 mm
# is half the width of an 0201's pad.
OWN_MM = 0.001
OTHER_MM = 0.15
_SAME_DEG = 0.01
_NAMED = 6  # the parts a finding names before it counts the rest


@dataclass(frozen=True)
class Row:
    x: float
    y: float
    bottom: bool
    angle: float


def _mm(text: str) -> float:
    """JLCPCB's own sample writes 95.0518mm; most tools leave the unit out."""
    value = float(text.strip().removesuffix("mm"))
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def read_rows(rows: Iterable[Mapping[str, str]]) -> dict[str, Row]:
    """Placement rows by designator. Raises ValueError, KeyError or
    AttributeError on a row that is not one."""
    out = {}
    for r in rows:
        side = r["Layer"].strip().lower()
        if side not in ("top", "t", "bottom", "b"):
            raise ValueError(f"layer {side!r}")
        ref = r["Designator"].strip()
        if ref in out:
            raise ValueError(f"{ref} twice")
        out[ref] = Row(
            _mm(r["Mid X"]), _mm(r["Mid Y"]), side[0] == "b", _mm(r["Rotation"])
        )
    return out


def differences(
    was: Mapping[str, Row],
    now: Mapping[str, Row],
    either_way: frozenset[str] = frozenset(),
    within_mm: float = OWN_MM,
) -> list[str]:
    """How the placements in a file differ from the ones kforge would write,
    each as a reader would say it. `either_way` names the parts that are the
    same turned half round: chip resistors and capacitors."""
    said = []
    for ref in sorted(was.keys() | now.keys()):
        if ref not in now:
            said.append(f"{ref} is in it and not placed by kforge")
            continue
        if ref not in was:
            said.append(f"{ref} is not in it")
            continue
        a, b = was[ref], now[ref]
        if math.hypot(a.x - b.x, a.y - b.y) > within_mm:
            said.append(f"{ref} at ({a.x:g}, {a.y:g}), not ({b.x:g}, {b.y:g})")
        if a.bottom != b.bottom:
            sides = ("top", "bottom")
            said.append(f"{ref} on the {sides[a.bottom]}, not the {sides[b.bottom]}")
        turn = 180 if ref in either_way else 360
        off = (a.angle - b.angle + turn / 2) % turn - turn / 2
        if abs(off) > _SAME_DEG:
            said.append(f"{ref} at {a.angle:g} degrees, not {b.angle:g}")
    return said


def name_some(said: list[str]) -> str:
    more = f"; and {len(said) - _NAMED} more" if len(said) > _NAMED else ""
    return "; ".join(said[:_NAMED]) + more


def shift(was: Mapping[str, Row], now: Mapping[str, Row]) -> tuple[float, float]:
    """How far a whole file is moved from kforge's frame: the middle of the
    parts' own offsets, so the few that are misplaced do not move it."""
    both = was.keys() & now.keys()
    if not both:
        return 0.0, 0.0
    return (
        median(was[r].x - now[r].x for r in both),
        median(was[r].y - now[r].y for r in both),
    )


def placed_now(pcb: Path, repo: Path) -> tuple[dict[str, Row], frozenset[str]]:
    """Where kforge places each of the board's parts, and which of them are
    the same turned half round. Raises ForgeError as `board fab` would."""
    from kforge.board.fab import cpl_rows
    from kforge.facts import load_nonpolar
    from kforge.model.from_pcb import load_pcb

    design = load_pcb(pcb)
    chips = load_nonpolar()
    return read_rows(cpl_rows(design, repo)), frozenset(
        p.ref for p in design.parts.values() if chips.covers(p.footprint)
    )


def package_moved(cpl: Path, pcb: Path, repo: Path) -> str | None:
    """How the placements of a package kforge wrote differ from the ones it
    would write now, or None. With the board and the repo's own facts as
    they were, only a fact kforge ships, or how kforge writes the file, can
    have changed: C49234237 was shipped half a turn round until 0.10.0."""
    try:
        with cpl.open(newline="", encoding="utf-8") as f:
            was = read_rows(csv.DictReader(f))
    except (AttributeError, KeyError, TypeError, ValueError, csv.Error):
        return f"its {cpl.name} cannot be read as a JLCPCB placement file"
    try:
        now, either_way = placed_now(pcb, repo)
    except ForgeError as e:
        return f"kforge could not write its {cpl.name} now: {e}"
    said = differences(was, now, either_way)
    if not said:
        return None
    return f"kforge places parts otherwise than its {cpl.name} does: {name_some(said)}"


def _is_placement_file(path: Path) -> bool:
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            header = next(csv.reader(f), [])
    except (OSError, UnicodeDecodeError, csv.Error):
        return False
    return COLUMNS <= {h.strip() for h in header}


def other_files(pcb: Path, packages: Iterable[Path]) -> list[Path]:
    """Every JLCPCB placement file under the board's own folder that is not
    in one of `packages`, which are judged whole. A folder below with a
    board of its own is that board's."""
    root = pcb.parent
    skip = {p.resolve() for p in packages}
    found = []
    for here, dirs, files in os.walk(root):
        folder = Path(here)
        rel = folder.relative_to(root)
        if (
            folder.resolve() in skip
            or any(c in f"{rel.as_posix()}/" for c in COPIES)
            or is_kicad_backup(rel)
            or (folder != root and any(f.endswith(".kicad_pcb") for f in files))
        ):
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d not in _NOT_SOURCE)
        found += [
            folder / f
            for f in sorted(files)
            if f.lower().endswith(".csv") and _is_placement_file(folder / f)
        ]
    return found


@dataclass(frozen=True)
class Judged:
    path: Path
    problem: str | None  # what is wrong with it, or None
    moved: tuple[float, float] | None = None  # its frame, when not kforge's


def judge(path: Path, now: Mapping[str, Row], either_way: frozenset[str]) -> Judged:
    """A placement file another tool wrote, against kforge's placements. One
    measured from another origin is right as long as its Gerbers are too,
    so only what is off within its own frame is a problem."""
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            reader.fieldnames = [h.strip() for h in reader.fieldnames or []]
            was = read_rows(reader)
    except (AttributeError, KeyError, TypeError, ValueError, csv.Error) as e:
        return Judged(path, f"it cannot be read as a JLCPCB placement file ({e})")
    dx, dy = shift(was, now)
    if math.hypot(dx, dy) <= OTHER_MM:
        dx = dy = 0.0
    here = {r: Row(p.x + dx, p.y + dy, p.bottom, p.angle) for r, p in now.items()}
    said = differences(was, here, either_way, OTHER_MM)
    return Judged(
        path,
        f"it places parts otherwise than kforge does: {name_some(said)}"
        if said
        else None,
        (dx, dy) if dx or dy else None,
    )
