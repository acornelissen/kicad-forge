"""FAB-PACKAGE: the fab package on disk was written from this board.

Origin: none of gerbers.zip, bom.csv or cpl.csv says which state of the
board it came from. A package left in the repo after a part moved, a value
changed or a track was re-routed is indistinguishable from a current one,
and on order day it is the package, not the board, that is uploaded.
`kforge next` could only say a package on disk was "not known to match".

`kforge board fab` records what it wrote from (kforge.board.package), and
this gate reads that record back against the board as it is now:

  - written from another state of the board: write it again;
  - a file in it changed or went missing since it was written;
  - no record at all: a package from before kforge kept one, or made by
    hand, which nothing can vouch for.

It is n/a when the board has no package: writing one is `board fab`'s job,
and this checks only that one which exists is the board's. A package that
is the record of an order already placed, and is meant to stay as it was
sent, is accepted with that reason.
"""

from __future__ import annotations

import shlex

from kforge import __version__
from kforge.board.package import packages
from kforge.gates.base import Context, Finding, Warning_, finish, na


class FabPackage:
    id = "FAB-PACKAGE"
    what = "the fab package on disk was written from the board as it is now"
    stages = frozenset({"fab"})
    origin = (
        "a package left on disk after the board changed looks like a current "
        "one, and the package is what gets uploaded"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        found = packages(ctx.repo, ctx.pcb)
        if not found:
            return na(self, "no fab package for this board in the repo")

        def where(folder):
            try:
                return folder.relative_to(ctx.repo.resolve()).as_posix() or "."
            except ValueError:
                return str(folder)

        again = "Write it again: kforge board fab --pcb {pcb} --out {out}"
        findings, notes = [], []
        # Several boards in one folder share whatever unrecorded packages
        # lie under it: none can be told to be this board's, and saying so
        # once is enough.
        shared = len(list(ctx.pcb.parent.glob("*.kicad_pcb"))) > 1
        unrecorded = [p for p in found if p.state == "unknown"]
        if shared and unrecorded:
            folders = ", ".join(where(p.folder) for p in unrecorded)
            findings.append(
                Finding(
                    key=f"no-record:{where(ctx.pcb.resolve().parent)}",
                    detail=(
                        f"{len(unrecorded)} package(s) beside this board and "
                        f"the others in its folder have no record of the board "
                        f"they were written from ({folders}), so none can be "
                        "told to be this board's. Write this board's again "
                        "with kforge board fab"
                    ),
                )
            )
        for p in found:
            if shared and p.state == "unknown":
                continue
            folder = where(p.folder)
            if p.state == "current":
                if p.kforge and p.kforge != __version__:
                    notes.append(
                        Warning_(
                            f"the package in {folder} was written by kforge "
                            f"{p.kforge}; this is {__version__}. Write it again "
                            "before ordering if the release notes between them "
                            "touch the fab output"
                        )
                    )
                continue
            key = {"stale": "stale", "changed": "changed", "unknown": "no-record"}[
                p.state
            ]
            findings.append(
                Finding(
                    key=f"{key}:{folder}",
                    detail=f"the package in {folder}: {p.detail}. "
                    + again.format(
                        pcb=shlex.quote(where(ctx.pcb.resolve())),
                        out=shlex.quote(folder),
                    ),
                )
            )
        current = sum(1 for p in found if p.state == "current")
        return finish(
            self,
            ctx,
            findings,
            f"{len(found)} package(s) for this board, {current} written from it "
            "as it is now",
            notes=notes,
        )
