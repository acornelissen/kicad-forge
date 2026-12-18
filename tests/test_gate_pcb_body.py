"""PCB-BODY: each part's body in the board's STEP against its courtyard."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from kforge.board.step_bodies import bodies
from kforge.gates.base import Context
from kforge.gates.pcb_body import STEP_KEY, PcbBody, body_findings
from kforge.model import Design, Model3d, Part
from tests.test_step_bodies import _step

MODEL = (Model3d(path="u1.step"),)


def _design(*parts):
    return Design(
        source=Path("x.kicad_pcb"), kind="pcb", parts={p.ref: p for p in parts}
    )


def _square(hx, hy):
    return (((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy), (-hx, -hy)),)


def _u1(**kw):
    """U1 where _step() places its body: 2 x 1 mm about (10, 20) in the
    STEP, which is (10, -20) on the board, whose y runs down where the
    STEP's runs up."""
    base = Part(
        ref="U1", lcsc="C1", x_mm=10.0, y_mm=-20.0, rotation_deg=0.0, side="F",
        models=MODEL, courtyard=_square(1.2, 0.7),
    )  # fmt: skip
    return replace(base, **kw)


def _findings(part, text=None):
    found = bodies(text or _step())
    return body_findings(_design(part), found)


def test_a_courtyard_round_its_body_passes():
    assert _findings(_u1()) == (1, [])


def test_a_courtyard_short_of_its_body_names_the_part_and_the_side():
    checked, (f,) = _findings(_u1(courtyard=_square(0.8, 0.7)))
    assert checked == 1 and f.key == "U1"
    assert "0.200 mm on the left" in f.detail and "0.200 mm on the right" in f.detail
    assert "top" not in f.detail


def test_the_body_is_compared_in_the_boards_frame_y_down():
    """A body above the part in the STEP (y up) is below it on the board.
    A courtyard drawn with model y as footprint y comes out mirrored: the
    mistake notes-parts.md records."""
    text = _step(place=(10.0, 19.4, 1.6))  # body 0.6 mm toward board +y
    tall = (((-1.2, -0.7), (1.2, -0.7), (1.2, 1.4), (-1.2, 1.4), (-1.2, -0.7)),)
    assert _findings(_u1(courtyard=tall), text) == (1, [])
    mirrored = tuple(tuple((x, -y) for x, y in line) for line in tall)
    _, (f,) = _findings(_u1(courtyard=mirrored), text)
    assert "on the bottom" in f.detail


def test_a_quarter_turn_turns_the_courtyard_with_the_part():
    """The courtyard is in the footprint's frame; turned 90 degrees, a wide
    one stands tall, and the 2 x 1 mm body no longer fits it."""
    _, (f,) = _findings(_u1(rotation_deg=90.0))
    assert "left" in f.detail and "right" in f.detail


def test_the_tolerance_is_float_noise_only():
    assert _findings(_u1(courtyard=_square(0.995, 0.5)))[1] == []
    assert _findings(_u1(courtyard=_square(0.985, 0.5)))[1] != []


@pytest.mark.parametrize(
    ("part", "key"),
    [
        (_u1(courtyard=()), "U1:no-courtyard"),
        (_u1(rotation_deg=30.0), "U1:angle"),
        (_u1(ref="U2"), "U2:no-body"),
    ],
)
def test_what_cannot_be_compared_is_a_finding_of_its_own(part, key):
    checked, (f,) = _findings(part)
    assert checked == 0 and f.key == key


def test_a_part_with_no_model_or_not_fitted_is_not_asked_for():
    assert _findings(_u1(models=())) == (0, [])
    assert _findings(_u1(dnp=True)) == (0, [])


def _ctx(tmp_path, design, text=None):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    ctx = Context(repo=tmp_path, pcb=pcb, extras={STEP_KEY: text} if text else {})
    ctx._pcb_design = design
    return ctx


def test_the_gate_fails_on_a_body_past_its_courtyard(tmp_path):
    design = _design(_u1(courtyard=_square(0.8, 0.7)))
    r = PcbBody().run(_ctx(tmp_path, design, _step()))
    assert r.status == "fail" and [f.key for f in r.findings] == ["U1"]


def test_the_gate_is_na_with_no_model_on_the_board(tmp_path):
    r = PcbBody().run(_ctx(tmp_path, _design(_u1(models=()))))
    assert r.status == "na"


def test_the_gate_refuses_when_a_model_is_not_on_this_machine(tmp_path):
    """Refuse, never pass: a body it could not measure is not one that fits."""
    design = _design(_u1(models=(Model3d(path="${KIPRJMOD}/gone.step"),)))
    r = PcbBody().run(_ctx(tmp_path, design))
    assert r.status == "fail"
    assert "could not be made" in r.findings[0].detail
    assert "gone.step" in r.findings[0].detail
