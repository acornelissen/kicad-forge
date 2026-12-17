"""FP-KLC: project-local footprint libraries against a first slice of
KiCad Library Convention rules.

Origin: 2026-08-16 community research pass. Checked
against a real project's .pretty libraries: some footprints ship with no
3D model at all (KLC F9.3); others - easyeda2kicad-imported, legacy
(module ...) format - carry an absolute local filesystem path in their
3D model reference (.../Users/<name>/.../icarus.3dshapes/...): portable
for nobody but the machine that generated it, the exact hazard this
project's own CLAUDE.md warns against for kforge/ itself.
"""

from __future__ import annotations

import re

from kforge.gates.base import Context, Finding, finish, na
from kforge.model.footprint_lib import (
    find_footprint_libraries,
    load_footprint,
    pad_covered,
)

_ABS_PATH = re.compile(r"^(/|[A-Za-z]:[\\/])")


# A pad flush with its courtyard is fine; this absorbs float noise only.
_TOLERANCE_MM = 0.005


def _pads_outside(fp) -> list[tuple[str, float]]:
    """(pad, mm past the courtyard's bounding box) for every pad the
    courtyard does not wholly cover. Each pad is tested against the outline
    itself (footprint_lib.pad_covered), as kforge lib courtyard tests it: a
    notch whose edge runs through a pad leaves the pad inside the box, and
    that pad's figure is 0."""
    if fp.courtyard_box is None:
        return []
    cx0, cy0, cx1, cy1 = fp.courtyard_box
    out = []
    for name, box in fp.pad_boxes:
        if pad_covered(box, fp.courtyard_box, fp.courtyard_outlines, _TOLERANCE_MM):
            continue
        x0, y0, x1, y1 = box
        by = max(cx0 - x0, cy0 - y0, x1 - cx1, y1 - cy1, 0.0)
        out.append((name, round(by, 3)))
    return out


class FpKlc:
    id = "FP-KLC"
    what = "the repo's own footprint libraries follow KiCad's library conventions"
    stages = frozenset({"layout", "fab"})
    origin = "KLC F9.3: real footprints shipped with no 3D model, or an absolute local filesystem model path"

    def run(self, ctx: Context):
        libs = find_footprint_libraries(ctx.repo)
        if not libs:
            return na(self, "no project-local footprint libraries")

        findings = []
        for path in libs:
            fp = load_footprint(path)
            if fp.legacy_format:
                findings.append(
                    Finding(
                        key=f"{path.name}:legacy",
                        detail=(
                            "legacy (module ...) format (pre-KiCad-6) - "
                            "re-save in a modern KiCad to get a full check"
                        ),
                    )
                )
            if not fp.model_paths:
                findings.append(
                    Finding(
                        key=f"{path.name}:model",
                        detail="no 3D model attached - KLC F9.3",
                    )
                )
            for m in fp.model_paths:
                if _ABS_PATH.match(m):
                    findings.append(
                        Finding(
                            key=f"{path.name}:model-path",
                            detail=(
                                "3D model path is an absolute local filesystem "
                                f"path, not portable to another machine: {m}"
                            ),
                        )
                    )
            outside = _pads_outside(fp)
            if outside:
                worst = max(by for _, by in outside)
                names = ", ".join(n or "(unnumbered)" for n, _ in outside)
                findings.append(
                    Finding(
                        key=f"{path.name}:pads-outside-courtyard",
                        detail=(
                            f"pad(s) {names} are not wholly inside the courtyard"
                            + (
                                f", reaching up to {worst:.2f}mm past it"
                                if worst > 0
                                else ": its outline runs through them"
                            )
                            + " - KLC F5.3. Neither KiCad's courtyard DRC "
                            "nor kforge board place sees a pad its own courtyard "
                            "misses"
                        ),
                    )
                )
            if not fp.has_courtyard:
                findings.append(
                    Finding(
                        key=f"{path.name}:courtyard",
                        detail="no courtyard (F.CrtYd/B.CrtYd) graphics - KLC F5.3",
                    )
                )

        return finish(self, ctx, findings, f"{len(libs)} footprint(s) checked")
