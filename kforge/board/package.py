"""The fab package on disk, and whether it is still this board's.

`kforge board fab` writes gerbers.zip, bom.csv and cpl.csv. Nothing in
those files says which state of the board they came from, so a package
left on disk after the board changed looks exactly like a current one, and
it is the package that gets uploaded.

So the package carries a manifest, kforge.package.json: a SHA-256 of the
board file it was written from, the kforge that wrote it, and a SHA-256 of
each file it wrote. The digests are of content, never of dates: a fresh
clone gives every file the same age.

The board's digest is of the file as it is saved. A board saved again with
nothing changed still matches; one KiCad rewrote differently does not,
and the answer is then "write the package again", which is always safe.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError, __version__
from kforge.config import COPIES

MANIFEST = "kforge.package.json"
# The file every package has, whoever wrote it.
MARKER = "gerbers.zip"
_NOT_SOURCE = {".git", ".venv", ".history", "node_modules"}


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_manifest(out: Path, pcb: Path, files: list[Path]) -> Path:
    """Record what this package was written from. `files` are the files of
    the package, all in `out`."""
    out, pcb = Path(out).resolve(), Path(pcb).resolve()
    manifest = {
        "kforge": __version__,
        # From the package's own folder, so the pair can be moved together.
        "board": Path(os.path.relpath(pcb, out)).as_posix(),
        "board_sha256": digest(pcb),
        "files": {f.name: digest(f) for f in sorted(files, key=lambda f: f.name)},
    }
    path = out / MANIFEST
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    return path


@dataclass
class Package:
    folder: Path
    # "current": written from the board as it is, and untouched since.
    # "stale": written from another state of the board.
    # "changed": a file in it is not the one that was written, or is gone.
    # "unknown": it has no manifest, or one that cannot be read.
    state: str
    detail: str = ""
    kforge: str = ""  # the version that wrote it, where the manifest says
    changed: list[str] = field(default_factory=list)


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
    ):
        raise ForgeError(f"{folder / MANIFEST} is not a kforge package manifest")
    return data


def _skipped(repo: Path, path: Path) -> bool:
    rel = path.relative_to(repo)
    return bool(_NOT_SOURCE & set(rel.parts)) or any(
        c in rel.as_posix() for c in COPIES
    )


def packages(repo: Path, pcb: Path) -> list[Package]:
    """Every fab package in the repo that is, or may be, this board's.

    A package with a manifest is the board's when the manifest names it,
    wherever in the repo it sits. One without a manifest names nothing, so
    it is taken as the board's when it lies under the board's own folder,
    which is where `board fab` is told to write by default."""
    repo, pcb = Path(repo).resolve(), Path(pcb).resolve()
    found: list[Package] = []
    for marker in sorted(repo.rglob(MARKER)):
        folder = marker.parent
        if _skipped(repo, marker):
            continue
        if not (folder / MANIFEST).exists():
            if pcb.parent == folder or pcb.parent in folder.parents:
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
            if pcb.parent == folder or pcb.parent in folder.parents:
                found.append(Package(folder=folder, state="unknown", detail=str(e)))
            continue
        if (folder / manifest["board"]).resolve() != pcb:
            continue
        wrote = str(manifest.get("kforge", ""))
        changed = sorted(
            name
            for name, sha in manifest["files"].items()
            if not (folder / name).is_file() or digest(folder / name) != sha
        )
        if manifest["board_sha256"] != digest(pcb):
            found.append(
                Package(
                    folder=folder,
                    state="stale",
                    detail=f"it was written from an earlier state of {pcb.name}",
                    kforge=wrote,
                    changed=changed,
                )
            )
        elif changed:
            found.append(
                Package(
                    folder=folder,
                    state="changed",
                    detail=f"{', '.join(changed)} is not what `kforge board fab` "
                    "wrote: changed since, or gone",
                    kforge=wrote,
                    changed=changed,
                )
            )
        else:
            found.append(Package(folder=folder, state="current", kforge=wrote))
    return found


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
