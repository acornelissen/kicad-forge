"""FAB-IMPEDANCE: a controlled-impedance track is as wide as the fab's own
calculator makes it on the build the board is ordered as.

KiCad 10 sizes such a track from a tuning profile: a net class names the
profile, and the profile gives, for each signal layer, the target
impedance, the reference layers, and the width (and a pair's gap) to route
at. KiCad's calculator works that width out with a closed-form microstrip
or stripline from one dielectric thickness, while the fab sizes it with a
field solver over its real plies, solder mask and copper, and the two
disagree. The board is made to the fab's numbers, so the profile must be.

The fab's numbers are facts: each [[layup.trace]] in the house's profile is
one row of its calculator on one of its layups (FAB-STACKUP holds the board
to the layup itself). kforge has no impedance formula of its own and never
estimates between rows: a profile with no matching row makes the gate
refuse, and the refusal says which row to read off the calculator.

Only the profile is checked here. KiCad's DRC already reports each track
that is not at its profile's width, as track_width (PCB-DRC).

Out of scope: coplanar tracks and tracks without solder mask, which a
tuning profile cannot describe; the facts are the calculator's
non-coplanar rows under mask.
"""

from __future__ import annotations

import json
import re

from kforge import ForgeError
from kforge.facts import LayupTrace, load_fab_profile
from kforge.gates.base import Context, Finding, finish, na, unchecked

# How far a profile's width may be from the calculator's. The calculator
# answers to 0.0001 mm; a width typed into Board Setup is rounded to what
# a person types, and 0.01 mm on a 0.36 mm track moves 50 ohm by about 1%,
# a tenth of the house's +/-10%.
WIDTH_TOLERANCE_MM = 0.01
# A pair's gap is the calculator's input, so it must be the same number.
_GAP_TOLERANCE_MM = 0.0005

_INNER = re.compile(r"In(\d+)\.Cu")


def _copper_index(layer: str, copper_count: int) -> int | None:
    """L1 for F.Cu, L(n+1) for In<n>.Cu, the last for B.Cu; None for a
    name that is not copper (an empty reference)."""
    if layer == "F.Cu":
        return 1
    if layer == "B.Cu":
        return copper_count
    m = _INNER.fullmatch(layer)
    return int(m[1]) + 1 if m else None


def _profiles_in_use(pro: dict) -> dict[str, list[str]]:
    """Each tuning profile a net class names, with those classes."""
    used: dict[str, list[str]] = {}
    for c in pro.get("net_settings", {}).get("classes", []):
        name = c.get("tuning_profile") or ""
        if name:
            used.setdefault(name, []).append(c.get("name", ""))
    return used


def _row(
    traces: tuple[LayupTrace, ...],
    ohms: float,
    layer: int,
    refs: tuple[int, ...],
    gap_mm: float | None,
) -> LayupTrace | None:
    for t in traces:
        if t.ohms != ohms or t.layer != layer or t.refs != refs:
            continue
        if t.gap_mm is None or gap_mm is None:
            if t.gap_mm is None and gap_mm is None:
                return t
            continue
        if abs(t.gap_mm - gap_mm) <= _GAP_TOLERANCE_MM:
            return t
    return None


def _wanted(
    ohms: float, layer: int, refs: tuple[int, ...], gap_mm: float | None
) -> str:
    kind = (
        "Single Ended (Non coplanar)"
        if gap_mm is None
        else f"Differential Pair (Non coplanar), trace spacing {gap_mm:g} mm"
    )
    over = " and ".join(f"L{r}" for r in refs) or "no reference"
    return f"{ohms:g} ohm {kind} on L{layer} over {over}"


