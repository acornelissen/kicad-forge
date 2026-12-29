"""Shared reading of kforge's own per-repo TOML config files.

Every consumer needs the same guard: read `<repo>/<filename>`, or treat a
missing file as empty rather than an error - a repo with no kforge.toml
(or no kforge.overrides.toml yet) is the common case, not an exception.

This is also the one place that knows what kforge's files and environment
variables are called, and what they were called before.
"""

from __future__ import annotations

import os
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError

CONFIG = "kforge.toml"
OVERRIDES = "kforge.overrides.toml"
FACTS_DIR = "kforge.facts"

# What each was called while the command was still `forge`. They are no
# longer read. A repo that still has one is refused by name: passing over a
# file of overrides or facts in silence would cost a board.
OLD_NAMES = {
    CONFIG: "forge.toml",
    OVERRIDES: "forge.overrides.toml",
    FACTS_DIR: "forge.facts",
}

# Folders inside a repo that hold a copy of it, or of kforge, never the
# repo's own boards and libraries: an agent's worktrees, and where the gate
# workflow checks kicad-forge out. A search of the tree skips them.
COPIES = (".claude/worktrees", "kicad-forge-src")


def repo_path(repo: Path, name: str) -> Path:
    """<repo>/<name>. A repo that still holds the file under its old name
    is refused, with the command that renames it."""
    new = Path(repo) / name
    old_name = OLD_NAMES.get(name)
    if old_name is not None and (Path(repo) / old_name).exists():
        if new.exists():
            raise ForgeError(
                f"{repo} has both {name} and {old_name}; move what {old_name} "
                f"holds into {name} and delete it"
            )
        raise ForgeError(
            f"{repo} has {old_name}, the name from before the command was "
            f"kforge, and it is no longer read. Run: git mv {old_name} {name}"
        )
    return new


def env(name: str) -> str | None:
    """The value of KFORGE_<name>, or None when it is unset or empty."""
    return os.environ.get(f"KFORGE_{name}") or None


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


@dataclass(frozen=True)
class NamedPair:
    """A schematic and board that kforge.toml names together, as written
    there (relative to the repo). `name` is the [boards.<name>] table that
    names them, or None for [board]."""

    name: str | None
    sch: Path
    pcb: Path


def _pair(table: dict, where: str) -> tuple[Path, Path] | None:
    sch, pcb = table.get("sch"), table.get("pcb")
    if sch is None and pcb is None:
        return None
    if not (isinstance(sch, str) and isinstance(pcb, str) and sch and pcb):
        raise ForgeError(
            f"{CONFIG}: {where} sch and pcb must each be a file path, and a "
            "board's table names both"
        )
    return Path(sch), Path(pcb)


def named_pairs(repo: Path) -> list[NamedPair]:
    """Every schematic and board kforge.toml pairs: [board]'s, when it names
    both, and each [boards.<name>] that names its files.

    Naming both is how a repo pairs a schematic with a board that does not
    sit beside it, or tells apart two boards that share a folder. Whatever
    finds one of a pair finds the other here, never by file name or folder.
    """
    cfg = load_repo_toml(repo, CONFIG)
    board = cfg.get("board", {})
    out = []
    if board.get("sch") is not None and board.get("pcb") is not None:
        pair = _pair(board, "[board]")
        if pair:
            out.append(NamedPair(None, *pair))
    for name, table in cfg.get("boards", {}).items():
        if isinstance(table, dict) and (pair := _pair(table, f"[boards.{name}]")):
            out.append(NamedPair(name, *pair))
    seen: dict[Path, str] = {}
    for p in out:
        where = f"[boards.{p.name}]" if p.name else "[board]"
        for f in (p.sch, p.pcb):
            key = (Path(repo) / f).resolve()
            if key in seen and seen[key] != where:
                raise ForgeError(
                    f"{CONFIG}: {seen[key]} and {where} both name {f.as_posix()}"
                )
            seen[key] = where
    return out


def pair_for(repo: Path, path: Path) -> NamedPair | None:
    """The pair kforge.toml names `path` in, if any. A relative path is
    taken as given (from the current folder) or under the repo."""
    path = Path(path)
    candidates = {path.resolve()}
    if not path.is_absolute():
        candidates.add((Path(repo) / path).resolve())
    for p in named_pairs(repo):
        if {
            (Path(repo) / p.sch).resolve(),
            (Path(repo) / p.pcb).resolve(),
        } & candidates:
            return p
    return None


