"""Splice kforge's gate/doctor/harness-sync mise task stubs into a board
repo's mise.toml - the same version-stamped, self-enforcing splice
mechanism kforge.harness.sync uses for CLAUDE.md (see kforge.harness.splice),
so "mise run kforge:gate-fab" keeps working as kforge itself changes.

Namespaced kforge:*, not kicad:* - ICARUS and IDEN45 already use kicad:*
for their own board-specific automation (kicad:doctor means "verify the
headless KiCad toolchain", not "is this repo ready for kforge") - kforge:*
guarantees no collision with those.

Two things the stubs adapt to, both found in a repo with three boards that
pins kforge by SHA in pyproject.toml:

  * Bare `kforge` resolves to whatever is first on PATH, not the pinned SHA,
    so a repo that pins kforge gets `uv run kforge`.
  * A gate run at the repo root cannot tell which of several boards to
    check. Each .kicad_pcb then gets its own kforge:gate-<stage>:<board>
    task with explicit --sch and --pcb, and kforge:gate-<stage> runs them
    all in turn.
"""

from __future__ import annotations

import re
import shlex
import tomllib
from pathlib import Path

from kforge import ForgeError, __version__
from kforge.config import is_kicad_backup, named_pairs, read_toml
from kforge.harness.splice import repo_file, splice
from kforge.toml_write import toml_escape

MARK_BEGIN = "# kforge:begin v{version}"
MARK_END = "# kforge:end"
BEGIN_RE = re.compile(r"#\s*k?forge:begin\s+v([0-9][0-9A-Za-z.+!]*)")
END_RE = re.compile(r"#\s*k?forge:end")

_STAGES = (
    ("sch", "schematic-stage"),
    ("layout", "layout-stage"),
    ("fab", "fab-stage"),
)
_OTHER = (
    ("kforge:doctor", "Check this repo is ready for kforge", "doctor"),
    (
        "kforge:harness-sync",
        "Refresh the generated CLAUDE.md block and mise tasks",
        "harness sync",
    ),
)
# Folders that hold copies, backups or outputs of a board, never a board.
_NOT_BOARDS = {
    ".git",
    ".venv",
    ".history",
    "node_modules",
    "production",
    "build",
    # Copies of a repo or of kforge, as kforge.config.COPIES lists them.
    ".claude",
    "kicad-forge-src",
}


def _pins_forge(repo: Path) -> bool:
    pyproject = repo / "pyproject.toml"
    if not pyproject.exists():
        return False
    sources = read_toml(pyproject).get("tool", {}).get("uv", {})
    return "kicad-forge" in sources.get("sources", {})


def boards(repo: Path) -> list[tuple[str, str | None, str]]:
    """(name, schematic, board) for every .kicad_pcb in the repo, paths
    relative to it. A board's schematic is the one kforge.toml's [board]
    or [boards.<name>] names with it, drawn yet or not (and a
    [boards.<name>] board goes by that name); else the .kicad_sch of its own name,
    else its folder's one root sheet (a .kicad_sch named for a .kicad_pro);
    none when neither settles it."""
    pairs = {(repo / p.pcb).resolve(): p for p in named_pairs(repo)}
    out = []
    for pcb in sorted(repo.rglob("*.kicad_pcb")):
        rel = pcb.relative_to(repo)
        if _NOT_BOARDS & set(rel.parts[:-1]) or is_kicad_backup(rel):
            continue
        if (pair := pairs.get(pcb.resolve())) is not None:
            name = pair.name or pcb.stem
            out.append((name, pair.sch.as_posix(), rel.as_posix()))
            continue
        own = pcb.with_suffix(".kicad_sch")
        roots = [
            p.with_suffix(".kicad_sch")
            for p in sorted(pcb.parent.glob("*.kicad_pro"))
            if p.with_suffix(".kicad_sch").exists()
        ]
        sch = own if own.exists() else (roots[0] if len(roots) == 1 else None)
        out.append(
            (
                pcb.stem,
                sch.relative_to(repo).as_posix() if sch else None,
                rel.as_posix(),
            )
        )
    return sorted(out)


