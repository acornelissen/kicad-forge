"""Recorded gate overrides: kforge.overrides.toml.

You can always ship. You can never ship quietly. Every override is a dated,
reasoned entry appended to this file — never edited, never silenced.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.config import OVERRIDES, load_repo_toml, repo_path
from kforge.toml_write import toml_escape

FILE = OVERRIDES


@dataclass(frozen=True)
class Override:
    gate: str
    key: str
    because: str
    date: str
    board: str = ""  # a KiCad project's directory name; empty applies to every board


def load_overrides(repo: Path) -> list[Override]:
    data = load_repo_toml(repo, FILE)
    return [
        Override(
            gate=o["gate"],
            key=o["key"],
            because=o["because"],
            date=str(o["date"]),
            board=o.get("board", ""),
        )
        for o in data.get("override", [])
    ]


def for_board(
    overrides: list[Override], board: str | tuple[str, ...]
) -> list[Override]:
    """The entries that apply when gating a board: its own, under any name
    it answers to (kforge.config.board_names), and the repo-wide."""
    names = (board,) if isinstance(board, str) else board
    return [o for o in overrides if o.board == "" or o.board in names]


def record_override(
    repo: Path, gate: str, key: str, because: str, board: str = ""
) -> Override:
    if "\n" in because or "\r" in because:
        raise ForgeError(
            "--because must be a single line; a rationale that needs "
            "newlines belongs in a commit message or design doc, not "
            "kforge.overrides.toml"
        )
    today = datetime.datetime.now(tz=datetime.UTC).date().isoformat()
    o = Override(gate=gate, key=key, because=because, date=today, board=board)
    entry = (
        f'\n[[override]]\ngate = "{toml_escape(o.gate)}"\n'
        f'key = "{toml_escape(o.key)}"\n'
        + (f'board = "{toml_escape(o.board)}"\n' if o.board else "")
        + f'because = "{toml_escape(o.because)}"\n'
        f'date = "{o.date}"\n'
    )
    f = repo_path(repo, FILE)
    header = (
        ""
        if f.exists()
        else "# Recorded gate overrides. Never silenced, always dated.\n"
    )
    with f.open("a") as fh:
        fh.write(header + entry)
    return o
