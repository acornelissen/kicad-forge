"""Shared reading of kforge's own per-repo TOML config files.

Every consumer needs the same guard: read `<repo>/<filename>`, or treat a
missing file as empty rather than an error - a repo with no kforge.toml
(or no kforge.overrides.toml yet) is the common case, not an exception.

This is also the one place that knows what kforge's files and environment
variables are called, and what they were called before.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

from kforge import ForgeError

CONFIG = "kforge.toml"
OVERRIDES = "kforge.overrides.toml"
FACTS_DIR = "kforge.facts"

# What each was called while the command was still `forge`. They are still
# read, with a notice, until the `forge` command itself is removed.
OLD_NAMES = {
    CONFIG: "forge.toml",
    OVERRIDES: "forge.overrides.toml",
    FACTS_DIR: "forge.facts",
}

# Folders inside a repo that hold a copy of it, or of kforge, never the
# repo's own boards and libraries: an agent's worktrees, and where the gate
# workflow checks kicad-forge out. A search of the tree skips them.
COPIES = (".claude/worktrees", "kicad-forge-src")

_noticed: set[str] = set()


def _notice(message: str) -> None:
    """One line on stderr, once per run however many gates ask."""
    if message not in _noticed:
        _noticed.add(message)
        print(f"note: {message}", file=sys.stderr)


def repo_path(repo: Path, name: str) -> Path:
    """<repo>/<name>, or the old spelling when only that exists.

    Both present is refused: picking one would quietly drop the overrides
    or facts in the other, and a dropped rotation fact costs a board.
    """
    new = Path(repo) / name
    old_name = OLD_NAMES.get(name)
    if old_name is None:
        return new
    old = Path(repo) / old_name
    if not old.exists():
        return new
    if new.exists():
        raise ForgeError(
            f"{repo} has both {name} and {old_name}; move what {old_name} "
            f"holds into {name} and delete it"
        )
    _notice(f"{old_name} is now {name}; run: git mv {old_name} {name}")
    return old


def env(name: str) -> str | None:
    """KFORGE_<name>, or FORGE_<name> (the old spelling) with a notice."""
    value = os.environ.get(f"KFORGE_{name}")
    if value:
        return value
    value = os.environ.get(f"FORGE_{name}")
    if value:
        _notice(f"FORGE_{name} is now KFORGE_{name}")
    return value or None


def read_toml(path: Path) -> dict:
    """The TOML file at PATH. What is wrong with it is said with its name:
    a parser's "expected ']'" alone does not say which file to open."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise ForgeError(f"{path} is not a text file, so not TOML") from None
    except tomllib.TOMLDecodeError as e:
        raise ForgeError(f"{path} is not valid TOML: {e}") from None


def load_repo_toml(repo: Path, filename: str) -> dict:
    f = repo_path(repo, filename)
    if not f.exists():
        return {}
    return read_toml(f)


# Folders a search for boards never enters: tool state and installed code.
_NOT_SOURCE = {".git", ".venv", ".history", "node_modules"}


def _board_folders(repo: Path) -> set[Path]:
    """Every folder in the repo that holds a board or a KiCad project."""
    folders = set()
    for pattern in ("*.kicad_pcb", "*.kicad_pro"):
        for path in repo.rglob(pattern):
            rel = path.relative_to(repo)
            if _NOT_SOURCE & set(rel.parts) or any(c in rel.as_posix() for c in COPIES):
                continue
            if any(part.endswith("-backups") for part in rel.parts):
                continue
            folders.add(path.parent)
    return folders


def shared_board_names(repo: Path) -> dict[str, int]:
    """Folder names that more than one board in the repo goes by, with how
    many: a name like that says nothing about which board is meant."""
    counts: dict[str, int] = {}
    for folder in _board_folders(Path(repo).resolve()):
        counts[folder.name] = counts.get(folder.name, 0) + 1
    return {name: n for name, n in counts.items() if n > 1}


def board_names(repo: Path, project_file: Path) -> tuple[str, ...]:
    """The names a board answers to, its own first.

    A board is known by its project folder's path inside the repo: "rev-a",
    "Product A/v1", or "." for a board at the root. The folder's bare name
    was the only name once. It collides ("Product A/v1" and "Product B/v1"
    shared their overrides and settings), and at the root it is whatever the
    checkout happens to be called. It still answers, for what is already
    written down, while no other board in the repo has it.
    """
    repo = Path(repo).resolve()
    folder = Path(project_file).resolve().parent
    bare = folder.name
    try:
        own = folder.relative_to(repo).as_posix()
    except ValueError:  # a board outside the repo has only its folder's name
        return (bare,)
    if bare == own or bare in shared_board_names(repo):
        return (own,)
    return (own, bare)


def board_config(repo: Path, board: str | tuple[str, ...]) -> dict:
    """kforge.toml's [board] table as it applies to one board.

    One repo can hold several boards, named by their KiCad project's
    directory, and one of them can differ from the rest: a flex tail goes to
    a different process than the rigid boards it joins. `[boards.<name>]`
    overrides `[board]` key by key for that board alone. A sub-table such as
    `stackup` is replaced whole, not merged.
    """
    cfg = load_repo_toml(repo, CONFIG)
    names = (board,) if isinstance(board, str) else board
    tables = cfg.get("boards", {})
    # The first of the board's names that has a table, its path before its
    # bare folder name (board_names).
    own = next((tables[n] for n in names if n and n in tables), {})
    return {**cfg.get("board", {}), **own}