# A board repo's file names are data from outside kforge, and they end up in
# a command a shell runs. mise renders these before the shell does, even
# inside quotes, and its templates can run programs.
_TEMPLATE_MARKS = ("{{", "{%", "{#")


def _arg(path: str) -> str:
    """A repo path as one shell argument that cannot be read as an option."""
    if any(mark in path for mark in _TEMPLATE_MARKS):
        raise ForgeError(
            f"{path!r}: mise would run this path as a template; rename the "
            "file, then sync again"
        )
    return shlex.quote(f"./{path}" if path.startswith("-") else path)


def _task_names(found) -> list[str]:
    """One task-name suffix per board: its stem with anything outside
    [A-Za-z0-9._-] replaced, numbered where two boards come out the same."""
    names: list[str] = []
    for stem, _, _ in found:
        base = re.sub(r"[^A-Za-z0-9._-]", "_", stem) or "board"
        name, n = base, 1
        while name in names:
            n += 1
            name = f"{base}-{n}"
        names.append(name)
    return names


def _task(name: str, desc: str, run) -> list[str]:
    def quoted(s: str) -> str:
        return f'"{toml_escape(s)}"'

    value = (
        quoted(run)
        if isinstance(run, str)
        else "[" + ", ".join(quoted(r) for r in run) + "]"
    )
    return [
        f"[tasks.{quoted(name)}]",
        f"description = {quoted(desc)}",
        f"run = {value}",
        "",
    ]


def block_text(repo: Path | None = None) -> str:
    repo = Path(repo) if repo else None
    kforge = "uv run kforge" if repo and _pins_forge(repo) else "kforge"
    found = boards(repo) if repo else []
    names = _task_names(found)
    lines: list[str] = []
    for stage, what in _STAGES:
        gate = f"{kforge} gate --stage {stage}"
        if len(found) < 2:
            lines += _task(f"kforge:gate-{stage}", f"Run kforge's {what} gates", gate)
            continue
        runs = []
        for name, (_, sch, pcb) in zip(names, found):
            run = gate + (f" --sch {_arg(sch)}" if sch else "") + f" --pcb {_arg(pcb)}"
            runs.append(run)
            lines += _task(
                f"kforge:gate-{stage}:{name}",
                f"Run kforge's {what} gates on {name}",
                run,
            )
        lines += _task(
            f"kforge:gate-{stage}", f"Run kforge's {what} gates on every board", runs
        )
    for name, desc, command in _OTHER:
        lines += _task(name, desc, f"{kforge} {command}")
    return "\n".join(lines).rstrip("\n") + "\n"


def installed_block_version(repo: Path) -> str | None:
    """The version stamped in <repo>/mise.toml's begin marker, or None if
    there is no mise.toml, or it has no kforge block yet."""
    mise_toml = Path(repo) / "mise.toml"
    if not mise_toml.exists():
        return None
    m = BEGIN_RE.search(mise_toml.read_text())
    return m.group(1) if m else None


# What a task in the block may hold when kforge wrote it.
_OWN_KEYS = {"description", "alias", "run"}


def _generated(run: str) -> bool:
    """A command some kforge has written into the block: `kforge` or its old
    name `forge`, pinned through uv or not, running a gate stage on a board,
    doctor, or the sync."""
    try:
        words = shlex.split(run)
    except ValueError:
        return False
    if words[:2] == ["uv", "run"]:
        words = words[2:]
    if not words or words[0] not in ("kforge", "forge"):
        return False
    rest = words[1:]
    if rest in (["doctor"], ["harness", "sync"]):
        return True
    if rest[:2] != ["gate", "--stage"] or rest[2:3] not in (
        ["sch"],
        ["layout"],
        ["fab"],
    ):
        return False
    left = rest[3:]
    for flag, suffix in (("--sch", ".kicad_sch"), ("--pcb", ".kicad_pcb")):
        if left[:1] == [flag]:
            taken = _path_words(left[1:], suffix)
            if not taken:
                return False
            left = left[1 + taken :]
    return not left


