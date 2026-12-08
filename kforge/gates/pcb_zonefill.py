"""PCB-ZONEFILL: the zone fill saved in the board file must still match what
a fresh pour of the same zones produces.

Gerber and SVG export plot the STORED fill, not a fresh one. Edit a board
after its last pour - move a footprint, add a track, change a clearance rule -
and the fab package ships a picture of copper that no longer matches the
design. KiCad tracks this in memory (ZONE::m_needRefill) but never writes the
flag to the .kicad_pcb, so kforge's text parser structurally cannot read it.

Origin: the ICARUS agent's 2026-08-16 field report named this their
highest-value gap between their own preflight and kforge, and it was
first filed as unfixable in 1a for the reason above - any
check needs pcbnew, which the dependency rule reserves for kforge/board/ in
1b. That premise was wrong, and this gate is the correction: kicad-cli's
--check-zones re-pours before plotting, so plotting a board both ways and
comparing the copper answers the same question from outside the process, with
no pcbnew import and no write to the board file (verified against 10.0.3).

What it cannot do, stated plainly: this compares rendered copper, so a stale
fill too small to register is invisible to it. A pass means "no material
staleness", never "provably fresh" - 1b can do better with pcbnew, comparing
fill polygons directly.

Both the resolution and the threshold are measured, and the 2026-08-20 ICARUS
field report is why they are what they are. That report caught this gate
PASSING a board with one signal via added after the pour: a true copper delta
of 0.42 mm2 by a pcbnew oracle, which the gate then measured as 0.20 and let
through. Adding a via after the last pour is not a hypothetical edit - that
repo's own stitch_gnd.py does it.

The cause was resolution, not the threshold, though an earlier version of this
docstring blamed the wrong one. A stale fill's signature is often one small
isolated feature, and a via's 0.8mm void is 4.7 pixels across at 150 dpi -
mostly perimeter, so most of it never flips and the area reads far under the
truth. The same added via measures:

    150 dpi   0.057 mm2      <- 7x under, and what shipped first
    300 dpi   0.244 mm2
    600 dpi   0.308 mm2
    truth     0.42  mm2      (pcbnew GetFilledArea, ICARUS oracle)

So the comparison runs at kforge.report.board_diff._REFILL_DPI = 300, the knee
of that curve. Large-area staleness was never the problem: a zone clearance
rule change reads 41-147 mm2 at any resolution, because it moves the whole
pour perimeter at once.

STALE_MM2 is then pure policy, sitting above the noise and below the smallest
real edit. The noise was 0.0000 mm2 - not approximately, exactly - on all ten
zone layers of every board available on KiCad 10.0.3 (T45 v5 and v6, L45 v4,
ICARUS coupon) at both 300 and 600 dpi.

That held for a board poured by the KiCad that checks it, and no further.
On 10.0.8, boards poured by an earlier 10.0 read up to 0.043 mm2 on copper
that had not moved (T45 v6, ICARUS Rev A, MRBP v3 among them): five to seven
single pixels, tens of millimetres apart, one pixel short of failing a
current board. The same board re-poured on 10.0.8 reads 0.0000 again. So the
comparison counts a changed pixel only when another lies within three pixels
of it (kforge.report.board_diff._REFILL_COMPANY_PX), which takes those boards
back to nothing and leaves what a moved via reads where it was.

A zone that was never poured at all is the other half of this gate's job,
and it took until the 2026-08-23 ICARUS report to see it. kforge modelled
only filled polygons, so four ground zones drawn on In1.Cu and never filled
enumerated as no zones at all and the gate returned NA - on a board a pcbnew
oracle put 3416.77 mm2 from a fresh pour, roughly 68,000x the floor below.
That is not a near miss of a threshold, it is the worst case the gate exists
for: an unpoured outline plots gerbers with no plane copper whatsoever,
strictly worse than a stale fill. The layer enumeration now comes from the
zones' own declared layer sets (kforge.model.ZoneOutline), so an empty fill
reads as an empty fill.

The first version of that fix did not work, and how it failed is worth
keeping. It read `(fill yes ...)` as a designer setting - "this zone is meant
to be filled" - and skipped every zone without it. KiCad writes that token iff
the zone HAS fill data, so the filter excluded precisely the never-poured
zones it was written to catch, and the gate went on answering NA on the real
board. Every test for it passed, because every one of them hand-built a file
shape (fill yes, no filled_polygon) that KiCad does not produce. There is no
"leave this copper zone unfilled" setting to read: a rule area is the one zone
that is unpoured by design, and everything else with no fill under it is a
zone nobody has poured. That is a fab fact whatever the reason, and it is
overridable like any other finding when it was deliberate.

What remains invisible, measured by ICARUS against a render-accurate oracle
(a polygon XOR of stored-versus-fresh fill, minus the static copper a via
flashes on the plane): the last catch is a via moved 75um, and the first miss
is 50um, which is 0.048 mm2 of differing rendered copper. Between 75um and a
deleted via the raster runs 1.09-1.27x under the oracle - a surface-to-area
effect, not a bias worth correcting, since it only widens below the floor
where nothing is caught anyway. A via added on the pour's own net is
correctly silent: it takes no copper away.
"""

from __future__ import annotations

import math

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na, unchecked

DIFF_KEY = "zone_refill_diff"  # ctx.extra(DIFF_KEY): injectable diff_refill, test seam

# Policy, not a measurement limit: the noise underneath it is exactly zero.
# Set below the smallest real edit ICARUS measured that kforge should catch (an
# added via, 0.244 mm2 at the plotting resolution) and far above nothing.
STALE_MM2 = 0.05


