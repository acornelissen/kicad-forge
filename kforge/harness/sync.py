"""Install the generated CLAUDE.md rules block and the mise task stubs into
a board repo. `kforge/cli/__init__.py`'s `kforge harness sync`
subcommand is a thin wrapper around `sync_repo()` below.

Three layers of governance, weakest to strongest: a skill (workflow
guidance), this generated CLAUDE.md block, and hooks. The skill and the
hooks ship in the kicad-forge Claude Code plugin (skills/, hooks/). The block is version-stamped in its own
begin marker so a stale copy can be detected mechanically — see
kforge.gates.harness_sync.HarnessSync — rather than trusted to stay
current. That mechanical check exists because a wrong rule sat
unchallenged in one board repo's CLAUDE.md for months.
"""

from __future__ import annotations

import importlib.resources
import re
from pathlib import Path

from kforge import __version__
from kforge.harness import mise_stubs
from kforge.harness.splice import repo_file, splice

MARK_BEGIN = "<!-- kforge:begin v{version} -->"
MARK_END = "<!-- kforge:end -->"
# k?forge: a block written while the command was `forge` is found and
# replaced like any other out-of-date block.
# The version is whatever the release is called: 0.2.0rc1 and 0.2.0.dev3
# are versions too, and digits and dots alone lost the block of each.
BEGIN_RE = re.compile(r"<!--\s*k?forge:begin\s+v([0-9][0-9A-Za-z.+!]*)\s*-->")
END_RE = re.compile(r"<!--\s*k?forge:end\s*-->")


def block_text() -> str:
    """The generated hardware-rules block, packaged as kforge/harness/block.md."""
    return importlib.resources.files("kforge.harness").joinpath("block.md").read_text()


def installed_block_version(repo: Path) -> str | None:
    """The version stamped in <repo>/CLAUDE.md's begin marker, or None if
    there is no CLAUDE.md, or it has no kforge block yet."""
    claude_md = Path(repo) / "CLAUDE.md"
    if not claude_md.exists():
        return None
    m = BEGIN_RE.search(claude_md.read_text())
    return m.group(1) if m else None


def _new_block() -> str:
    return f"{MARK_BEGIN.format(version=__version__)}\n{block_text()}{MARK_END}\n"


# Rule files earlier releases wrote into <repo>/.claude for the hookify
# plugin. The kicad-forge Claude Code plugin's own hook (hooks/guard.py)
# enforces the same rules now, so sync removes these copies. Only these
# exact names: anything else in .claude belongs to the repo.
OLD_HOOKIFY_RULES = (
    "hookify.forge-export-layers.local.md",
    "hookify.forge-pcb-text-edit.local.md",
    "hookify.forge-value-parity.local.md",
)


def _remove_old_hookify_rules(repo: Path) -> list[str]:
    removed = []
    for name in OLD_HOOKIFY_RULES:
        rule = Path(repo) / ".claude" / name
        if rule.is_file() and not rule.is_symlink():
            rule.unlink()
            removed.append(name)
    return removed


def sync_repo(repo: Path) -> str:
    """Splice the generated block into <repo>/CLAUDE.md, splice kforge's mise
    task stubs into <repo>/mise.toml, and remove hookify rule files earlier
    releases wrote. Returns "created" if CLAUDE.md did not exist, "updated"
    if its content changed, or "unchanged" if a second sync has nothing new
    to write - all three describe CLAUDE.md specifically, not the side
    effects.

    The skill and the hooks come from the kicad-forge Claude Code plugin,
    not from sync.
    """
    repo = Path(repo)
    claude_md = repo_file(repo, "CLAUDE.md")
    repo_file(repo, "mise.toml")  # refuse before anything is written
    new_block = _new_block()

    if not claude_md.exists():
        claude_md.write_text(new_block)
        result = "created"
    else:
        text = claude_md.read_text()
        new_content = splice(text, new_block, BEGIN_RE, END_RE)
        if new_content == text:
            result = "unchanged"
        else:
            claude_md.write_text(new_content)
            result = "updated"

    for name in _remove_old_hookify_rules(repo):
        print(
            f"harness: removed .claude/{name}; the kicad-forge plugin's hook replaces it"
        )
    mise_stubs.sync_repo(repo)
    return result