# What a shell acts on. A word holding one is a command, not part of a path.
_SHELL = set(";|&$<>`()")


def _path_words(words: list[str], suffix: str) -> int:
    """How many of WORDS make up one board path ending in SUFFIX, or 0.

    A quoted path is one word. kforge 0.1.0 wrote a path with a space in it
    unquoted, so an old block's path runs over several words; it ends at
    the first that carries the file's suffix.
    """
    if words[:1] and words[0].endswith(suffix):
        return 1
    for n, word in enumerate(words, start=1):
        if word.startswith("-") or _SHELL & set(word):
            return 0
        if word.endswith(suffix):
            return n
    return 0


def hand_written(block: str) -> list[str]:
    """What the text between the markers holds that no kforge wrote, one
    line each: a comment, a task setting kforge never writes, or a command
    that is not a generated one. The block is regenerated whole, so each of
    these is about to be lost."""
    found = []
    try:
        tasks = tomllib.loads(block).get("tasks", {})
    except tomllib.TOMLDecodeError:
        return ["the block could not be read as TOML, so nothing in it was checked"]
    for name, task in tasks.items():
        if not isinstance(task, dict):
            found.append(f"{name}: {task!r}")
            continue
        for key, value in task.items():
            if key not in _OWN_KEYS:
                found.append(f"{name}: {key} = {_as_toml(value)}")
        run = task.get("run", "")
        for command in run if isinstance(run, list) else [run]:
            if not isinstance(command, str) or not _generated(command):
                found.append(f"{name}: run = {command}")
    comments = [
        line.strip() for line in block.splitlines() if line.lstrip().startswith("#")
    ]
    if comments:
        found.append(f"{len(comments)} comment line(s), the first: {comments[0]}")
    return found


def _as_toml(value) -> str:
    if isinstance(value, str):
        return f'"{toml_escape(value)}"'
    if isinstance(value, list):
        return "[" + ", ".join(_as_toml(v) for v in value) + "]"
    return str(value)


def _block_body(text: str) -> str | None:
    """The text between the markers, or None when there is no marker pair."""
    begin = BEGIN_RE.search(text)
    if begin is None:
        return None
    end = END_RE.search(text, begin.end())
    if end is None:
        return None
    return text[begin.end() : end.start()]


def _new_block(repo: Path) -> str:
    return f"{MARK_BEGIN.format(version=__version__)}\n{block_text(repo)}{MARK_END}\n"


def sync_repo(repo: Path) -> str:
    """Splice the generated task-stub block into <repo>/mise.toml. Returns
    "created"/"updated"/"unchanged", the same contract as
    kforge.harness.sync.sync_repo."""
    repo = Path(repo)
    mise_toml = repo_file(repo, "mise.toml")
    new_block = _new_block(repo)

    if not mise_toml.exists():
        mise_toml.write_text(new_block)
        return "created"

    text = mise_toml.read_text()
    new_content = splice(text, new_block, BEGIN_RE, END_RE)
    if new_content == text:
        return "unchanged"
    # The block is replaced whole. Lines someone added between the markers
    # go with it, and the board they served loses a check without a word:
    # say which, so they can be kept outside the markers.
    body = _block_body(text)
    lost = hand_written(body) if body is not None else []
    mise_toml.write_text(new_content)
    if lost:
        print(
            "harness: mise.toml's kforge block held lines kforge did not "
            "write; the sync replaced them:"
        )
        for line in lost:
            # The repo's own text, echoed to a terminal: nothing in it gets
            # to move the cursor or clear the screen.
            shown = "".join(c if c.isprintable() else repr(c)[1:-1] for c in line)
            print(f"harness:   {shown}")
        print(
            "harness: a task of your own belongs outside the kforge:begin and "
            "kforge:end markers, where a sync leaves it alone"
        )
    return "updated"
