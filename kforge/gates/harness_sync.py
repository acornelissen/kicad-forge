"""HARNESS-SYNC: a repo's generated CLAUDE.md block must be current.

Origin: a wrong rule sat unchallenged in ICARUS's CLAUDE.md for months -
nothing ever checked whether the hand-written hardware rules were still
correct, so a stale, wrong belief just sat there. `kforge harness sync`
(kforge.harness.sync) writes a version-stamped block; this gate is what
makes that self-enforcing, by failing the moment the installed block falls
behind the kforge version actually running the check.

A repo with no block is not refused: the block is for repos that work with
an agent, and one that never asked for it has nothing to keep in step.
"""

from __future__ import annotations

from kforge import __version__
from kforge.gates.base import Context, Finding, finish, na
from kforge.harness.sync import installed_block_version


class HarnessSync:
    id = "HARNESS-SYNC"
    what = "the rules kforge generated into CLAUDE.md and mise.toml are this version's"
    stages = frozenset({"fab"})
    origin = "a wrong rule sat unchallenged in ICARUS's CLAUDE.md for months"

    def run(self, ctx: Context):
        installed = installed_block_version(ctx.repo)

        # The block is for repos that work with an agent. One without it
        # has nothing to keep in step, and is not refused for that.
        if installed is None:
            return na(
                self,
                "no kforge block in CLAUDE.md; kforge harness sync writes one "
                "for a repo that works with an agent",
            )
        findings = []
        if installed != __version__:
            findings.append(
                Finding(
                    key="block",
                    detail=(
                        f"installed block is v{installed}, kforge is running "
                        f"v{__version__} — run: kforge harness sync"
                    ),
                )
            )

        return finish(self, ctx, findings, f"installed block version: {installed!r}")