# Folders a search for boards never enters: tool state and installed code.
_NOT_SOURCE = {".git", ".venv", ".history", "node_modules"}


def is_kicad_backup(path: Path) -> bool:
    """Whether a file is one KiCad keeps for itself, not a board: anything
    in a <project>-backups folder, or the _autosave-<board> file it writes
    beside a board open in it."""
    return path.name.startswith("_autosave-") or any(
        part.endswith("-backups") for part in path.parts
    )


def _board_folders(repo: Path) -> set[Path]:
    """Every folder in the repo that holds a board or a KiCad project."""
    folders = set()
    for pattern in ("*.kicad_pcb", "*.kicad_pro"):
        for path in repo.rglob(pattern):
            rel = path.relative_to(repo)
            if _NOT_SOURCE & set(rel.parts) or any(c in rel.as_posix() for c in COPIES):
                continue
            if is_kicad_backup(rel):
                continue
            folders.add(path.parent)
    return folders - _git_ignored(repo, folders)


def _git_ignored(repo: Path, folders: set[Path]) -> set[Path]:
    """The folders git ignores: a build or a release unpacked inside the
    repo holds copies of its boards, not boards of its own. Outside git, or
    without it, nothing is ignored."""
    if not folders:
        return set()
    rel = {f.relative_to(repo).as_posix() + "/": f for f in folders if f != repo}
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), "check-ignore", "--stdin", "-z"],
            input="\0".join(rel),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if r.returncode not in (0, 1):  # 1: none ignored; 128: not a repo
        return set()
    return {rel[p] for p in r.stdout.split("\0") if p in rel}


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
    written down, while no other board in the repo has it. A board that a
    [boards.<name>] table names by its files answers to that name first:
    it is how two boards in one folder tell their settings apart.
    """
    pair = pair_for(repo, project_file)
    named = (pair.name,) if pair and pair.name else ()
    repo = Path(repo).resolve()
    folder = Path(project_file).resolve().parent
    bare = folder.name
    try:
        own = folder.relative_to(repo).as_posix()
    except ValueError:  # a board outside the repo has only its folder's name
        return tuple(dict.fromkeys((*named, bare)))
    if bare == own or bare in shared_board_names(repo):
        return tuple(dict.fromkeys((*named, own)))
    return tuple(dict.fromkeys((*named, own, bare)))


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
    own = next((tables[n] for n in names if n and n in tables), None)
    if own is None:
        _refuse_a_shared_table(repo, names, tables)
    return {**cfg.get("board", {}), **(own or {})}


def _refuse_a_shared_table(repo: Path, names: tuple[str, ...], tables: dict) -> None:
    """A [boards.<name>] table written with this board's folder name stops
    matching once another board has that folder name too, and the board
    would quietly take [board]'s settings, its fab house among them."""
    bare = {Path(n).name for n in names if n and n != "."}
    dead = bare & set(tables)
    if not dead:
        return
    shared = shared_board_names(repo)
    clash = sorted(dead & set(shared))
    if clash:
        name = clash[0]
        path = f'[boards."{names[0]}"]'
        raise ForgeError(
            f"{CONFIG}: [boards.{name}] names a folder {shared[name]} boards "
            "here share, so it applies to none of them; name the table by the "
            f"board's path, such as {path}, or move the other copy out of the repo"
        )


def board_table(repo: Path, board: tuple[str, ...]) -> str:
    """The kforge.toml table that holds this board's own settings, as a
    finding should name it: the one the repo has, else the board's own."""
    tables = load_repo_toml(repo, CONFIG).get("boards", {})
    name = next((n for n in board if n and n in tables), board[0] if board else "")
    return f"[boards.{name}]"


@dataclass(frozen=True)
class NetSpec:
    """What kforge.toml declares for one net (net_specs)."""

    volts: float | None = None
    amps: float | None = None
    fault_amps: float | None = None
    source: str | None = None
    rise_k: float = 10.0
    load: str | None = None


