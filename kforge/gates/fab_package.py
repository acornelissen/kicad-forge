"""FAB-PACKAGE: the fab package on disk was written from this board.

Origin: none of gerbers.zip, bom.csv or cpl.csv says which state of the
board it came from. A package left in the repo after a part moved, a value
changed or a track was re-routed is indistinguishable from a current one,
and on order day it is the package, not the board, that is uploaded.
`kforge next` could only say a package on disk was "not known to match".

`kforge board fab` records what it wrote from and for
(kforge.board.package), and this gate reads that record back against the
board and kforge.toml as they are now:

  - written from another state of the board, of the files it reads (the
    KiCad project, the repo's rotation facts) or of kforge.toml's settings
    for it: write it again;
  - its JLCPCB placement file puts a part where this kforge does not: a
    rotation kforge ships was corrected since;
  - a file in it changed or went missing since it was written;
  - written for another house than kforge.toml names: the fab gates
    checked the board against kforge.toml's house, not that one;
  - a file that would be uploaded with it, a BOM or CPL from another run
    or house, that the record does not list;
  - a record from before kforge kept the house and settings: write it
    again;
  - no record at all: a package from before kforge kept one, or made by
    hand, which nothing can vouch for.

It also reads the JLCPCB placement files other tools left under the
board's folder, any CSV with JLCPCB's columns, and names each part one
places where kforge would not (kforge.board.placements). IDEN45's T45 v6.2
package came from its own script, with ten parts at their footprints'
KiCad origins and not their centres, and passed every gate. Such a file
that is the record of an order already placed is accepted as that.

A folder is a package when it holds the record or any file `board fab`
writes, so deleting gerbers.zip leaves an incomplete package, not none.
It is n/a when the board has neither: writing one is `board fab`'s job,
and this checks only that one which exists is the board's. A package that
is the record of an order already placed, and is meant to stay as it was
sent, or a second package kept for another house on purpose, is accepted
with that reason. It refuses when kforge.toml names a house kforge has no
facts for, since there is then nothing to compare a package with.
"""

from __future__ import annotations

import shlex

from kforge import ForgeError, __version__
from kforge.board.package import packages, record
from kforge.board.placements import judge, other_files, placed_now
from kforge.gates.base import (
    UNCHECKED_KEY,
    Context,
    Finding,
    finish,
    na,
    unchecked,
)


class FabPackage:
    id = "FAB-PACKAGE"
    what = "each fab package is whole and this board's as it is now, and each JLCPCB placement file puts parts right"
    stages = frozenset({"fab"})
    origin = (
        "a package left on disk after the board changed looks like a current "
        "one, and the package is what gets uploaded"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        try:
            found = packages(ctx.repo, ctx.pcb)
            others = self._others(ctx, [p.folder for p in found])
        except (ForgeError, OSError) as e:
            return unchecked(self, f"the fab packages could not be compared: {e}")
        if not found and not others:
            return na(self, "no fab package for this board in the repo")

        def where(folder):
            try:
                return folder.relative_to(ctx.repo.resolve()).as_posix() or "."
            except ValueError:
                return str(folder)

        again = "Write it again: kforge board fab --pcb {pcb} --out {out}"
        findings, notes, warnings = [], [], []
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
                    warnings.append(
                        f"the package in {folder} was written by kforge "
                        f"{p.kforge}; this is {__version__}. Write it again "
                        "before ordering if the release notes between them "
                        "touch the fab output"
                    )
                continue
            pcb = shlex.quote(where(ctx.pcb.resolve()))
            out = shlex.quote(folder)
            # Written again for the house it was written for, unless the
            # finding is that it is the wrong one.
            fab = f" --fab {shlex.quote(p.house)}" if p.house else ""
            leftovers = iter(p.leftovers)
            for state, detail in p.problems or [(p.state, p.detail)]:
                if state == "leftover":
                    findings.append(
                        Finding(
                            key=f"leftover:{folder}/{next(leftovers)}",
                            detail=f"the package in {folder}: {detail}. Remove "
                            "it, or write the package to a folder of its own",
                        )
                    )
                    continue
                if state == "house":
                    findings.append(
                        Finding(
                            key=f"house:{folder}",
                            detail=f"the package in {folder}: {detail}. "
                            + again.format(pcb=pcb, out=out)
                            + ", or accept it if it is kept for "
                            f"{p.house} on purpose",
                        )
                    )
                    continue
                key = {
                    "stale": "stale", "changed": "changed", "legacy": "legacy",
                    "unknown": "no-record",
                }[state]  # fmt: skip
                findings.append(
                    Finding(
                        key=f"{key}:{folder}",
                        detail=f"the package in {folder}: {detail}. "
                        + again.format(pcb=pcb, out=out)
                        + fab,
                    )
                )
        said = []
        if found:
            current = sum(1 for p in found if p.state == "current")
            said.append(
                f"{len(found)} package(s) for this board, {current} written from "
                "it as it is now"
            )
        if others:
            wrong, more = self._judge_others(ctx, others, where, shared)
            findings += wrong
            notes += more
            said.append(f"{len(others)} placement file(s) by other tools compared")
        return finish(
            self,
            ctx,
            findings,
            "; ".join(said),
            notes=notes,
            warnings=warnings,
        )

    def _others(self, ctx: Context, folders: list) -> list:
        """The placement files other tools wrote for this board. Only
        JLCPCB places by EasyEDA's footprints, so another house's file,
        which can have the same columns, is not held to them."""
        assert ctx.pcb is not None
        if record(ctx.repo, ctx.pcb)["fab"]["vendor"] != "JLCPCB":
            return []
        return other_files(ctx.pcb.resolve(), folders)

    def _judge_others(self, ctx: Context, files: list, where, shared: bool):
        assert ctx.pcb is not None
        findings, notes = [], []
        if shared:
            # Whose each is cannot be told from the file, and held to the
            # wrong board every part in it is out of place.
            names = ", ".join(where(f) for f in files)
            return [
                Finding(
                    key=f"no-record:{where(f)}",
                    detail=(
                        f"{names}: several boards share this folder, and a "
                        "placement file does not say which it is for. Write "
                        "each board's package with kforge board fab, or keep "
                        "each board in a folder of its own"
                    ),
                )
                for f in files[:1]
            ], notes
        try:
            now, either_way = placed_now(ctx.pcb, ctx.repo)
        except ForgeError as e:
            return [
                Finding(
                    key=f"{UNCHECKED_KEY}:{where(f)}",
                    detail=f"{where(f)} cannot be compared with the board: {e}",
                )
                for f in files
            ], notes
        for f in files:
            j = judge(f, now, either_way)
            if j.problem:
                findings.append(
                    Finding(
                        key=f"placement:{where(f)}",
                        detail=(
                            f"{where(f)}: {j.problem}. Correct it, or write the "
                            "package with kforge board fab; accept it if it is "
                            "the record of an order already placed"
                        ),
                    )
                )
            if j.moved:
                notes.append(
                    f"{where(f)} is measured from another origin, "
                    f"({j.moved[0]:g}, {j.moved[1]:g}) mm from the board file's: "
                    "its Gerbers and drill files must be plotted from the same one"
                )
        return findings, notes
