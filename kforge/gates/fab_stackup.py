"""FAB-STACKUP: a board must declare a real copper finish, and if the repo
declares an expected layer count or thickness, the real board must match.

Origin: IDEN45's declare_l45_stackup.py - no (stackup ...) block meant the
gerber job file said "Finish None," and a fab reading that picks for you.
Same shape as FAB-LAYERS: an unstated default silently becomes the shipped
artifact.

Layer-count/thickness checking is opt-in (kforge.toml's [board.stackup]):
there's no way to infer what a board SHOULD be from the board itself, same
open question the ampacity gate hit - a board that never declares an
expectation gets no finding either way, not a guess.

[board.stackup] layup names the house's build the board is ordered as
(JLCPCB's JLC04161H-7628). Its fab profile holds that build as a fact, and
each gap between two copper layers must then be what the house makes:
core or prepreg, the same total thickness, and the same Er, weighted by
thickness where a gap is several plies. The impedance the board was
designed for depends on all three; KiCad's default 4.5 for every
dielectric is none of JLCPCB's.
"""

from __future__ import annotations

import math

from kforge import ForgeError
from kforge.facts import load_fab_profile
from kforge.gates.base import Context, Finding, finish, na

_THICKNESS_TOLERANCE_MM = 0.05
# A gap's thickness: the house lists plies to 0.1 um, and KiCad keeps what
# was typed. Er: the house gives two places.
_GAP_TOLERANCE_MM = 0.01
_ER_TOLERANCE = 0.05


def _er(plies) -> float | None:
    """The gap's Er, weighted by each ply's thickness; None if a ply has
    none."""
    total = sum(p[0] for p in plies)
    if total <= 0 or any(p[1] is None for p in plies):
        return None
    return sum(t * er for t, er in plies) / total


def _layup_findings(stackup, layup_name: str, house: str | None) -> list[Finding]:
    if not house:
        return [
            Finding(
                key="layup",
                detail=(
                    f"kforge.toml names layup {layup_name} but no fab house, so "
                    "there is no layup fact to hold the board to"
                ),
            )
        ]
    try:
        profile = load_fab_profile(house)
    except ForgeError as e:
        return [Finding(key="layup", detail=str(e))]
    layup = profile.layup(layup_name)
    if layup is None:
        known = ", ".join(lay.name for lay in profile.layups) or "none"
        return [
            Finding(
                key="layup",
                detail=(
                    f"{profile.name} has no layup fact named {layup_name} (kforge "
                    f"holds: {known}). Add it to kforge/facts/fab/{house}.toml "
                    "from the house's stackup page"
                ),
            )
        ]
    if len(stackup.gaps) != len(layup.gaps):
        return [
            Finding(
                key="layup",
                detail=(
                    f"{layup.name} has {len(layup.gaps)} dielectric gap(s) between "
                    f"copper; the board's stackup has {len(stackup.gaps)}"
                ),
            )
        ]
    findings = []
    for n, (mine, theirs) in enumerate(zip(stackup.gaps, layup.gaps, strict=True), 1):
        wrong = []
        kinds = sorted({p.kind for p in mine})
        want_kinds = sorted({p.kind for p in theirs})
        if kinds != want_kinds:
            wrong.append(
                f"it is {'+'.join(kinds) or 'empty'}, {layup.name} has {'+'.join(want_kinds)}"
            )
        mm = sum(p.thickness_mm for p in mine)
        want_mm = sum(p.mm for p in theirs)
        if abs(mm - want_mm) > _GAP_TOLERANCE_MM:
            wrong.append(f"it is {mm:.4f} mm thick, {layup.name} has {want_mm:.4f}")
        er = _er([(p.thickness_mm, p.epsilon_r) for p in mine])
        want_er = _er([(p.mm, p.er) for p in theirs])
        if want_er is None:
            pass  # the layup states no Er to compare with
        elif er is None:
            wrong.append(f"it gives no Er, {layup.name} has {want_er:.2f}")
        elif abs(er - want_er) > _ER_TOLERANCE:
            wrong.append(f"its Er is {er:.2f}, {layup.name} has {want_er:.2f}")
        if wrong:
            plies = " + ".join(f"{p.style} {p.mm:g} mm" for p in theirs)
            findings.append(
                Finding(
                    key=f"layup:gap{n}",
                    detail=(
                        f"dielectric gap {n} from the top: {'; '.join(wrong)} "
                        f"({plies}; {layup.source}). Set it with kforge board "
                        "stackup --dielectric, --epsilon-r and --type"
                    ),
                )
            )
    return findings


class FabStackup:
    id = "FAB-STACKUP"
    what = "the board declares its copper finish, and has the layers and thickness the repo says"
    stages = frozenset({"fab"})
    origin = "IDEN45: no stackup block meant the job file said 'Finish None'"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        stackup = design.stackup
        expected = ctx.board_config().get("stackup", {})

        findings = []
        if not stackup.copper_finish or stackup.copper_finish.strip() == "None":
            findings.append(
                Finding(
                    key="copper_finish",
                    detail=(
                        "no declared copper finish; kicad-cli's job file "
                        "will read 'Finish None' and a fab reading that "
                        "picks for you"
                    ),
                )
            )

        exp_layers = expected.get("layers")
        real_layers = len(stackup.copper_layers)
        if exp_layers is not None and real_layers != exp_layers:
            findings.append(
                Finding(
                    key="layers",
                    detail=(
                        f"kforge.toml declares {exp_layers} copper layer(s), "
                        f"board has {real_layers}"
                    ),
                )
            )

        exp_thickness = expected.get("thickness_mm")
        real_thickness = stackup.board_thickness_mm
        if exp_thickness is not None and (
            real_thickness is None
            or not math.isclose(
                real_thickness, exp_thickness, abs_tol=_THICKNESS_TOLERANCE_MM
            )
        ):
            findings.append(
                Finding(
                    key="thickness",
                    detail=(
                        f"kforge.toml declares {exp_thickness}mm board "
                        f"thickness, board reports {real_thickness!r}mm"
                    ),
                )
            )

        layup = expected.get("layup")
        if layup:
            findings += _layup_findings(stackup, layup, ctx.board_config().get("fab"))

        return finish(
            self,
            ctx,
            findings,
            (f"layup {layup} checked gap by gap, " if layup else "")
            + f"copper finish: {stackup.copper_finish!r}, "
            f"{real_layers} layer(s), {stackup.board_thickness_mm!r}mm thick",
        )
