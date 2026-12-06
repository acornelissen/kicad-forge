"""HARNESS-SYNC: the generated CLAUDE.md block must be present and current.

Origin: a wrong rule sat unchallenged in ICARUS's CLAUDE.md for months -
nothing ever checked whether the hand-written hardware rules were still
correct, so a stale, wrong belief just sat there. `kforge harness sync`
(kforge.harness.sync) writes a version-stamped block; this gate is what
makes that self-enforcing, by failing the moment the installed block goes
missing or falls behind the kforge version actually running the check.
"""

from __future__ import annotations

from kforge import __version__
from kforge.gates.base import Context, Finding, finish
from kforge.harness.sync import installed_block_version


class HarnessSync:
    id = "HARNESS-SYNC"
    stages = frozenset({"fab"})
    origin = "a wrong rule sat unchallenged in ICARUS's CLAUDE.md for months"

    def run(self, ctx: Context):
        installed = installed_block_version(ctx.repo)

        findings = []
        if installed is None:
            findings.append(
                Finding(
                    key="block",
                    detail="no kforge block in CLAUDE.md — run: kforge harness sync",
                )
            )
        elif installed != __version__:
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
