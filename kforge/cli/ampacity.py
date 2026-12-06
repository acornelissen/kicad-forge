"""kforge ampacity check: does a net's real copper survive the current it's
asked to carry. A standalone, opt-in command - not part of `kforge gate`'s
default run, deliberately: the full-precision sweep measure_j1_ampacity.py
pioneered took over two minutes on a real board, far too slow to run on
every gate invocation, and there's no generic way to know which net on a
given board is worth checking - that's a judgment call for whoever runs
this, made explicit on the command line rather than guessed at from a
config file. See kforge.model.zones for the copper-fill model and
kforge.model.ampacity for the measurement primitive underneath.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from kforge import ForgeError
from kforge.model import Design
from kforge.model.ampacity import min_ampacity
from kforge.model.vias import absolute_pad_center

_CLEARANCE_MM = 0.2


def source_cluster(design: Design, ref: str, net: str) -> tuple[float, float, float]:
    """The (centre_x, centre_y, r_min) of `ref`'s pads on `net`: the
    centroid of those pads, and the smallest sweep radius that clears
    every one of them. A circle that doesn't enclose the source isn't a
    cut - nothing crosses it, and the "bottleneck" would be stray copper
    between the pins rather than the path out."""
    part = design.parts.get(ref)
    if part is None:
        raise ForgeError(f"no part {ref!r} on this board")
    pads = [land for land in part.lands if land.net == net]
    if not pads:
        raise ForgeError(f"{ref} has no pads on net {net!r}")

    centres = [absolute_pad_center(part, land) for land in pads]
    cx = sum(c[0] for c in centres) / len(centres)
    cy = sum(c[1] for c in centres) / len(centres)

    r_min = 0.0
    for land, (px, py) in zip(pads, centres):
        half = max(land.size_x_mm, land.size_y_mm) / 2
        r_min = max(r_min, math.hypot(px - cx, py - cy) + half)
    return cx, cy, r_min + _CLEARANCE_MM


@dataclass(frozen=True)
class AmpacityResult:
    net: str
    source_ref: str
    cx_mm: float
    cy_mm: float
    r_min_mm: float
    r_at_mm: float
    amps: float
    steady_a: float
    fault_a: float
    steady_margin: float
    fault_margin: float

    @property
    def survives_fault(self) -> bool:
        return self.fault_margin >= 1.0


def run_ampacity_check(
    design: Design,
    layers: tuple[str, ...],
    net: str,
    source_ref: str,
    steady_a: float,
    fault_a: float,
    dt_c: float,
    r_max_mm: float,
    samples: int = 360,
    r_step_mm: float = 0.2,
) -> AmpacityResult:
    cx, cy, r_min = source_cluster(design, source_ref, net)
    amps, r_at = min_ampacity(
        design, layers, net, cx, cy, r_min, r_max_mm, dt_c, r_step_mm, samples
    )
    return AmpacityResult(
        net=net,
        source_ref=source_ref,
        cx_mm=cx,
        cy_mm=cy,
        r_min_mm=r_min,
        r_at_mm=r_at,
        amps=amps,
        steady_a=steady_a,
        fault_a=fault_a,
        steady_margin=amps / steady_a if steady_a else math.inf,
        fault_margin=amps / fault_a if fault_a else math.inf,
    )
