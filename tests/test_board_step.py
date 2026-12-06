"""kforge's STEP export: refuse what KiCad would get wrong, and prove every
modelled part came out with a body."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.model import Design, Model3d, Part

FIX = Path(__file__).parent / "fixtures"
STEP = Path("x.step")


def _design(*parts):
    return Design(
        source=Path("x.kicad_pcb"), kind="pcb", parts={p.ref: p for p in parts}
    )


def _modelled(ref, scale=(1.0, 1.0, 1.0), **kw):
    return Part(ref=ref, models=(Model3d(f"{ref}.step", scale),), **kw)


def _step(*refs):
    """The assembly lines KiCad writes: one occurrence per placed body,
    named by reference, among unnamed ones of its own."""
    lines = [
        f"#{i} = NEXT_ASSEMBLY_USAGE_OCCURRENCE('{i}','{ref}','',#1,#2,$);"
        for i, ref in enumerate((*refs, "=>[0:1:1:3]", "30"), start=10)
    ]
    return "\n".join(lines)


def test_a_scaled_model_is_refused():
    """KiCad's STEP export applies a model's offset but not its scale, so
    the STEP would hold the model at its unscaled size."""
    from kforge.board.step import check_models

    design = _design(_modelled("L1", (1.0, 1.0, 0.5)), _modelled("R1"))
    with pytest.raises(ForgeError, match=r"L1 \(1 x 1 x 0.5\)"):
        check_models(design)


def test_bodies_missing_from_the_step_are_named():
    from kforge.board.step import missing_bodies

    design = _design(_modelled("U1"), _modelled("R1"), _modelled("C1"))
    assert missing_bodies(design, _step("U1", "C1")) == ["R1"]


def test_parts_with_no_model_or_not_fitted_need_no_body():
    from kforge.board.step import missing_bodies

    design = _design(_modelled("U1"), Part(ref="TP1"), _modelled("R9", dnp=True))
    assert missing_bodies(design, _step("U1")) == []


_MODELS = Path(
    os.environ.get("KICAD10_3DMODEL_DIR")
    or "/Applications/KiCad/KiCad.app/Contents/SharedSupport/3dmodels"
)


@pytest.mark.kicad
@pytest.mark.skipif(
    not _MODELS.is_dir(), reason="KiCad's 3D model library not installed"
)
def test_export_step_writes_every_modelled_part(tmp_path):
    from kforge.board import sync
    from kforge.board.step import export_step

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (15.0, 25.0, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         placements=placements, copper_layers=2)  # fmt: skip
    out = tmp_path / "out" / "small.step"

    report = export_step(pcb, out)

    assert out.is_file() and report.bodies == report.modelled > 0
