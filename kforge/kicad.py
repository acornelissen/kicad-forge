"""kicad-cli as a subprocess. The only sanctioned KiCad interaction in 1a."""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

from kforge import ForgeError
from kforge.config import env

BUNDLED = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"

# Where a stock KiCad keeps its libraries: the macOS app bundle, then a
# Linux package. A named folder (KICAD11_SYMBOL_DIR, KICAD10_SYMBOL_DIR and
# their kin) comes before either.
STOCK = ("/Applications/KiCad/KiCad.app/Contents/SharedSupport", "/usr/share/kicad")

# The KiCad versions whose library variables kforge reads, newest first.
# Each KiCad names its own: KiCad 10 sets KICAD10_SYMBOL_DIR, KiCad 11
# KICAD11_SYMBOL_DIR, and a machine with both installed may have both set.
KICAD_MAJORS = (11, 10)
_VARIABLE_STEM = {
    "symbols": "SYMBOL_DIR",
    "footprints": "FOOTPRINT_DIR",
    "3dmodels": "3DMODEL_DIR",
}


def stock_library_dir(kind: str) -> Path | None:
    """KiCad's own "symbols", "footprints" or "3dmodels" folder, wherever
    this machine's install put it, or None when it is in none of the usual
    places."""
    for root in STOCK:
        folder = Path(root) / kind
        if folder.is_dir():
            return folder
    return None


def library_variable(kind: str) -> tuple[str, str | None]:
    """The variable naming KiCad's "symbols", "footprints" or "3dmodels"
    folder, and its value, or None when it is unset or empty.

    When the variables of more than one KiCad are set, the one of the KiCad
    whose kicad-cli kforge runs wins; when none is set, that KiCad's name
    is the one to set. Only then is kicad-cli asked its version, and a
    kicad-cli that gives none leaves the newest KiCad's variable first."""
    stem = _VARIABLE_STEM[kind]
    names = [f"KICAD{major}_{stem}" for major in KICAD_MAJORS]
    found = [name for name in names if os.environ.get(name)]
    if len(found) == 1:
        return found[0], os.environ[found[0]]
    major = kicad_major()
    if major is not None:
        mine = f"KICAD{major}_{stem}"
        names = [mine] + [n for n in names if n != mine]
    for name in names:
        if os.environ.get(name):
            return name, os.environ[name]
    return names[0], None


def library_dir(kind: str) -> Path | None:
    """KiCad's "symbols", "footprints" or "3dmodels" folder: the one its
    variable names (library_variable), else where a stock install keeps
    it. None when neither is set or found."""
    _, named = library_variable(kind)
    return Path(named) if named else stock_library_dir(kind)