_NET_KEYS = ("volts", "amps", "fault_amps", "source", "rise_k", "load")


def _number(net: str, entry: dict, key: str) -> float | None:
    value = entry.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ForgeError(f'{CONFIG}: [nets."{net}"]: {key} must be a number')
    return float(value)


def _net_spec(net: str, entry: object) -> NetSpec:
    """One [nets."NET"] table, checked."""
    example = f'[nets."{net}"] volts = N'
    if not isinstance(entry, dict) or not entry or set(entry) - set(_NET_KEYS):
        raise ForgeError(
            f"{CONFIG}: write the net {net!r} as {example}, the highest DC "
            'voltage it runs at, and amps = A, source = "J1" for the current '
            f"it carries from that part (keys: {', '.join(_NET_KEYS)})"
        )
    volts = _number(net, entry, "volts")
    amps = _number(net, entry, "amps")
    fault = _number(net, entry, "fault_amps")
    rise = _number(net, entry, "rise_k")
    source = entry.get("source")
    for key, value in (("amps", amps), ("fault_amps", fault), ("rise_k", rise)):
        if value is not None and value <= 0:
            raise ForgeError(f'{CONFIG}: [nets."{net}"]: {key} must be more than 0')
    if source is not None and (not isinstance(source, str) or not source.strip()):
        raise ForgeError(
            f'{CONFIG}: [nets."{net}"]: source is the reference of the part the '
            'current comes from, such as "J1"'
        )
    load = entry.get("load")
    if load is not None and (not isinstance(load, str) or not load.strip()):
        raise ForgeError(
            f'{CONFIG}: [nets."{net}"]: load is the reference of the part the '
            'current goes to, such as "U3"'
        )
    if amps is None and (
        fault is not None or rise is not None or source or load is not None
    ):
        raise ForgeError(
            f'{CONFIG}: [nets."{net}"]: fault_amps, rise_k, source and load go '
            "with amps, the current the net carries"
        )
    if amps is not None and not source:
        raise ForgeError(
            f'{CONFIG}: [nets."{net}"]: amps needs source, the reference of the '
            'part the current comes from, such as source = "J1"'
        )
    return NetSpec(
        volts=volts, amps=amps, fault_amps=fault, source=source,
        rise_k=10.0 if rise is None else rise, load=load,
    )  # fmt: skip


def net_specs(repo: Path, board: str | tuple[str, ...]) -> dict[str, NetSpec]:
    """What the board declares for each net, as {net: NetSpec}.

        [nets."+3V3"]
        volts = 3.3

        [nets.VBAT]
        volts = 4.2
        amps = 2.0          # what it carries, steady
        fault_amps = 3.0    # optional: what it must survive
        source = "J1"       # the part the current comes from
        rise_k = 10         # optional: the temperature rise allowed, K
        load = "U3"         # optional: the part it goes to

    A net is named as the netlist names it. `volts` is the highest DC the
    net runs at, which is where a ceramic capacitor on it keeps the least.
    `[boards.<name>.nets]` adds to `[nets]` for one board, net by net and
    key by key: two boards in a repo can both have a VOUT and run it at
    different voltages.
    """
    cfg = load_repo_toml(repo, CONFIG)
    names = (board,) if isinstance(board, str) else board
    boards = cfg.get("boards", {})
    own = next((boards[n] for n in names if n and n in boards), {})
    merged: dict[str, dict] = {}
    for where, table in (
        ("[nets]", cfg.get("nets", {})),
        ("its own nets", own.get("nets", {})),
    ):
        if not isinstance(table, dict):
            raise ForgeError(f"{CONFIG}: {where} must be a table of nets")
        for net, entry in table.items():
            if not isinstance(entry, dict) or not entry or set(entry) - set(_NET_KEYS):
                _net_spec(net, entry)  # raises, naming the keys
            merged[net] = {**merged.get(net, {}), **entry}
    return {net: _net_spec(net, entry) for net, entry in merged.items()}


def net_config(repo: Path, board: str | tuple[str, ...]) -> dict[str, float]:
    """The DC voltage the board declares for each net, as {net: volts}:
    the nets of net_specs that give one."""
    return {
        net: spec.volts
        for net, spec in net_specs(repo, board).items()
        if spec.volts is not None
    }
