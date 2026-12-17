"""PCB-DRC: shorts, clearance, dangling vias, narrow connections, and
unconnected items - the DRC categories that mean a board doesn't actually
work, as opposed to PCB-SILK's silk/copper-edge cosmetics.

Origin: field report from a real board (2026-08-16) - kforge gate --stage
layout passed with PCB-SILK reporting 0, while the same board had 6
shorting_items and 15 clearance violations that nothing in kforge
mentioned anywhere. The stage's NOT SHIPPABLE verdict was coincidental,
driven entirely by an unrelated cosmetic FP-KLC finding - fixing that
alone would have flipped the gate to SHIPPABLE with the copper defects
still on the board. A kforge layout/fab pass must never be read as
"copper-clean" without this gate.

No severity filtering, same stance as PCB-SILK: "the 199" incident is
exactly what happens when a WARNING-severity defect gets filtered out by
something that only looked at errors. drc_json already runs with
--severity-all.

track_width was added on 2026-08-23, and the way it was missing is worth
recording. ICARUS reported that this gate did not catch 301 track segments
Freerouting had necked below their 0.1mm rule, and gave the reason as
KiCad reporting every one of them as connection_width and none as a
track-width violation. That mechanism does not reproduce - two independent
probes against KiCad 10 raise track_width, their own fix_track_width.py
says the necked tracks "come back as track_width errors", and their board
sets track_width to error and connection_width to warning. But the
conclusion held: the type was simply not in the list above, so the
violation was discarded before anyone looked at it.

connection_width does not cover it either. That fires on min_connection,
which a board is free to set slacker than min_track_width - and measured
on such a board, a 0.05mm track under a 0.1mm rule raises track_width
ALONE, and this gate passed it. A report that turns out to be right for a
reason nobody proposed is worth more than one that is simply right.
"""

from __future__ import annotations

import re
from collections import Counter

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.gates.drc_types import finding_key, owned_by, placed, violation_digest
from kforge.kicad import drc_violation_cap

# Owned categories come from the registry, not a private tuple here. This
# gate carrying its own list is how track_width came to be discarded before
# anyone looked at it. See kforge.gates.drc_types.
_TRACKED_TYPES = tuple(sorted(owned_by("PCB-DRC")))
_NET_RE = re.compile(r"\[([^\]]+)\]")
# "... minimum connection width 0.1000 mm; actual 0.0668 mm) (F.Cu)"
_NECK_RE = re.compile(
    r"connection width ([\d.]+) mm; actual ([\d.]+) mm\)\s*\(([^)]+)\)"
)


def _neck_places(pcb, violations) -> dict[int, str]:
    """Where each connection_width finding is, which kicad-cli's report
    leaves out: KiCad's own neck search, run again on the
    net's copper (kforge.board.board_necks), matched to the finding by
    width. Nothing is added where pcbnew cannot run or no neck matches."""
    from kforge.board import board_necks

    asked = {}
    for i, v in enumerate(violations):
        m = _NECK_RE.search(v.get("description", ""))
        nets = _nets(v)
        if v.get("type") == "connection_width" and m and len(nets) == 1:
            asked[i] = (nets[0], m.group(3), float(m.group(1)), float(m.group(2)))
    if not asked:
        return {}
    wanted = sorted({(net, layer, mn) for net, layer, mn, _ in asked.values()})
    try:
        found = board_necks(pcb, wanted)
    except ForgeError:
        return {}
    places = {}
    for i, (net, layer, _, actual) in asked.items():
        at = [
            n.at for n in found.get((net, layer), [])
            if abs(n.width / 1_000_000 - actual) < 0.0006
        ]  # fmt: skip
        if at:
            places[i] = "; at " + ", ".join(
                f"({x / 1_000_000:.3f}, {y / 1_000_000:.3f}) mm" for x, y in at
            )
    return places


_SLIVER_LAYER_RE = re.compile(r"\(([^()]*Cu)\)\s*$")


def _sliver_places(pcb, violations) -> dict[int, tuple[tuple[float, float], ...]]:
    """Where each copper_sliver finding is, which KiCad keeps to itself (the
    finding names no item): its own vertex test, run again on the layer's
    merged copper (kforge.board.board_slivers). KiCad reports a layer's
    slivers in the order the test finds them, so they pair up in order;
    where the counts differ, or pcbnew cannot run, nothing is added."""
    from kforge.board import board_slivers

    by_layer: dict[str, list[int]] = {}
    for i, v in enumerate(violations):
        m = _SLIVER_LAYER_RE.search(v.get("description", ""))
        if v.get("type") == "copper_sliver" and m:
            by_layer.setdefault(m.group(1), []).append(i)
    if not by_layer:
        return {}
    try:
        found = board_slivers(pcb, sorted(by_layer))
    except ForgeError:
        return {}
    places = {}
    for layer, indices in by_layer.items():
        spots = found.get(layer, [])
        if len(spots) == len(indices):
            for i, spot in zip(indices, spots, strict=True):
                places[i] = (spot,)
    return places