class FabImpedance:
    id = "FAB-IMPEDANCE"
    what = "each tuning profile's track widths are the fab calculator's for the board's layup"
    stages = frozenset({"layout", "fab"})
    origin = (
        "KiCad's impedance calculator and JLCPCB's give different widths "
        "for the same build; the board is made to JLCPCB's"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        pro_path = ctx.pcb.with_suffix(".kicad_pro")
        if not pro_path.is_file():
            return na(self, f"no {pro_path.name}, so no tuning profiles")
        try:
            pro = json.loads(pro_path.read_text())
        except (OSError, ValueError) as e:
            return unchecked(self, f"{pro_path.name} could not be read: {e}")
        used = _profiles_in_use(pro)
        if not used:
            return na(self, "no net class names a tuning profile")
        profiles = {
            p.get("profile_name"): p
            for p in pro.get("tuning_profiles", {}).get(
                "tuning_profiles_impedance_geometric", []
            )
        }

        config = ctx.board_config()
        layup_name = config.get("stackup", {}).get("layup")
        house = config.get("fab")
        if not layup_name or not house:
            return finish(
                self,
                ctx,
                [
                    Finding(
                        key="layup",
                        detail=(
                            "net classes name tuning profiles, but kforge.toml "
                            "names no fab house and [board.stackup] layup, so "
                            "there is no calculator to hold their widths to"
                        ),
                    )
                ],
                f"{len(used)} tuning profile(s) in use, no layup named",
            )
        try:
            layup = load_fab_profile(house).layup(layup_name)
        except ForgeError as e:
            return unchecked(self, str(e))
        if layup is None:
            # FAB-STACKUP names the missing layup fact.
            return unchecked(self, f"{house} has no layup fact named {layup_name}")

        copper_count = len(ctx.load_pcb().stackup.copper_layers) or 2
        findings: list[Finding] = []
        missing: list[str] = []
        checked = 0
        for name, classes in sorted(used.items()):
            profile = profiles.get(name)
            on = f"tuning profile {name} (net class {', '.join(classes)})"
            if profile is None:
                findings.append(
                    Finding(
                        key=f"profile:{name}",
                        detail=f"{on} is named but not defined in Board Setup",
                    )
                )
                continue
            ohms = float(profile.get("target_impedance") or 0)
            if ohms <= 0:
                findings.append(
                    Finding(
                        key=f"profile:{name}",
                        detail=f"{on} has no target impedance",
                    )
                )
                continue
            pair = int(profile.get("type", 0)) == 1
            for entry in profile.get("layer_entries", []):
                signal = entry.get("signal_layer", "")
                layer = _copper_index(signal, copper_count)
                if layer is None:
                    continue
                refs = tuple(
                    sorted(
                        r
                        for r in (
                            _copper_index(entry.get(k, ""), copper_count)
                            for k in ("top_reference_layer", "bottom_reference_layer")
                        )
                        if r is not None
                    )
                )
                width_mm = int(entry.get("width", 0)) / 1e6
                gap_mm = int(entry.get("diff_pair_gap", 0)) / 1e6 if pair else None
                row = _row(layup.traces, ohms, layer, refs, gap_mm)
                if row is None:
                    missing.append(_wanted(ohms, layer, refs, gap_mm))
                    continue
                checked += 1
                if abs(width_mm - row.width_mm) > WIDTH_TOLERANCE_MM:
                    findings.append(
                        Finding(
                            key=f"profile:{name}:{signal}",
                            detail=(
                                f"{on} routes {signal} at {width_mm:g} mm; "
                                f"{layup.name} needs {row.width_mm:g} mm for "
                                f"{_wanted(ohms, layer, refs, gap_mm)} "
                                f"({row.source}, {row.verified_on}). Set the "
                                "width in Board Setup > Tuning Profiles"
                            ),
                        )
                    )
        if missing:
            return unchecked(
                self,
                f"kforge holds no {layup.name} calculator row for: "
                + "; ".join(sorted(set(missing)))
                + f". Read each off https://jlcpcb.com/pcb-impedance-calculator "
                f"and add it as a [[layup.trace]] under {layup.name} in "
                f"kforge/facts/fab/{house}.toml",
            )
        return finish(
            self,
            ctx,
            findings,
            f"{checked} profile layer(s) in {len(used)} tuning profile(s) "
            f"against {layup.name}",
        )
