"""kforge doctor <repo>: is a board repo ready for kforge, in one command.

Reuses the same checks a real onboarding used to run by hand - can kforge
find the board files, does a kicad-cli binary resolve, is the generated
harness block current - and reports them together instead of a manual
checklist. Those three are what the gates need, and fail doctor.

It also checks the tools only some stages need: SKiDL (writing the
circuit), KiCad's symbol and footprint libraries, a Python with pcbnew
(every board command), and Java 25 with the Freerouting jar (board route).
A missing one is reported with the command it blocks, but doctor still
passes, so a repo that only runs gates is not refused. The same goes for a
schematic kforge.toml names that is not drawn yet.
"""

from __future__ import annotations

import importlib.metadata
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError, __version__
from kforge.cli.discover import discover
from kforge.harness.mise_stubs import boards
from kforge.harness.sync import installed_block_version
from kforge.kicad import kicad_cli


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    ok: bool
    detail: str
    # None: gates need it, and doctor fails without it. Otherwise the
    # commands that need it; doctor reports it missing but still passes.
    needed_for: str | None = None


def _board_files(repo: Path) -> DoctorCheck:
    try:
        sch, pcb = discover(repo)
    except ForgeError as e:
        return _per_project_boards(repo, e)
    if sch is None and pcb is None:
        return DoctorCheck("board files", False, "no .kicad_sch or .kicad_pcb found")
    # kforge.toml may name a file before it is drawn, as a board fresh from
    # `kforge new` does. Say so; a path printed after OK reads as found.
    if sch is not None and not sch.exists():
        return DoctorCheck(
            "board files",
            False,
            f"{sch} is named in kforge.toml and not there yet; `kforge next` "
            "says what draws it",
            "kforge gate",
        )
    if pcb is not None and not pcb.exists():
        return DoctorCheck("board files", True, f"sch={sch}, pcb={pcb} (not there yet)")
    return DoctorCheck("board files", True, f"sch={sch}, pcb={pcb}")


def _per_project_boards(repo: Path, ambiguous: ForgeError) -> DoctorCheck:
    """A repo with no single board can still be ready: one board per KiCad
    project, each gated by the per-board task the harness generates with
    explicit --sch and --pcb. Judge it the way those tasks will run."""
    found = boards(repo)
    if len(found) < 2:
        return DoctorCheck("board files", False, str(ambiguous))
    unpaired = [pcb for _, sch, pcb in found if sch is None]
    if unpaired:
        return DoctorCheck(
            "board files",
            False,
            f"no schematic pairs with {', '.join(unpaired)}: name it after the"
            " board or give its folder one root sheet (.kicad_sch named for a"
            " .kicad_pro)",
        )
    names = ", ".join(name for name, _, _ in found)
    return DoctorCheck(
        "board files", True, f"{len(found)} boards, one per KiCad project: {names}"
    )


def _kicad_cli() -> DoctorCheck:
    try:
        exe = kicad_cli()
    except ForgeError as e:
        return DoctorCheck("kicad-cli", False, str(e))
    return DoctorCheck("kicad-cli", True, exe)


def _harness_sync(repo: Path) -> DoctorCheck:
    installed = installed_block_version(repo)
    if installed is None:
        return DoctorCheck(
            "harness sync",
            False,
            "no kforge block in CLAUDE.md - run: kforge harness sync",
        )
    if installed != __version__:
        return DoctorCheck(
            "harness sync",
            False,
            f"installed block is v{installed}, kforge is v{__version__} - "
            "run: kforge harness sync",
        )
    return DoctorCheck("harness sync", True, f"v{installed}")


def _pcbnew() -> DoctorCheck:
    from kforge.board import kicad_python

    need = "board commands"
    try:
        exe = kicad_python()
    except ForgeError as e:
        return DoctorCheck("pcbnew", False, str(e), need)
    # In an empty folder of kforge's own: `python -c` puts the working
    # folder first on the import path, and a board repo is someone else's
    # files. One holding a pcbnew.py would have had it run here.
    try:
        with tempfile.TemporaryDirectory(prefix="kforge-doctor-") as empty:
            r = subprocess.run(
                [exe, "-c", "import pcbnew; print(pcbnew.Version())"],
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
                cwd=empty,
            )
    except (OSError, subprocess.TimeoutExpired) as e:
        return DoctorCheck("pcbnew", False, f"{exe} did not run: {e}", need)
    if r.returncode != 0:
        why = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["no output"]
        return DoctorCheck(
            "pcbnew",
            False,
            f"{exe} cannot import pcbnew ({why[0]}); set KFORGE_KICAD_PYTHON to"
            " KiCad's bundled Python",
            need,
        )
    return DoctorCheck("pcbnew", True, f"{exe} (pcbnew {r.stdout.strip()})", need)


def _java() -> DoctorCheck:
    from kforge.board import java_major, require_java

    need = "kforge board route"
    try:
        exe = require_java()
    except ForgeError as e:
        return DoctorCheck("java", False, str(e), need)
    return DoctorCheck("java", True, f"{exe} (Java {java_major(exe)})", need)


def _freerouting() -> DoctorCheck:
    from kforge.board import freerouting_jar

    need = "kforge board route"
    jar = freerouting_jar()
    if not jar.is_file():
        return DoctorCheck(
            "freerouting",
            False,
            f"no jar at {jar}; download Freerouting 2.4.1 there or set"
            " KFORGE_FREEROUTING_JAR",
            need,
        )
    return DoctorCheck("freerouting", True, str(jar), need)


def _skidl() -> DoctorCheck:
    """SKiDL in the environment kforge runs in. A board repo that keeps
    SKiDL in a different environment of its own still works; this is where
    the kicad-forge[skidl] extra puts it."""
    need = "writing the circuit in SKiDL"
    try:
        version = importlib.metadata.version("skidl")
    except importlib.metadata.PackageNotFoundError:
        return DoctorCheck(
            "skidl",
            False,
            "not installed beside kforge; install kicad-forge[skidl]",
            need,
        )
    return DoctorCheck("skidl", True, f"SKiDL {version}", need)


def _library(kind: str, variable: str, need: str) -> DoctorCheck:
    """One of KiCad's own library folders: named by its variable, or found
    where a stock install keeps it."""
    import os

    from kforge.kicad import STOCK, stock_library_dir

    named = os.environ.get(variable)
    folder = Path(named) if named else stock_library_dir(kind)
    if folder is None or not folder.is_dir():
        where = named or " or ".join(f"{root}/{kind}" for root in STOCK)
        return DoctorCheck(
            kind,
            False,
            f"KiCad's {kind} library is not at {where}; set {variable} to it",
            need,
        )
    return DoctorCheck(kind, True, str(folder), need)


def run_doctor(repo: Path) -> tuple[DoctorCheck, ...]:
    return (
        _board_files(repo),
        _kicad_cli(),
        _harness_sync(repo),
        _skidl(),
        _library("symbols", "KICAD10_SYMBOL_DIR", "kforge sch render"),
        _library("footprints", "KICAD10_FOOTPRINT_DIR", "board commands"),
        _library("3dmodels", "KICAD10_3DMODEL_DIR", "kforge board step"),
        _pcbnew(),
        _java(),
        _freerouting(),
    )
