"""Marker-comment splice mechanism shared by kforge's generated blocks:
CLAUDE.md's HTML-comment markers (kforge.harness.sync) and mise.toml's
TOML-comment markers (kforge.harness.mise_stubs) both use this to find,
replace, or append a version-stamped block without ever touching
hand-written content outside its markers.
"""

from __future__ import annotations

import re
from pathlib import Path

from kforge import ForgeError


def repo_file(repo: Path, name: str) -> Path:
    """<repo>/<name>, refused when it is a link that leaves the repo. A
    board repo is third-party data, and sync promises to write only inside
    it; a link to the repo's own AGENTS.md is fine."""
    path = Path(repo) / name
    if not path.resolve().is_relative_to(Path(repo).resolve()):
        raise ForgeError(
            f"{path} is a link to a file outside the repo; sync writes only inside it"
        )
    return path


def splice(text: str, new_block: str, begin_re: re.Pattern, end_re: re.Pattern) -> str:
    """Replace the marker pair `begin_re` finds through `end_re` with
    new_block, wherever it sits; append when no marker pair is found."""
    m = begin_re.search(text)
    if m is not None:
        e = end_re.search(text, m.end())
        if e is None:
            # begin marker with no matching end: treat as no marker pair.
            return append_block(text, new_block)
        end = e.end()
        if end < len(text) and text[end] == "\n":
            end += 1
        return text[: m.start()] + new_block + text[end:]
    return append_block(text, new_block)


def append_block(text: str, new_block: str) -> str:
    if text.strip() == "":
        return new_block
    return text.rstrip("\n") + "\n\n" + new_block
