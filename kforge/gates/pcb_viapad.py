"""PCB-VIAPAD: via-in-pad must declare plugging and capping.

Origin: vias sat inside SMD pads on the L45, TENTED, which
sounds like protection and is the wrong kind. Tenting covers a via with
solder mask, but a via inside an SMD pad's mask aperture has no mask
over it at all - a blind hole under the paste print, sealed on the far
side, open on the near one. Paste wicks into the barrel, taking flux
volatiles with it; measured against a 100um stencil print, some via
barrels swallowed over 100% of the paste volume the pad was meant to
print.

KiCad's own file format already has a place to declare the fix:
(setup (plugging ...) (capping ...)), the same setup block copper_finish
sits beside. This checks that a board with vias in SMD pads has declared
it - not that the fab order actually selected it, which is a separate,
manual step (declare_l45_via_protection.py's own reminder: declaring it
does not order it).

A via beside a pad can do the same. dyad.ink main (2026-10-04) kept each
hole 0.05 mm clear of its pad, so the 0.4 mm rings lapped onto C8 and
C26: the pad's aperture opened onto the ring and left the hole under a
sliver of mask narrower than the fab's registration. A ring that reaches
an SMD pad needs the same declaration as a via inside one.

A via clear of every pad can still keep too little mask: a board with
a clean DRC and no via in or touching a pad had 0.055 mm of mask between
a drill rim and a nearby solder mask opening. So on each face a
via is tented on, the gate measures from the drill rim to the nearest
mask opening there: any pad's aperture (its copper grown by the pad's,
footprint's or board's solder mask margin), a shape drawn or a zone
filled on F.Mask or B.Mask, and an untented via. The pads the via sits
in or reaches are left to the checks above. A face the via is not
tented on is not judged: it is an opening itself.

How thin a web a fab can hold is the fab's to say, so no number is
built in. [board] via_mask_margin_mm in kforge.toml sets the project's;
below it is a finding, mask_web:<x>,<y>:<F|B> on the via's centre. The
evidence names the thinnest web on each face, set or not. Without the
setting the webs are reported and never judged, and a board with no via
in or near a pad stays na: nothing was held to anything. A board whose
setup declares its vias plugged and capped has no open hole for a thin
web to expose, so its webs are reported and not judged either.
"""

from __future__ import annotations

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na
from kforge.model.vias import (
    FACES,
    MaskWeb,
    mask_webs,
    vias_in_pads,
    vias_touching_pads,
)

MARGIN_KEY = "via_mask_margin_mm"


class PcbViapad:
    id = "PCB-VIAPAD"
    what = (
        "a via inside a pad has its plugging and capping declared, and a "
        "tented via keeps the project's mask web"
    )
    stages = frozenset({"layout", "fab"})
    origin = "L45: vias sat inside SMD pads, tented (wrong kind of protection)"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        margin = _margin(ctx.board_config().get(MARGIN_KEY))
        webs = mask_webs(design)
        plugged = design.via_protection_declared
        said = _webs_said(webs, margin, plugged)
        hits = vias_in_pads(design)
        rings = vias_touching_pads(design)
        judged = margin is not None and not plugged and bool(webs)
        if not hits and not rings and not judged:
            return na(self, "no via sits inside or reaches an SMD pad; " + said)

        findings = _web_findings(webs, margin) if judged and margin else []
        if not design.via_protection_declared:
            # One finding for each pad, so accepting a via in one pad does
            # not accept the next via dropped into another.
            for ref, num in hits:
                findings.append(
                    Finding(
                        key=f"protection:{ref}:{num}",
                        detail=(
                            f"a via sits inside {ref} pad {num}, but "
                            "(setup (plugging ...) (capping ...)) is not "
                            "declared - tenting alone leaves the pad-side "
                            "mask aperture open"
                        ),
                    )
                )
            for ref, num in rings:
                findings.append(
                    Finding(
                        key=f"ring:{ref}:{num}",
                        detail=(
                            f"a via's ring reaches {ref} pad {num} on a tented "
                            "build - the pad's mask aperture opens onto the "
                            "ring; move the via until its ring clears the pad "
                            "(kforge board fixvias)"
                        ),
                    )
                )

        return finish(
            self,
            ctx,
            findings,
            f"{len(hits)} via(s) inside an SMD pad, {len(rings)} ring(s) "
            f"reaching one; {said}",
        )


def _margin(value: object) -> float | None:
    """kforge.toml's via_mask_margin_mm, or None when it is not set."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ForgeError(
            f"kforge.toml's {MARGIN_KEY} is {value!r}; it is a distance in mm, "
            "above zero"
        )
    return float(value)


def _web_said(face: str, webs: list[MaskWeb]) -> str:
    measured = [w for w in webs if w.face == face and w.margin_mm is not None]
    if not any(w.face == face for w in webs):
        return f"{face}: no tented via"
    if not measured:
        return f"{face}: no mask opening"
    w = min(measured, key=lambda w: w.margin_mm or 0.0)
    return (
        f"{face} {w.margin_mm:.3f} mm at ({w.via.x_mm:g}, {w.via.y_mm:g}) "
        f"to {_opening(w)}"
    )


def _webs_said(webs: list[MaskWeb], margin: float | None, plugged: bool) -> str:
    """The evidence's word on mask webs: the thinnest on each face, and the
    project's margin, or why they are not judged."""
    faces = ", ".join(_web_said(face, webs) for face in FACES)
    if plugged:
        return (
            f"thinnest mask web from a tented via's drill rim: {faces} (not "
            "judged: vias are declared plugged and capped)"
        )
    if margin is None:
        return (
            f"thinnest mask web from a tented via's drill rim: {faces} (not "
            f"judged: set [board] {MARGIN_KEY} in kforge.toml)"
        )
    return (
        f"thinnest mask web from a tented via's drill rim: {faces} "
        f"(margin {margin:g} mm)"
    )


def _opening(web: MaskWeb) -> str:
    if web.opening.startswith("mask ") and web.at is not None:
        return f"{web.opening} at {web.at[0]:.3f},{web.at[1]:.3f}"
    return web.opening


def _key_mm(value: float) -> str:
    # + 0.0 turns a -0.0 into 0.0, so a via at the origin has one key.
    return f"{round(value, 2) + 0.0:.2f}"


def _web_findings(webs: list[MaskWeb], margin: float) -> list[Finding]:
    """One finding for each via face whose web is under the margin, keyed
    on the via's centre and the face: two vias at one place, to 0.01 mm,
    are one finding, the thinner web."""
    worst: dict[str, MaskWeb] = {}
    for w in webs:
        if w.margin_mm is None or w.margin_mm >= margin:
            continue
        key = f"mask_web:{_key_mm(w.via.x_mm)},{_key_mm(w.via.y_mm)}:{w.face}"
        held = worst.get(key)
        if held is None or (held.margin_mm or 0.0) > w.margin_mm:
            worst[key] = w
    return [
        Finding(
            key=key,
            detail=(
                f"the via at ({w.via.x_mm:g}, {w.via.y_mm:g}), drill "
                f"{w.via.drill_mm:g} mm, is tented on {w.face} with "
                f"{w.margin_mm:.3f} mm of mask from its drill rim to "
                f"{_opening(w)}, under the project's {MARGIN_KEY} of "
                f"{margin:g} mm - move the via or the opening, or confirm "
                "the web with the fab"
            ),
            at=((w.via.x_mm, w.via.y_mm),),
        )
        for key, w in sorted(worst.items())
    ]
