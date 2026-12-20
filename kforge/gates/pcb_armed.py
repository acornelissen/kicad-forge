"""PCB-ARMED: a board's design-rule constraints must actually bite.

Origin: T45 passed DRC with min_connection = 0.0 - a rule so loose it
caught nothing - and shipped with no vias on its 3.3V rail. DRC was
technically clean because the check was disarmed, not because the board
was correct. This gate verifies the rules that gate a DRC run are non-zero
(and non-ignored) before any DRC result from that board can be trusted.
"""

from __future__ import annotations

from kforge.board.clearance import Rules
from kforge.gates.base import Context, Finding, finish, na
from kforge.gates.drc_types import KICAD_IGNORES_BY_DEFAULT, OWNED

# What sets the rules a finding names, said once under the findings.
RULES_FIX = (
    "kforge board rules --pcb <board> raises every design rule under the fab "
    "house's floor up to it, and never loosens one"
)

_REQUIRED_RULES = (
    "min_connection",
    "min_track_width",
    "min_hole_to_hole",
    "min_clearance",
)
# IDEN45: min_resolved_spokes=1 sat non-zero - passed the "not falsy" check
# every other rule here gets - but still let a thermal relief resolve on a
# single spoke. Below 2, DRC can't distinguish a starved relief from a good
# one.
_MIN_RESOLVED_SPOKES = 2


class PcbArmed:
    id = "PCB-ARMED"
    what = (
        "the board's design rules are set and on, and no net class has a 0 mm "
        "track width"
    )
    stages = frozenset({"layout", "fab"})
    origin = "T45 passed DRC with min_connection = 0.0 and no vias on 3V3"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()

        if not design.rules:
            return finish(
                self,
                ctx,
                [
                    Finding(
                        key="rules",
                        detail="no design rules found; DRC results cannot be believed",
                    )
                ],
                "no .kicad_pro found; design rules unreadable",
            )

        findings = []
        for key in _REQUIRED_RULES:
            if not design.rules.get(key):
                findings.append(
                    Finding(
                        key=key, detail=f"{key} is missing or zero; DRC is disarmed"
                    )
                )
        # An ignored category reports nothing, so its gate passes whatever
        # the board holds. This used to look at three categories; a project
        # with clearance and shorting_items ignored passed.
        ignored = sorted(k for k, v in design.severities.items() if v == "ignore")
        for key in ignored:
            if key in OWNED and key not in KICAD_IGNORES_BY_DEFAULT:
                findings.append(
                    Finding(
                        key=key,
                        detail=(
                            f"severity 'ignore' disarms the check: {OWNED[key]} "
                            f"never sees a {key} violation. Set it to warning "
                            "or error in Board Setup"
                        ),
                    )
                )
        by_default = [k for k in ignored if k in KICAD_IGNORES_BY_DEFAULT]

        spokes = design.rules.get("min_resolved_spokes")
        if spokes is None:
            findings.append(
                Finding(
                    key="min_resolved_spokes",
                    detail="min_resolved_spokes is missing; DRC is disarmed",
                )
            )
        elif spokes < _MIN_RESOLVED_SPOKES:
            findings.append(
                Finding(
                    key="min_resolved_spokes",
                    detail=(
                        f"min_resolved_spokes={spokes:g} is below "
                        f"{_MIN_RESOLVED_SPOKES}; a thermal relief can resolve "
                        "on a single starved spoke"
                    ),
                )
            )

        # A class with a 0 mm track width routes zero-width copper. A class
        # that sets none inherits Default's (net_settings.cpp), so only a
        # width written as 0 is a finding, and Default's is named once.
        for name, width in sorted(Rules(ctx.pcb).class_tracks.items()):
            if width == 0:
                findings.append(
                    Finding(
                        key=f"netclass:{name}",
                        detail=(
                            f"net class {name} has a track width of 0 mm; its "
                            "tracks would have no copper. Set the class's "
                            "track width in Board Setup > Net Classes"
                        ),
                    )
                )

        unset = any(f.key in _REQUIRED_RULES for f in findings)
        return finish(
            self,
            ctx,
            findings,
            f"{len(design.rules)} rules and {len(design.severities)} severities checked"
            + (
                f"; {len(by_default)} left off by KiCad's own default "
                f"({', '.join(by_default)})"
                if by_default
                else ""
            ),
            notes=[RULES_FIX] if unset else [],
        )