@functools.lru_cache(maxsize=4)
def _version_of(cli: str) -> tuple[str, int] | None:
    try:
        r = subprocess.run(
            [cli, "version"], capture_output=True, text=True, check=False, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return None
    said = (r.stdout or "").strip()
    m = re.match(r"(\d+)\.\d+", said)
    if r.returncode != 0 or not m:
        return None
    return said.split()[0], int(m.group(1))


def kicad_version() -> tuple[str, int] | None:
    """(version, major) of the KiCad whose kicad-cli kforge runs, such as
    ("11.0.0", 11), or None when there is none or it names no version.
    Asked once for each kicad-cli a run uses."""
    try:
        return _version_of(kicad_cli())
    except ForgeError:
        return None


def kicad_major() -> int | None:
    """The major version of the KiCad kforge runs, or None (kicad_version)."""
    found = kicad_version()
    return found[1] if found else None


def kicad_cli() -> str:
    exe = (
        env("KICAD_CLI")
        or shutil.which("kicad-cli")
        or (BUNDLED if os.path.exists(BUNDLED) else None)
    )
    if not exe:
        raise ForgeError("kicad-cli not found. Install KiCad or set KFORGE_KICAD_CLI.")
    return exe


def _run(args: list[str]) -> subprocess.CompletedProcess:
    r = subprocess.run(
        [kicad_cli(), *args], capture_output=True, text=True, check=False
    )
    if r.returncode != 0:
        raise ForgeError(
            f"kicad-cli {' '.join(args[:3])} failed "
            f"(exit {r.returncode}): {r.stderr.strip()[-400:]}"
        )
    return r


def refill_zones(pcb: Path) -> None:
    """Fill the board's pours afresh and save it, through kicad-cli.

    The step that does this is DRC with --refill-zones --save-board: KiCad's
    own filler, headless, in kicad-cli on KiCad 10 and 11 alike, where
    pcbnew's Python bindings are gone in 11. It leaves the .kicad_pro as it
    found it. On fourteen real boards (dyad.ink, MRBP, ICARUS) it saved the
    same bytes as pcbnew's ZONE_FILLER did. The DRC report is thrown away."""
    with tempfile.TemporaryDirectory() as td:
        _run(
            [
                "pcb",
                "drc",
                "--refill-zones",
                "--save-board",
                "-o",
                str(Path(td) / "drc.json"),
                "--format",
                "json",
                str(pcb),
            ]
        )


def export_netlist(sch: Path, out: Path) -> None:
    _run(
        ["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch)]
    )
    if not out.exists():
        raise ForgeError(f"kicad-cli reported success but {out} is missing")


# pcbnew's DRC engine (pcbnew/drc/drc_engine.cpp) silently stops counting a
# violation type once it hits a hardcoded per-type cap, before the JSON
# report is ever written - both the GUI and kicad-cli share the same engine.
# The report carries no signal that this happened: a count landing exactly
# on the cap is indistinguishable from a genuine one and must be treated as
# unverified, not trusted at face value.
#
# "clearance" was originally believed to share unconnected_items' 499 cap
# (source: pcbnew/drc/drc_engine.cpp's EXTENDED_ERROR_LIMIT list) - retracted
# 2026-08-16 after direct reproduction against a real board and real
# kicad-cli 10.0.3: raising the board's min_clearance rule from 0.1mm to
# 0.8mm and then to 3.0mm produced 505 and 502 reported clearance
# violations respectively - neither matches the 199 default, neither
# matches the 499 extended cap, and the near-identical counts across two
# very different thresholds show the true (much larger) count is still
# being truncated somewhere. Something is capping this type; it is not a
# constant this module can currently name. Treating it as 499-capped was
# actively worse than not checking at all - it would report "not
# truncated" on a report that demonstrably was. unconnected_items itself
# remains trusted at 499: it is architecturally a separate top-level JSON
# array (not a "violations" entry mixed in with several distinct internal
# DRC codes the way "clearance" evidently is), and was independently
# confirmed capping cleanly at exactly 499 on a different real board.
DRC_ERROR_LIMIT = 199
DRC_EXTENDED_ERROR_LIMIT = 499
DRC_EXTENDED_TYPES = frozenset({"unconnected_items"})
DRC_UNRELIABLE_CAP_TYPES = frozenset({"clearance"})


def drc_violation_cap(vtype: str) -> int | None:
    """The known truncation cap for this violation type, or None if a cap
    is known to exist but not at a value this module can currently name -
    callers must never exact-match a count against a guessed constant for
    such a type; treat any nonzero count for it as inherently unverifiable
    instead."""
    if vtype in DRC_UNRELIABLE_CAP_TYPES:
        return None
    return DRC_EXTENDED_ERROR_LIMIT if vtype in DRC_EXTENDED_TYPES else DRC_ERROR_LIMIT


# A fixed page frame (not board-fitted) so two revisions of different sizes
# still land on the same canvas - required for a pixel diff to mean anything.
# --exclude-drawing-sheet drops the title-block/rev-date text, which would
# otherwise show as "changed" on every diff regardless of whether the copper
# did. --black-and-white pins the output to black-on-white: without it
# kicad-cli uses whatever color theme the machine's PCB editor is set to, so a
# caller that detects ink by darkness gets a result that depends on the
# operator's GUI preferences - and a light theme (white silkscreen, say)
# renders as no ink at all, which reads as "nothing changed" on a layer that
# was redrawn from scratch.
_SVG_PLOT_FLAGS = ("--exclude-drawing-sheet", "--black-and-white")

# kicad-cli 10.0.3 prints one of these per plotted file, in the order the
# layers were requested.
_PLOTTED_RE = re.compile(r"Plotted to '([^']*)'")


def export_svg(pcb: Path, layer: str, out: Path, *, check_zones: bool = False) -> None:
    """One layer, one file. See _SVG_PLOT_FLAGS for the plot settings, and
    export_svgs for check_zones."""
    _run(
        [
            "pcb",
            "export",
            "svg",
            "--mode-single",
            *_SVG_PLOT_FLAGS,
            *(["--check-zones"] if check_zones else []),
            "--layers",
            layer,
            "-o",
            str(out),
            str(pcb),
        ]
    )
    if not out.exists():
        raise ForgeError(f"kicad-cli reported success but {out} is missing")


def export_svgs(
    pcb: Path, layers: Sequence[str], out_dir: Path, *, check_zones: bool = False
) -> list[Path]:
    """Every layer in one kicad-cli run, returned in the order requested.

    check_zones re-pours the board's zones before plotting (kicad-cli's
    --check-zones), which changes what lands in the SVG - off by default, so
    that a caller comparing two boards is comparing what each file actually
    stores. It does not write to the input file. See
    kforge.report.board_diff.diff_refill for what asking for both is good for.

    One run per layer means one process start and one board load per layer;
    --mode-multi plots the whole list in a single pass (measured on a real
    board: 0.29s for five layers against ~0.25s for one in single mode).

    The awkward part is pairing the files back to the layers. kicad-cli names
    mode-multi output after the *user-visible* layer name, not the
    file-format name it accepts as input - ask for F.SilkS and you get
    <board>-F_Silkscreen.svg - so the names can't be derived from the
    request. What can be relied on is the "Plotted to" line it prints per
    file, in request order. If those can't be read back (a localized
    kicad-cli translates the message), fall back to plotting one layer at a
    time into paths of our own choosing: slower, but pairing an image with
    the wrong layer would silently report a diff against the wrong layer,
    which is worse than slow. The fallback leaves the mode-multi attempt's
    files in out_dir.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    r = _run(
        [
            "pcb",
            "export",
            "svg",
            "--mode-multi",
            *_SVG_PLOT_FLAGS,
            *(["--check-zones"] if check_zones else []),
            "--layers",
            ",".join(layers),
            "-o",
            str(out_dir),
            str(pcb),
        ]
    )
    plotted = [Path(p) for p in _PLOTTED_RE.findall(r.stdout or "")]
    if len(plotted) == len(layers) and all(p.is_file() for p in plotted):
        return plotted

    out_paths = []
    for layer in layers:
        out = out_dir / f"{layer.replace('.', '_')}.svg"
        export_svg(pcb, layer, out, check_zones=check_zones)
        out_paths.append(out)
    return out_paths


# What kicad-cli prints, exiting 0, when --schematic-parity finds no
# schematic beside the board or an unannotated one. The report it then
# writes has an empty schematic_parity list, exactly as a clean comparison
# does, so this line is the only sign the comparison never happened. The
# text is KiCad's English; a translated kicad-cli would get past this.
PARITY_NOT_RUN = "Failed to fetch schematic netlist for parity tests"


def drc_json(pcb: Path, *, refill: bool = False) -> dict:
    """KiCad's DRC report for a board, every severity, as parsed JSON. When
    the schematic-parity test could not run, the report gains a
    "parity_not_run" entry holding the line kicad-cli printed.

    DRC reads the pour fills saved in the file. With refill, KiCad fills
    them afresh for this check, without saving: for a caller about to act
    on what is and is not connected."""
    with tempfile.TemporaryDirectory() as td:
        return _drc(pcb, Path(td) / "drc.json", refill=refill)


def _drc(pcb: Path, out: Path, *, refill: bool) -> dict:
    r = _run(
        [
            "pcb",
            "drc",
            *(["--refill-zones"] if refill else []),
            "--schematic-parity",
            "--severity-all",
            "--format",
            "json",
            "-o",
            str(out),
            str(pcb),
        ]
    )
    report = json.loads(out.read_text())
    said = (r.stdout or "") + (r.stderr or "")
    for line in said.splitlines():
        if PARITY_NOT_RUN in line:
            report["parity_not_run"] = line.strip()
            break
    return report


_SHEETFILE = re.compile(r'\(property\s+"Sheetfile"\s+"((?:[^"\\]|\\.)*)"')


def _stage_sheets(sheet: Path, root: Path, stage: Path, seen: set[Path]) -> None:
    """Copy the sheets `sheet` names, and theirs, to the same place under
    `stage` that they hold under `root`, the schematic's own folder."""
    for raw in _SHEETFILE.findall(sheet.read_text(encoding="utf-8")):
        name = raw.replace('\\"', '"').replace("\\\\", "\\")
        child = (sheet.parent / name).resolve()
        if not child.is_relative_to(root):
            # A schematic is a file someone else may have written. It names
            # what gets copied, so it gets nothing from outside its folder.
            raise ForgeError(
                f"{sheet.name} names a sheet outside the schematic's folder "
                f"({name}); the comparison is not staged across folders"
            )
        if child in seen:
            continue
        seen.add(child)
        if not child.is_file():
            raise ForgeError(f"{sheet.name} names a sheet that is not there: {name}")
        target = stage / child.relative_to(root)
        if target.exists():
            raise ForgeError(
                f"{name} would take the place of a file the comparison needs "
                f"({target.name}); rename the sheet"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(child, target)
        _stage_sheets(child, root, stage, seen)


def parity_json(pcb: Path, sch: Path) -> dict:
    """KiCad's schematic-parity result for a board against a schematic that
    does not sit beside it under its name, as {"schematic_parity": [...]},
    with "parity_not_run" when KiCad still could not compare.

    KiCad compares a board only with <board>.kicad_sch in the board's
    folder. One circuit built into several boards has no such file, so the
    comparison is made on copies in a temporary folder: the board, the
    named schematic under the board's name, the sheets it names, and the
    board's project (the schematic's when the board has none). Nothing is
    written beside the board.

    Only the parity result is returned. The copy has no rules file and no
    library tables, so the rest of that DRC report describes a board that
    does not exist; drc_json is the report for the board.
    """
    pcb, sch = Path(pcb), Path(sch)
    root = sch.resolve().parent
    with tempfile.TemporaryDirectory() as td:
        stage = Path(td) / "parity"
        stage.mkdir()
        staged = stage / pcb.name
        shutil.copyfile(pcb, staged)
        shutil.copyfile(sch, staged.with_suffix(".kicad_sch"))
        for owner in (pcb, sch):
            project = owner.with_suffix(".kicad_pro")
            if project.is_file():
                shutil.copyfile(project, staged.with_suffix(".kicad_pro"))
                break
        _stage_sheets(sch.resolve(), root, stage, {sch.resolve()})
        report = _drc(staged, Path(td) / "drc.json", refill=False)
    return {k: report[k] for k in ("schematic_parity", "parity_not_run") if k in report}


def erc_json(sch: Path) -> dict:
    """KiCad's ERC for a schematic, every severity, as parsed JSON."""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "erc.json"
        _run(
            [
                "sch",
                "erc",
                "--severity-all",
                "--format",
                "json",
                "-o",
                str(out),
                str(sch),
            ]
        )
        return json.loads(out.read_text())
