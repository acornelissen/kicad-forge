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

from kforge.model import Design
from kforge.model.ampacity import far_end, min_ampacity, source_cluster


@dataclass(frozen=True)
class AmpacityResult:
    net: str
    source_ref: str
    cx_mm: float
    cy_mm: float
    r_min_mm: float
    r_max_mm: float  # as swept: no farther than the net's farthest pad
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
    r_step_mm: float = 0.2,
) -> AmpacityResult:
    cx, cy, r_min = source_cluster(design, source_ref, net)
    # Past the net's farthest pad a circle crosses nothing of it, and the
    # sweep reported a 0.00 A bottleneck there.
    far = far_end(design, net, source_ref, cx, cy)
    if far is not None:
        r_max_mm = max(r_min, min(r_max_mm, far))
    amps, r_at = min_ampacity(
        design, layers, net, cx, cy, r_min, r_max_mm, dt_c, r_step_mm
    )
    return AmpacityResult(
        net=net,
        source_ref=source_ref,
        cx_mm=cx,
        cy_mm=cy,
        r_min_mm=r_min,
        r_max_mm=r_max_mm,
        r_at_mm=r_at,
        amps=amps,
        steady_a=steady_a,
        fault_a=fault_a,
        steady_margin=amps / steady_a if steady_a else math.inf,
        fault_margin=amps / fault_a if fault_a else math.inf,
    )
