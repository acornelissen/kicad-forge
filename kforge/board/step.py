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

A model can also come out the right size at the wrong height: dyad.ink
main's mid-mount USB-C receptacle sat 0.7 mm deeper than its drawing. Where
a part has a body fact (kforge/facts/bodies), its body in the STEP is
measured from the face it is mounted on and must agree with the fact.

And a STEP has each receptacle, never the plug in it: a case can pass every
check against the parts and have no room for the plug. Each part with a plug
fact (kforge/facts/plugs) gets its mated plug added as a solid of its own.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.board.models import check_model_files, fitted_with_models
from kforge.board.step_bodies import Body, bodies
from kforge.board.step_plugs import add_plugs_to_file, plugs_for
from kforge.facts.bodies import BodyFact, load_bodies
from kforge.facts.identity import FactIndex, Identified
from kforge.facts.plugs import load_plugs
from kforge.kicad import _run
from kforge.model import Design
from kforge.model.from_pcb import load_pcb

# How far a body may sit from its fact: datasheet heights carry about
# +-0.1 mm, and the box can come out a little large around a curved body.
HEIGHT_TOLERANCE_MM = 0.15

_OCCURRENCE = re.compile(r"NEXT_ASSEMBLY_USAGE_OCCURRENCE\('[^']*','([^']*)'")


@dataclass
class StepReport:
    out: Path
    modelled: int
    bodies: int
    plugs: int = 0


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


def faces(design: Design, found: dict[str, Body]) -> dict[str, float]:
    """The z of the face KiCad mounted each side's parts on. A part placed
    by one model sits at the face plus that model's z offset (minus it on
    the back), so every such part says where its face is, and they must
    agree."""
    seen: dict[str, list[float]] = {"F": [], "B": []}
    for part in fitted_with_models(design):
        body = found.get(part.ref)
        if body is None or len(part.models) != 1 or len(body.placed_z) != 1:
            continue
        side = "B" if part.side == "B" else "F"
        dz = part.models[0].offset[2]
        seen[side].append(body.placed_z[0] + (dz if side == "B" else -dz))
    out = {}
    for side, zs in seen.items():
        if not zs:
            continue
        if max(zs) - min(zs) > 0.001:
            raise ForgeError(
                f"the STEP's {'back' if side == 'B' else 'front'} parts do not "
                "sit on one face, so their heights cannot be measured"
            )
        out[side] = sum(zs) / len(zs)
    return out


def facts_by_ref[F: Identified](parts, facts: FactIndex[F]) -> dict[str, F]:
    """Each part's fact, by reference, for the parts that have one. A part
    whose fields find two facts, or disagree with the one its LCSC number
    found, is refused: which body it has is not for the export to guess,
    and it has no finding to report the doubt in."""
    out: dict[str, F] = {}
    refused = []
    for part in sorted(parts, key=lambda p: p.ref):
        found = facts.find(part)
        if found.status == "conflict" or found.doubt:
            refused.append(f"  {part.ref}: {found.detail or found.doubt}")
        elif found.status == "ok" and found.fact is not None:
            out[part.ref] = found.fact
    if refused:
        raise ForgeError(
            f"{len(refused)} part(s) cannot be matched to their {facts.kind} "
            "fact:\n" + "\n".join(refused)
        )
    return out


def height_problems(
    design: Design, found: dict[str, Body], facts: dict[str, BodyFact]
) -> list[str]:
    """Each fitted part whose body in the STEP disagrees with its fact.
    `facts` is each part's body fact by reference (facts_by_ref)."""
    checked = [p for p in fitted_with_models(design) if p.ref in facts]
    if not checked:
        return []
    face = faces(design, found)
    problems = []
    for part in sorted(checked, key=lambda p: p.ref):
        fact = facts[part.ref]
        side = "B" if part.side == "B" else "F"
        if part.ref not in found or side not in face:
            raise ForgeError(f"{part.ref} has no body in the STEP to measure")
        box, z = found[part.ref].box, face[side]
        if side == "F":
            above, below = box.hi[2] - z, z - box.lo[2]
        else:
            above, below = z - box.lo[2], box.hi[2] - z
        below = max(below, 0.0)
        wrong = []
        if abs(above - fact.height_above_mm) > HEIGHT_TOLERANCE_MM:
            wrong.append(
                f"its top is {above:.2f} mm above the board, the fact says "
                f"{fact.height_above_mm:g}"
            )
        if abs(below - fact.height_below_mm) > HEIGHT_TOLERANCE_MM:
            wrong.append(
                f"it reaches {below:.2f} mm below the face, the fact says "
                f"{fact.height_below_mm:g}"
            )
        if wrong:
            problems.append(
                f"{part.ref} ({fact.ident.label}): {'; '.join(wrong)} ({fact.source})"
            )
    return problems


def board_step(pcb: Path, step: Path) -> str:
    """Export the board's fitted parts to `step` as kicad-cli does it for a
    fit check, and return the file's text."""
    _run(
        [
            "pcb", "export", "step", "--no-dnp", "--subst-models",
            "--force", "-o", str(step), str(pcb),
        ]
    )  # fmt: skip
    return Path(step).read_text(errors="replace")


def export_step(
    pcb: Path, out: Path, repo: Path | None = None, plugs: bool = True
) -> StepReport:
    """Write the board as STEP to `out`, fitted parts only, with each
    connector's mated plug unless `plugs` is False. Nothing is written to
    `out` unless every modelled part came out, and every part with a body
    fact sits where its fact says. `repo` is the board repo whose own facts
    count too."""
    pcb = Path(pcb).resolve()
    design = load_pcb(pcb)
    check_models(design)
    check_files(design, pcb.parent)
    with tempfile.TemporaryDirectory() as td:
        step = Path(td) / "board.step"
        text = board_step(pcb, step)
        missing = missing_bodies(design, text)
        if missing:
            raise ForgeError(
                f"no body in the STEP for {', '.join(missing)}: check each "
                "model path resolves to a .step or .wrl beside one"
            )
        fitted = [p for p in design.parts.values() if not p.dnp]
        facts = facts_by_ref(fitted, load_bodies(repo))
        plug_facts = facts_by_ref(fitted, load_plugs(repo)) if plugs else {}
        wanted = [p for p in fitted if p.ref in plug_facts]
        found = bodies(text) if wanted or facts else {}
        if any(p.ref in facts for p in fitted_with_models(design)):
            wrong = height_problems(design, found, facts)
            if wrong:
                raise ForgeError(
                    f"{len(wrong)} model(s) sit at the wrong height:\n"
                    + "\n".join(f"  {w}" for w in wrong)
                    + "\nfix the model's offset or rotation in its footprint, "
                    "or the fact if the datasheet says otherwise"
                )
        added = []
        if wanted:
            added = plugs_for(design, found, faces(design, found), plug_facts)
            add_plugs_to_file(step, added, text)
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(step, out)
    modelled = len(fitted_with_models(design))
    return StepReport(out=out, modelled=modelled, bodies=modelled, plugs=len(added))
