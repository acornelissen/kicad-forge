"""The fab package on disk, and whether it is still this board's.

`kforge board fab` writes gerbers.zip, bom.csv and cpl.csv. Nothing in
those files says which state of the board they came from, or which house
they were written for, so a package left on disk after the board or its
settings changed looks exactly like a current one, and it is the package
that gets uploaded.

So the package carries a manifest, kforge.package.json: a SHA-256 of the
board file it was written from, the kforge that wrote it, the fab house and
kforge.toml settings it was written for, a SHA-256 of each other file that
shaped it (the KiCad project, the repo's own rotation facts), and a SHA-256
of each file it wrote. The digests are of content, never of dates: a fresh
clone gives every file the same age.

The board's digest is of the file as it is saved. A board saved again with
nothing changed still matches; one KiCad rewrote differently does not,
and the answer is then "write the package again", which is always safe.

The rotation facts kforge ships are not among those digests: they change
with most releases, and nearly always for parts this board does not have.
A JLCPCB package's placements are compared instead, part by part, with
where kforge places each part now.

A record from before kforge kept the house and settings (0.4.2 and
earlier) cannot say the package is the one kforge.toml asks for now, so it
is not taken as current.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError, __version__
from kforge.config import COPIES, board_config, board_names
from kforge.facts import load_fab_profile, overlay_root

MANIFEST = "kforge.package.json"
# The file every package has, whoever wrote it.
MARKER = "gerbers.zip"
# Every file `board fab` writes into a package. Any one of them, or the
# manifest, makes a folder a package: one with its gerbers deleted is still
# one, and an incomplete one.
# The order summary `board fab` writes, named so that no other folder's
# README makes a package.
ASSEMBLY = "assembly.md"
PLACEMENTS = "cpl.csv"
ARTIFACTS = (MARKER, "bom.csv", PLACEMENTS, "bom.xlsx", "cpl.xlsx", ASSEMBLY)
# What a fab upload is made of. A file of these kinds in a package that its
# record does not list, a CPL from another house or a loose plot, would go
# up with it.
UPLOADED = (".zip", ".csv", ".xlsx", ".xls", ".pos", ".gbr", ".drl", ".gbrjob")
# The kforge.toml [board] keys `board fab` reads, besides fab itself.
FAB_SETTINGS = (
    "layers", "silkscreen", "stiffener_layer", "stiffener_side",
    "stiffener_material", "stiffener_thickness_mm",
)  # fmt: skip
ROTATION_FACTS = "rotation facts"
# Two placements closer than this are one, however each was written.
_SAME_MM = 0.001
_SAME_DEG = 0.01
_NOT_SOURCE = {".git", ".venv", ".history", "node_modules"}
_HOUSE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _tree_digest(folder: Path) -> str:
    """One digest of every file under `folder`, by path and content."""
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(f.relative_to(folder).as_posix().encode() + b"\0")
        h.update(digest(f).encode() + b"\n")
    return h.hexdigest()


def record(repo: Path | None, pcb: Path, house: str | None = None) -> dict:
    """Everything a package's content depends on, kforge itself aside: the
    board, the house it is for, the kforge.toml settings `board fab` reads,
    and the other files it reads. `house` is the one named on the command
    line; without it, kforge.toml's (JLCPCB when it names none).

    Raises ForgeError for a house kforge has no facts for."""
    pcb = Path(pcb).resolve()
    cfg = board_config(repo, board_names(repo, pcb)) if repo else {}
    chosen = house or cfg.get("fab") or None
    if chosen:
        profile = load_fab_profile(chosen)
        vendor, flex = profile.name, bool(profile.flex)
    else:
        vendor, flex = "JLCPCB", False
    project = pcb.with_suffix(".kicad_pro")
    # The project holds the text variables the silkscreen is plotted with.
    inputs = {project.name: digest(project) if project.is_file() else None}
    if vendor == "JLCPCB":
        # JLCPCB's CPL applies the repo's own measured rotations.
        overlay = overlay_root(repo)
        rotations = overlay / "rotations" if overlay is not None else None
        inputs[ROTATION_FACTS] = (
            _tree_digest(rotations) if rotations and rotations.is_dir() else None
        )
    return {
        "board_sha256": digest(pcb),
        "fab": {
            "house": chosen,
            "vendor": vendor,
            "flex": flex,
            "settings": {k: cfg[k] for k in FAB_SETTINGS if k in cfg},
        },
        "inputs": inputs,
    }


def changes(before: dict, after: dict, board: str) -> list[str]:
    """What differs between two records, as a reader would name it."""
    out = []
    if before["board_sha256"] != after["board_sha256"]:
        out.append(board)
    a, b = before["fab"], after["fab"]
    for k in sorted(set(a["settings"]) | set(b["settings"])):
        if a["settings"].get(k) != b["settings"].get(k):
            out.append(f"kforge.toml's {k}")
    if (a["vendor"], a["flex"]) != (b["vendor"], b["flex"]):
        out.append("kforge.toml's fab")
    for k in sorted(set(before["inputs"]) | set(after["inputs"])):
        if before["inputs"].get(k) != after["inputs"].get(k):
            out.append(k)
    return out


def write_manifest(
    out: Path,
    pcb: Path,
    files: list[Path],
    repo: Path | None = None,
    house: str | None = None,
    before: dict | None = None,
) -> Path:
    """Record what this package was written from and for. `files` are the
    files of the package, all in `out`. `before` is the record() taken
    before the package was written; without it, one is taken now."""
    out, pcb = Path(out).resolve(), Path(pcb).resolve()
    rec = before if before is not None else record(repo, pcb, house)
    manifest = {
        "kforge": __version__,
        # From the package's own folder, so the pair can be moved together.
        "board": Path(os.path.relpath(pcb, out)).as_posix(),
        "board_sha256": rec["board_sha256"],
        "fab": rec["fab"],
        "inputs": rec["inputs"],
        "files": {f.name: digest(f) for f in sorted(files, key=lambda f: f.name)},
    }
    path = out / MANIFEST
    # Whole or not at all: a half-written record must not read as one.
    part = out / f".{MANIFEST}.part"
    part.write_text(json.dumps(manifest, indent=2) + "\n")
    os.replace(part, path)
    return path


@dataclass
class Package:
    folder: Path
    # The worst of what is wrong with it, or "current":
    # "current": written from the board as it is, for kforge.toml's house
    #   and settings, and untouched since.
    # "stale": written from another state of the board, its settings or
    #   the files it reads, or placing a part where kforge no longer does.
    # "changed": a file in it is not the one that was written, or is gone.
    # "legacy": its record is from before kforge kept the house and
    #   settings, so nothing says they are kforge.toml's.
    # "house": written for another house than kforge.toml names.
    # "leftover": a file that would be uploaded with it is not its own.
    # "unknown": it has no manifest, or one that cannot be read.
    state: str
    detail: str = ""
    kforge: str = ""  # the version that wrote it, where the manifest says
    changed: list[str] = field(default_factory=list)
    # Every (state, detail) that holds, worst first; `state` and `detail`
    # are the first. A package for another house can be accepted as that
    # and still be found stale.
    problems: list[tuple[str, str]] = field(default_factory=list)
    # The house it was written for, when it is not kforge.toml's: writing
    # it again names it.
    house: str = ""
    leftovers: list[str] = field(default_factory=list)


def _read(folder: Path) -> dict:
    try:
        data = json.loads((folder / MANIFEST).read_text())
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ForgeError(f"{folder / MANIFEST} cannot be read: {e}") from e
    if not (
        isinstance(data, dict)
        and isinstance(data.get("board"), str)
        and isinstance(data.get("board_sha256"), str)
        and isinstance(data.get("files"), dict)
        and all(isinstance(v, str) for v in data["files"].values())
    ):
        raise ForgeError(f"{folder / MANIFEST} is not a kforge package manifest")
    return data


def _legacy(data: dict) -> bool:
    """A record without the house, settings and inputs, or with them in a
    shape this kforge does not write."""
    fab, inputs = data.get("fab"), data.get("inputs")
    return not (
        isinstance(fab, dict)
        and isinstance(fab.get("vendor"), str)
        and isinstance(fab.get("flex"), bool)
        and isinstance(fab.get("settings"), dict)
        # A house names a facts file; a record is the repo's, not kforge's,
        # so it does not get to name a path.
        and (fab.get("house") is None or _HOUSE.fullmatch(str(fab.get("house"))))
        and isinstance(inputs, dict)
    )


def _folders(repo: Path) -> list[Path]:
    """Every folder in the repo holding a manifest or a package file, copies
    of the repo and tool folders left out."""
    names = {MANIFEST, *ARTIFACTS}
    found = []
    for here, dirs, files in os.walk(repo):
        rel = Path(here).relative_to(repo).as_posix()
        if any(c in f"{rel}/" for c in COPIES):
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d not in _NOT_SOURCE)
        if names & set(files):
            found.append(Path(here))
    return sorted(found)


def _leftovers(folder: Path, listed: dict) -> list[str]:
    return sorted(
        f.name
        for f in folder.iterdir()
        if f.is_file()
        and f.name not in listed
        and (f.name in ARTIFACTS or f.suffix.lower() in UPLOADED)
    )


def packages(repo: Path, pcb: Path) -> list[Package]:
    """Every fab package in the repo that is, or may be, this board's.

    A folder is a package when it holds a manifest or any file `board fab`
    writes. A package with a manifest is the board's when the manifest
    names it, wherever in the repo it sits. One without a manifest names
    nothing, so it is taken as the board's when it lies under the board's
    own folder, which is where `board fab` is told to write by default.

    Raises ForgeError when kforge.toml names a house kforge does not know,
    and a package must be compared with it."""
    repo, pcb = Path(repo).resolve(), Path(pcb).resolve()
    found: list[Package] = []
    records: dict[str | None, dict | ForgeError] = {}

    def now(house: str | None) -> dict | ForgeError:
        """record() as `board fab` would take it now, for `house` (None:
        kforge.toml's). Taken once for each house."""
        if house not in records:
            try:
                records[house] = record(repo, pcb, house)
            except ForgeError as e:
                if house is None:
                    raise
                records[house] = e
        return records[house]

    for folder in _folders(repo):
        mine = pcb.parent == folder or pcb.parent in folder.parents
        if not (folder / MANIFEST).exists():
            if mine:
                found.append(
                    Package(
                        folder=folder,
                        state="unknown",
                        detail=f"it has no {MANIFEST}, so nothing says which "
                        "board it was written from",
                    )
                )
            continue
        try:
            manifest = _read(folder)
        except ForgeError as e:
            if mine:
                found.append(Package(folder=folder, state="unknown", detail=str(e)))
            continue
        if (folder / manifest["board"]).resolve() != pcb:
            continue
        found.append(_judge(folder, manifest, pcb, now, repo))
    return found


def _placed(rows) -> dict[str, tuple[float, float, str, float]]:
    """JLCPCB placement rows as {designator: (x, y, layer, angle)}."""
    return {
        r["Designator"]: (
            float(r["Mid X"]), float(r["Mid Y"]), r["Layer"], float(r["Rotation"]),
        )
        for r in rows
    }  # fmt: skip


def _placements_moved(cpl: Path, pcb: Path, repo: Path) -> str | None:
    """How a JLCPCB package's placements differ from the ones kforge would
    write now, or None. With the board and the repo's own facts as they
    were, only a fact kforge ships, or how kforge writes the file, can have
    changed: C49234237 was shipped half a turn round until 0.10.0."""
    from kforge.board.fab import cpl_rows
    from kforge.model.from_pcb import load_pcb

    try:
        with cpl.open(newline="", encoding="utf-8") as f:
            was = _placed(csv.DictReader(f))
    except (KeyError, TypeError, ValueError, csv.Error):
        return f"its {cpl.name} cannot be read as a JLCPCB placement file"
    try:
        now = _placed(cpl_rows(load_pcb(pcb), repo))
    except ForgeError as e:
        return f"kforge could not write its {cpl.name} now: {e}"
    said = []
    for ref in sorted(was.keys() | now.keys()):
        if ref not in now:
            said.append(f"{ref} is no longer placed")
            continue
        if ref not in was:
            said.append(f"{ref} is not in it")
            continue
        (x, y, side, angle), (nx, ny, nside, nangle) = was[ref], now[ref]
        if math.hypot(x - nx, y - ny) > _SAME_MM:
            said.append(f"{ref} at ({x:g}, {y:g}), now ({nx:g}, {ny:g})")
        if side != nside:
            said.append(f"{ref} on the {side.lower()}, now the {nside.lower()}")
        if abs((angle - nangle + 180) % 360 - 180) > _SAME_DEG:
            said.append(f"{ref} at {angle:g}, now {nangle:g}")
    if not said:
        return None
    more = f"; and {len(said) - 6} more" if len(said) > 6 else ""
    return (
        f"kforge places parts otherwise than its {cpl.name} does: "
        f"{'; '.join(said[:6])}{more}"
    )


def _judge(folder: Path, manifest: dict, pcb: Path, now, repo: Path) -> Package:
    """What is wrong with one recorded package of this board, if anything.
    `now(house)` is the record `board fab` would write now for a house."""
    wrote = str(manifest.get("kforge", ""))
    listed = manifest["files"]
    gone = sorted(n for n in listed if not (folder / n).is_file())
    edited = sorted(
        n for n, sha in listed.items() if n not in gone and digest(folder / n) != sha
    )
    legacy = _legacy(manifest)
    toml = now(None)
    other_house = not legacy and (
        (manifest["fab"]["vendor"], manifest["fab"]["flex"])
        != (toml["fab"]["vendor"], toml["fab"]["flex"])
    )
    # The house to write it again for. A record that names none was written
    # for the default, JLCPCB's rigid process.
    house = (manifest["fab"].get("house") or "jlcpcb") if other_house else ""
    problems: list[tuple[str, str]] = []
    if manifest["board_sha256"] != toml["board_sha256"]:
        problems.append(
            ("stale", f"it was written from an earlier state of {pcb.name}")
        )
    elif gone or edited:
        said = []
        if gone:
            said.append(f"{', '.join(gone)} {'is' if len(gone) == 1 else 'are'} gone")
        if edited:
            said.append(f"{', '.join(edited)} is not what `kforge board fab` wrote")
        problems.append(("changed", "; ".join(said)))
    elif legacy:
        problems.append(
            (
                "legacy",
                f"its {MANIFEST} is from "
                + (f"kforge {wrote}" if wrote else "an earlier kforge")
                + ", which did not record the fab house and settings it was written for, "
                "so nothing says it is the package kforge.toml asks for now",
            )
        )
    else:
        # Against what `board fab` would write now for the house it was
        # written for: a package kept for another house is judged as that
        # house's.
        then = {k: manifest[k] for k in ("board_sha256", "fab", "inputs")}
        again = now(house or None)
        if isinstance(again, ForgeError):
            problems.append(
                ("stale", f"it was written for a house kforge no longer knows: {again}")
            )
        else:
            moved = changes(then, again, pcb.name)
            if moved:
                problems.append(
                    ("stale", f"{', '.join(moved)} changed since it was written")
                )
            elif manifest["fab"]["vendor"] == "JLCPCB" and PLACEMENTS in listed:
                other = _placements_moved(folder / PLACEMENTS, pcb, repo)
                if other:
                    problems.append(("stale", other))
    if other_house:
        problems.append(
            (
                "house",
                (
                    f"it was written for {_name(manifest['fab'])}, and "
                    f"kforge.toml names {_name(toml['fab'])}, the house the fab "
                    "gates check against"
                ),
            )
        )
    leftovers = _leftovers(folder, listed)
    for name in leftovers:
        problems.append(
            (
                "leftover",
                (
                    f"{name} is not in its {MANIFEST}: a file from another run "
                    "or another house, that would be uploaded with it"
                ),
            )
        )
    state, detail = problems[0] if problems else ("current", "")
    return Package(
        folder=folder,
        state=state,
        detail=detail,
        kforge=wrote,
        changed=sorted(gone + edited),
        problems=problems,
        house=house,
        leftovers=leftovers,
    )


def _name(fab: dict) -> str:
    return fab["vendor"] + (" flex" if fab["flex"] else "")


def other_board(out: Path, pcb: Path) -> str | None:
    """Why `out` must not take this board's package, or None when it may.

    A folder holding the package of another board, as its manifest says, is
    that board's: writing this one there replaces its files. A manifest that
    cannot be read does not say whose the package is, so it may be another
    board's too. A folder with no manifest names no board, and is written
    as it always was."""
    out, pcb = Path(out), Path(pcb).resolve()
    if not (out / MANIFEST).exists():
        return None
    try:
        manifest = _read(out)
    except ForgeError as e:
        return f"{e}, so nothing says whose package it holds"
    theirs = (out / manifest["board"]).resolve()
    if theirs == pcb:
        return None
    return f"{out} holds the package of another board, {theirs}"