def _nets(v) -> list[str]:
    text = (
        v.get("description", "")
        + " "
        + " ".join(i.get("description", "") for i in v.get("items", []))
    )
    return sorted({m.lstrip("/") for m in _NET_RE.findall(text)})


def _unrouted_findings(unrouted: list[dict]) -> list[Finding]:
    """One finding for each net with a connection missing, keyed on the net.

    KiCad names a different pair of items for the same missing connection
    from one run to the next, and on a half-routed board even their number
    moves: three runs of one unchanged board reported 319, 312 and 307. The
    net is what stays put, so it is the key, and the count is in the words
    only. A fingerprint of the items, which every other category is keyed
    on, gave an unrouted connection a new key on every run.
    """
    by_net: dict[str, list[dict]] = {}
    findings = []
    for v in unrouted:
        nets = _nets(v)
        if nets:
            by_net.setdefault("+".join(nets), []).append(v)
        else:  # nothing to key on but what KiCad wrote
            findings.append(
                Finding(
                    key=finding_key(v["type"], "", violation_digest(v["type"], v)),
                    detail=v.get("description", "")[:120],
                    at=placed(v),
                )
            )
    for net, group in sorted(by_net.items()):
        n = len(group)
        ends = " and ".join(i.get("description", "") for i in group[0].get("items", []))
        detail = f"{n} missing connection{'' if n == 1 else 's'} on {net}"
        if ends:
            detail += f"; KiCad names, for one: {ends}"
        at = tuple(point for v in group for point in placed(v))
        findings.append(
            Finding(key=f"unconnected_items:{net}", detail=detail[:240], at=at)
        )
    return findings


class PcbDrc:
    id = "PCB-DRC"
    what = "no shorts, clearance or width violations, dangling vias or unrouted connections"
    stages = frozenset({"layout", "fab"})
    origin = (
        "2026-08-16: a board passed PCB-SILK with 0 while KiCad DRC reported "
        "6 shorting_items and 15 clearance violations - nothing else in kforge "
        "checked for them"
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
        unrouted = report.get("unconnected_items", [])
        items = violations + unrouted

        findings = []

        counts = Counter(v["type"] for v in items)
        for vtype, count in sorted(counts.items()):
            cap = drc_violation_cap(vtype)
            if cap is None:
                findings.append(
                    Finding(
                        key=f"unverifiable:{vtype}",
                        detail=(
                            f"{vtype}: {count} violation(s) reported, but this "
                            "type's KiCad truncation cap is not reliably known "
                            "(confirmed 2026-08-16: real counts of 505 and 502 "
                            "seen across two very different rule thresholds on "
                            "the same board, matching neither the 199 nor 499 "
                            "known caps) - the true count cannot be verified "
                            "from this report alone"
                        ),
                    )
                )
            elif count == cap:
                findings.append(
                    Finding(
                        key=f"truncated:{vtype}",
                        detail=(
                            f"{vtype}: exactly {count} violations reported - "
                            f"KiCad's DRC engine caps this type at {count} and "
                            "silently drops the rest; the true count may be "
                            "higher and can't be trusted at face value"
                        ),
                    )
                )

        places = _neck_places(ctx.pcb, violations)
        slivers = _sliver_places(ctx.pcb, violations)
        for i, v in enumerate(violations):
            vtype = v["type"]
            nets = _nets(v)
            digest = violation_digest(vtype, v)
            # A neck KiCad's own search located is said in the words; the
            # item's position would only be where its track starts.
            findings.append(
                Finding(
                    key=finding_key(vtype, "+".join(nets), digest),
                    detail=v.get("description", "")[:120] + places.get(i, ""),
                    at=() if i in places else slivers.get(i) or placed(v),
                )
            )

        findings += _unrouted_findings(unrouted)
        return finish(
            self,
            ctx,
            findings,
            f"{len(violations)} short/clearance/via/width violation(s), "
            f"{len(unrouted)} unconnected item(s)",
        )
