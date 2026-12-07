"""A STEP model of a board for a mechanical fit check.

Two ways kicad-cli's STEP export loses parts without failing the fit check
that reads it:

  * Most EasyEDA footprints name a .wrl model with a .step beside it. Without
    --subst-models, KiCad leaves those parts out (KiCad 10.0.3 exits 2 and
    prints "Cannot use VRML models", but still writes the file): on one board
    89 of 107 modelled parts came out.
  * KiCad applies a model's offset but not its scale, so a wrong-height
    model corrected by scaling it in the footprint is right in the 3D viewer
    and wrong in the STEP.

So the flags are spelled out here, a scaled model is refused before export,
and every fitted part with a model must come out as a body in the STEP,
which KiCad names by reference designator.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.board.models import check_model_files, fitted_with_models
from kforge.kicad import _run
from kforge.model import Design
from kforge.model.from_pcb import load_pcb

_OCCURRENCE = re.compile(r"NEXT_ASSEMBLY_USAGE_OCCURRENCE\('[^']*','([^']*)'")


@dataclass
class StepReport:
    out: Path
    modelled: int
    bodies: int


def check_models(design: Design) -> None:
    """Refuse a model scale other than 1 on any axis."""
    scaled = sorted(
        f"{p.ref} ({' x '.join(f'{v:g}' for v in m.scale)})"
        for p in fitted_with_models(design)
        for m in p.models
        if m.scale != (1.0, 1.0, 1.0)
    )
    if scaled:
        raise ForgeError(
            f"model scale is not 1 for {', '.join(scaled)}: KiCad's STEP export "
            "ignores it; fix the model or its height instead"
        )


def check_files(design: Design, project: Path) -> None:
    """Refuse before exporting when a fitted part's model is not on this
    machine, naming every one: the export used to run to the end first."""
    found = check_model_files(design, project)
    if found.no_library:
        raise ForgeError(
            "KiCad's 3D model library is not installed on this machine, and "
            "this board's parts name models from it: kforge doctor says where "
            "it is looked for"
        )
    if found.missing:
        lines = "\n".join(f"  {m.line()}: looked for {m.looked}" for m in found.missing)
        raise ForgeError(
            f"{len(found.missing)} 3D model(s) are not on this machine:\n{lines}\n"
            "install each model, or point its footprint at one that exists"
        )


def missing_bodies(design: Design, step_text: str) -> list[str]:
    """Fitted parts with a model that have no body in the STEP."""
    names = set(_OCCURRENCE.findall(step_text))
    return sorted(p.ref for p in fitted_with_models(design) if p.ref not in names)


def export_step(pcb: Path, out: Path) -> StepReport:
    """Write the board as STEP to `out`, fitted parts only. Nothing is
    written to `out` unless every modelled part came out."""
    pcb = Path(pcb).resolve()
    design = load_pcb(pcb)
    check_models(design)
    check_files(design, pcb.parent)
    with tempfile.TemporaryDirectory() as td:
        step = Path(td) / "board.step"
        _run(
            [
                "pcb", "export", "step", "--no-dnp", "--subst-models",
                "--force", "-o", str(step), str(pcb),
            ]
        )  # fmt: skip
        text = step.read_text(errors="replace")
        missing = missing_bodies(design, text)
        if missing:
            raise ForgeError(
                f"no body in the STEP for {', '.join(missing)}: check each "
                "model path resolves to a .step or .wrl beside one"
            )
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(step, out)
    modelled = len(fitted_with_models(design))
    return StepReport(out=out, modelled=modelled, bodies=modelled)
