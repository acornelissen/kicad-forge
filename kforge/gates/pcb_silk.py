"""PCB-SILK: silk-over-copper and silk-overlap defects, at full severity.

Origin: "the 199" - a board shipped with 199 silk-over-copper violations
while an error-severity-only DRC reported "0 violations", because silk
defects are WARNING severity by default and a naive severity filter never
saw them. This gate runs DRC at full severity (kforge.kicad.drc_json
already passes --severity-all) and specifically checks silk/copper-edge
violation types, with one legitimate exemption ported verbatim from
IDEN45's fab_preflight.py: a reference-designator label overlapping its
own footprint's outline is cosmetic and doesn't affect assembly.
"""

from __future__ import annotations

import re
from collections import Counter

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.gates.drc_types import finding_key, owned_by, violation_digest
from kforge.kicad import drc_violation_cap

# Owned categories come from the registry, not a private tuple here: an
# allowlist per gate is how track_width came to be discarded unseen. See
# kforge.gates.drc_types.
_TRACKED_TYPES = tuple(sorted(owned_by("PCB-SILK")))

# Ported verbatim from IDEN45 scripts/kicad/fab_preflight.py:135-143.
_OWNER_RE = re.compile(r"\b(?:of|field of|Segment of)\s+([A-Z]+[0-9]+)\b")


def _owner(desc: str) -> str | None:
    m = _OWNER_RE.search(desc)
    return m.group(1) if m else None


def _same_footprint(v) -> bool:
    owners = [_owner(i.get("description", "")) for i in v.get("items", [])]
    return len(owners) == 2 and owners[0] and owners[0] == owners[1]


def _detail(v) -> str:
    """What was violated, and where to go and look at it. KiCad's own
    description carries the numbers - "edge clearance 0.5000 mm; actual
    0.3200 mm" - and its items carry the board position, so a reader can
    open the board at the spot instead of hunting the layer for it. Cut at
    140 rather than 90: the old cut landed one character before the number
    that decides whether the violation matters."""
    detail = v.get("description", "")[:140]
    for item in v.get("items", []):
        pos = item.get("pos")
        if pos and "x" in pos and "y" in pos:
            return f"{detail} at ({pos['x']:g}, {pos['y']:g})"
    return detail


class PcbSilk:
    id = "PCB-SILK"
    stages = frozenset({"layout", "fab"})
    origin = (
        'the 199: silk-over-copper shipped while an error-only DRC said "0 violations"'
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        try:
            report = ctx.drc_report()
        except ForgeError as e:
            return unchecked(self, f"kicad-cli unavailable: {e}")

        violations = [
            v for v in report.get("violations", []) if v.get("type") in _TRACKED_TYPES
        ]

        findings = []

        counts = Counter(v.get("type") for v in violations)
        for vtype, count in sorted(counts.items()):
            if count == drc_violation_cap(vtype):
                findings.append(
                    Finding(
                        key=f"truncated:{vtype}",
                        detail=(
                            f"{vtype}: exactly {count} violations reported - KiCad's "
                            f"DRC engine caps this type at {count} and silently drops "
                            "the rest; the true count may be higher and can't be "
                            "trusted at face value"
                        ),
                    )
                )

        allowed = 0
        for i, v in enumerate(violations):
            vtype = v.get("type")
            if vtype == "silk_overlap" and _same_footprint(v):
                allowed += 1
                counts[vtype] -= 1  # the breakdown counts what still stands
                continue

            owners = sorted(
                {
                    o
                    for o in (
                        _owner(item.get("description", ""))
                        for item in v.get("items", [])
                    )
                    if o
                }
            )
            digest = violation_digest(vtype, v)
            key = finding_key(vtype, "+".join(owners), digest)
            findings.append(Finding(key=key, detail=_detail(v)))

        # Name the types rather than totalling them: this gate tracks
        # copper_edge_clearance as well as the two silk types, and ICARUS
        # read "2 silk/copper-edge violations" as two silk problems and went
        # looking at the wrong layer. Both were copper near the board edge.
        breakdown = ", ".join(
            f"{vtype} {n}" for vtype, n in sorted(counts.items()) if n
        )
        exempt = f", {allowed} same-footprint exemption(s) allowed" if allowed else ""
        return finish(
            self,
            ctx,
            findings,
            (breakdown or "no silk or copper-edge violations") + exempt,
        )