def _plottable(layer: str) -> bool:
    """A concrete layer name, not a wildcard. Rule areas can be declared
    against `*.Cu` or `F&B.Cu`, which never string-matches the real layer a
    filled_polygon names - so a wildcard would read as "never poured" for
    every layer it covers. Keepouts are excluded before this, but nothing
    stops a file carrying a wildcard elsewhere, and a false FAIL on a plane
    is expensive to argue with."""
    return "*" not in layer and "&" not in layer


def _zone_key(zone, layer: str) -> str:
    """The override key for one zone/layer pair. Several pours on one net
    and one plane is the normal shape of a real board, so layer+net alone
    is not unique - and an override is matched on (gate, key), which means
    one `--accept` written for one zone would silence every other zone that
    collided with it, including zones added later. KiCad's own zone uuid is
    stable across re-pours and unique within the file."""
    net = zone.net or "?"
    return f"{layer}:{net}:{zone.uuid[:8]}" if zone.uuid else f"{layer}:{net}"


def _no_comparison(gate, ctx, unpoured: list[Finding], why: str):
    """The fresh-pour comparison could not run. If zones were never poured,
    that is a fact read out of the board file itself and it stands without
    any external tool. With nothing unpoured the gate still refuses: it
    could not look, and that is not the same as nothing to see."""
    if unpoured:
        return finish(
            gate,
            ctx,
            unpoured,
            f"{len(unpoured)} zone/layer pair(s) never poured; the poured "
            f"layers were not compared ({why})",
        )
    return unchecked(gate, why)


class PcbZonefill:
    id = "PCB-ZONEFILL"
    what = "the copper pours saved in the board file are what a fresh pour gives"
    stages = frozenset({"layout", "fab"})
    origin = (
        "ICARUS field report 2026-08-16: a board edited after its last pour "
        "exports gerbers of copper that no longer exists, and KiCad's own "
        "staleness flag is never written to the file"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        copper_layers = len(design.stackup.copper_layers) or "?"

        # Every copper zone on the board. A rule area is the one kind of zone
        # that is unpoured by design; there is no other, because KiCad has no
        # "leave this copper zone unfilled" setting. So an outline with no
        # fill under it is a zone nobody has poured - a fab fact, whatever the
        # reason, and overridable like any other finding if it was deliberate.
        copper_zones = [z for z in design.zone_outlines if not z.is_keepout]
        if not copper_zones:
            return na(self, "no zones on this board")

        unpoured = [
            Finding(
                key=_zone_key(z, layer),
                detail=(
                    f"{layer}: zone {z.net or '(no net)'} was never poured - "
                    "its outline is in the file but no fill is, so gerbers "
                    "plot no plane copper at all here. Fill the zones and "
                    "save before exporting fab data"
                ),
            )
            for z in copper_zones
            for layer in z.layers
            if _plottable(layer) and layer not in z.filled_layers
        ]

        # Diff every layer that carries copper, read from the fill data
        # itself: copper in the file gets plotted into the gerbers whatever
        # its zone says about itself, so nothing that exists may escape the
        # comparison. The layers above have no copper to compare and are
        # already findings.
        layers = sorted({z.layer for z in design.zones})
        if not layers:
            return finish(
                self,
                ctx,
                unpoured,
                f"{len(copper_zones)} copper zone(s) on this board, none of "
                "them poured - nothing to compare against a fresh pour",
            )

        diff = ctx.extra(DIFF_KEY)
        if diff is None:
            try:
                from kforge.report.board_diff import diff_refill
            except ImportError as e:
                # An install predating the resvg-py/Pillow dependency reaches
                # here. run_stage only turns ForgeError into a single failed
                # gate, so letting ImportError out would take the whole stage
                # down over one optional rasterizer.
                return _no_comparison(
                    self,
                    ctx,
                    unpoured,
                    f"rasterizer unavailable ({e}); reinstall kforge to pick up "
                    "its resvg-py and Pillow dependencies",
                )

            diff = diff_refill

        try:
            deltas = diff(ctx.pcb, layers)
        except ForgeError as e:
            return _no_comparison(self, ctx, unpoured, f"kicad-cli unavailable: {e}")

        findings = unpoured + [
            Finding(
                # The layer and how much of it is stale, in whole mm2 rounded
                # up: an accept for a little staleness does not cover a lot.
                key=f"{d.layer}@{math.ceil(d.changed_mm2)}",
                detail=(
                    f"{d.layer}: {d.changed_mm2:.2f} mm2 of copper differs "
                    f"between the stored fill and a fresh pour (over the "
                    f"{STALE_MM2} mm2 floor) - re-pour the zones and save "
                    "before exporting fab data"
                ),
            )
            for d in deltas
            if d.changed_mm2 > STALE_MM2
        ]
        # A board with no .kicad_pro has no rules of its own, so kicad-cli
        # re-pours against KiCad's defaults and the number below compares the
        # stored fill to a pour under rules that are not this board's. Say so:
        # ICARUS read a 5.892 mm2 delta on such a board and had no way to tell
        # how much of it was staleness and how much was different rules.
        caveat = ""
        if not design.rules:
            caveat = (
                " - NOTE: no .kicad_pro, so the fresh pour used KiCad's default "
                "rules, not this board's; the difference is not all staleness"
            )
        worst = max((d.changed_mm2 for d in deltas), default=0.0)
        unpoured_note = (
            f", {len(unpoured)} zone/layer pair(s) never poured" if unpoured else ""
        )
        return finish(
            self,
            ctx,
            findings,
            f"{len(layers)} of {copper_layers} copper layer(s) carry zones, "
            f"worst {worst:.3f} mm2 differs from a fresh pour "
            f"(flagged above {STALE_MM2} mm2){unpoured_note}{caveat}",
        )
