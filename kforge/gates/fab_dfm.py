"""FAB-DFM: a board must be inside the published process capability of the
fab house it is actually going to.

PCB-ARMED already checks that a board's design rules bite at all - that
min_track_width isn't 0.0. It has no opinion on whether the number is one the
factory can hold. A board can be perfectly self-consistent, pass DRC clean,
and still be unorderable, because 0.05mm traces are legal in KiCad and not
manufacturable at any house on the list.

Two different questions get asked here, and both matter:

  * Are the design RULES at least as strict as the process? If DRC permits
    finer copper than the house can etch, a clean DRC run says nothing about
    manufacturability - the check that was supposed to protect the board was
    calibrated to nothing in particular.
  * Is the actual GEOMETRY inside the process? Rules only constrain what was
    drawn after they were set, and an autorouter will neck a track down below
    them to squeeze through a channel. The rules can be right and the copper
    still unmanufacturable.

The geometry half earned its place on 2026-08-23. ICARUS routed the coupon
with Freerouting, which reads the DSN's (width 100) as a target rather than a
floor, and the board came back carrying 301 segments under JLCPCB's 0.09mm
floor - 6 at 0.05, 4 at 0.06, 291 at 0.075 - concentrated on the SW buses in a
0.50mm channel. Measuring the board is what caught it; after widening, DRC
went 239 -> 24 violations.

The report went on to say DRC would not have caught it - every one of the 301
reported as connection_width, none as a track-width violation. That mechanism
does not hold: kforge probed a 0.05mm track under a 0.1mm min_track_width
against KiCad 10 and got both track_width and connection_width, and the same
repo's fix_track_width.py says at the time of the widening that the necked
tracks "come back as track_width errors". No raw report survives to settle it,
and ICARUS agrees it reads as a slip in the write-up.

The conclusion was right anyway, for a reason nobody proposed: kforge's own
PCB-DRC never tracked the track_width type, so it discarded the violation
before anyone looked. That is fixed (see its docstring), and it does not make
this check redundant. The two answer different questions - PCB-DRC compares
the copper to THIS BOARD'S rule, this gate compares it to the FACTORY'S floor.
A board whose own rule is slacker than the process passes DRC clean and is
still unorderable, which is the first bullet above, and the two bullets only
cover each other when both are asked.

Which house is opt-in (kforge.toml's [board] fab, or [boards.<name>] fab for
one board of several), the same stance PCB-PLANE and FAB-STACKUP take: kforge
cannot infer where a board is going, so an undeclared repo gets no finding
either way rather than a guess against whichever vendor happened to be
hardcoded.

House capability is data, not code - kforge/facts/fab/*.toml, carrying its own
source URL and verification date, because a number that can block a fab order
has to be one the person it blocks can go and argue with. Numbers a vendor
states inconsistently are recorded as open questions and deliberately not
checked; see jlcpcb.toml's min_annular_ring_mm for the worked example.

A board whose copper carries a laser microvia, or a blind or buried via, is an
HDI board, and is judged against the house's HDI process ([hdi] in its facts
file) without being told to: nothing else about a board says which product
line it needs, and a microvia cannot be built on any other. A house with no
HDI process fails such a board outright. On an HDI board the mechanical
checks (via drill, through-via aspect ratio) look at mechanically drilled
vias only, laser vias are held to the published laser drill range, and track
and space come from the HDI copper class. Any limit the HDI page does not
publish falls back to the house's standard one, and each finding cites the
page its number came from.

Same-net spacing is geometry DRC never measures: the clearance rules hold
copper of different nets apart, and two tracks of one net can leave a slot
of bare board between them narrower than the house can etch. Two parallel
power tracks 0.40 and 0.80mm wide, 0.7925mm apart on centre, left 0.1925mm
under JLCPCB's 0.25mm and passed everything. A house that publishes the
figure carries it as min_same_net_spacing_mm, with its own source, and
kforge.model.same_net says what is a slot and what is only the inside of a
bend. A house without it has the check skipped, and the evidence says so.

Origin: the 2026-08-16 community research pass -
JLCPCB's own DFM docs concede rules "differ slightly from board house to
board house", and people hand-verify against one vendor's numbers today
because no tooling abstracts it.
"""

from __future__ import annotations

import math

from kforge import ForgeError
from kforge.board.rules import OZ_MM, ROUNDING_MM, RULE_LIMITS
from kforge.facts import FabProfile, load_fab_profile
from kforge.gates.base import Context, Finding, finish, na
from kforge.gates.pcb_armed import RULES_FIX
from kforge.model.dru import silk_text_floor
from kforge.model.same_net import SameNetGap, same_net_gaps

_OZ_MM = OZ_MM

# Fab houses publish in mils, boards are drawn in mm, and the two never round
# to the same number: PCBWay's "6 mil" spacing is 0.1524mm, so a board whose
# rule says 0.15mm sits 2.4um under a limit it plainly satisfies. Findings
# like that are how a gate teaches people to ignore it. This tolerance is far
# below any real difference in process capability (those move in tens of
# microns) and comfortably above mil-to-mm rounding.
_ROUNDING_MM = ROUNDING_MM


def _closest_holes(design) -> tuple[float, str, str] | None:
    """The narrowest web between two mechanically drilled holes - vias that
    are not laser drilled, and through-hole and NPTH pads - as (gap mm, one
    hole, the other), or None with fewer than two. A slot is counted as a
    round hole of its first drill size, which the model keeps. Holes are
    bucketed on a grid first: a coupon has thousands."""
    from kforge.model.vias import absolute_pad_center

    holes = [
        (v.x_mm, v.y_mm, v.drill_mm / 2, f"via at ({v.x_mm:g}, {v.y_mm:g})")
        for v in design.vias
        if not v.laser and v.drill_mm > 0
    ]
    for part in design.parts.values():
        for land in part.lands:
            if land.drill_mm > 0:
                x, y = absolute_pad_center(part, land)
                holes.append((x, y, land.drill_mm / 2, f"{part.ref} pad {land.number}"))
    if len(holes) < 2:
        return None
    cell = 2 * max(r for _, _, r, _ in holes) + 1.0
    grid: dict[tuple[int, int], list[int]] = {}
    for i, (x, y, _, _) in enumerate(holes):
        grid.setdefault((int(x // cell), int(y // cell)), []).append(i)
    best = None
    for i, (x, y, r, a) in enumerate(holes):
        gx, gy = int(x // cell), int(y // cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((gx + dx, gy + dy), ()):
                    if j <= i:
                        continue
                    x2, y2, r2, b = holes[j]
                    centres = math.hypot(x2 - x, y2 - y)
                    if centres < 1e-6 and abs(r2 - r) < 1e-6:
                        continue  # one hole listed twice, as stacked pads are
                    gap = centres - r - r2
                    if best is None or gap < best[0]:
                        best = (gap, a, b)
    # Pairs never compared have webs over 1 mm, past any house's limit.
    return best


class FabDfm:
    id = "FAB-DFM"
    what = "the board is inside what its fab house says it can make"
    stages = frozenset({"layout", "fab"})
    origin = (
        "DFM thresholds keyed off one implicit vendor's "
        "numbers, and nothing checked a board against the house it ships to"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        cfg = ctx.board_config()
        house = cfg.get("fab")
        if not house:
            return na(
                self, 'no fab house declared in kforge.toml ([board] fab = "...")'
            )

        try:
            profile = load_fab_profile(house)
        except ForgeError as e:
            return finish(self, ctx, [Finding(key="fab", detail=str(e))], str(e))

        design = ctx.load_pcb()
        findings: list[Finding] = []
        laser = [v.drill_mm for v in design.vias if v.laser]
        mechanical = [v.drill_mm for v in design.vias if not v.laser]
        through = [v.drill_mm for v in design.vias if v.kind == "through"]
        rings = [
            (v.size_mm - v.drill_mm) / 2
            for v in design.vias
            if not v.laser and v.size_mm > v.drill_mm
        ]
        hdi_vias = sum(1 for v in design.vias if v.kind != "through")
        hdi = profile.hdi if hdi_vias else None
        if hdi_vias and hdi is None:
            findings.append(
                Finding(
                    key="hdi",
                    detail=(
                        f"board has {hdi_vias} laser or blind/buried via(s); "
                        f"{profile.name} declares no HDI process "
                        f"({profile.source})"
                    ),
                )
            )

        def limit(key: str):
            """A limit and the profile that publishes it: the HDI page's own
            number on an HDI board, then the board's copper class where the
            house publishes the figure per weight (NextPCB's annular ring),
            otherwise the house's standard one."""
            if hdi and key in hdi.limits:
                return hdi.limits[key], hdi
            if klass and key in klass.limits:
                return klass.limits[key], classes
            return profile.limits.get(key), profile

        # The house's legend floor is for characters, so it is held against
        # the least stroke the board's rules let silkscreen text have: kforge's
        # .kicad_dru rule where it has one (KiCad 11 holds silk lines to the
        # project's own minimum too), and any custom rule that lowers it.
        dru = ctx.pcb.with_suffix(".kicad_dru")
        try:
            text_mm, text_rule = silk_text_floor(
                dru.read_text() if dru.is_file() else "",
                design.rules.get("min_text_thickness"),
            )
        except ForgeError as e:
            text_mm, text_rule = None, None
            findings.append(
                Finding(
                    key="kicad_dru",
                    detail=(
                        f"{e}, so the floor its rules hold silkscreen text to "
                        "is not known"
                    ),
                )
            )
        if text_rule:
            text_what = (
                f"design rule {text_rule!r} in {dru.name}, the least stroke "
                "it lets silkscreen text have,"
            )
        else:
            text_what = (
                "design rule min_text_thickness (min_silk_line_width in KiCad 11)"
            )

        # key, value, floor, subject phrase (which names the thing in full, so a
        # finding never prints its own key twice), and the profile cited
        checks: list[tuple[str, float | None, float | None, str, FabProfile]] = []

        # Track and space move with copper weight, so they need the board's
        # copper weight before they can be looked up at all.
        classes = hdi if hdi and hdi.copper_classes else profile
        thicknesses = design.stackup.copper_thickness_mm.values()
        # KiCad keeps F.Cu and B.Cu on every board, so a single-layer board
        # has to say so ([boards.<name>] layers = 1).
        layers = cfg.get("layers") or len(design.stackup.copper_layers)
        klass = None
        only = classes.copper_classes
        if not thicknesses and len(only) == 1 and only[0].max_layers is None:
            # One class and no layer condition: the house publishes one figure
            # whatever the weight, so the copper can still be measured.
            klass = only[0]
            findings.append(
                Finding(
                    key="copper_weight",
                    detail=(
                        "the stackup declares no copper thickness; "
                        f"{classes.name} publishes one track/space class, up to "
                        f"{klass.max_oz:g} oz, and the copper is measured "
                        "against it, but the weight the board is ordered at "
                        "is unstated and the house will pick it for you"
                    ),
                )
            )
        elif not thicknesses:
            findings.append(
                Finding(
                    key="copper_weight",
                    detail=(
                        "the stackup declares no copper thickness, so the "
                        f"applicable {classes.name} track/space class cannot be "
                        "determined - the house picks the weight for you, and "
                        "with it the minimum trace width your board is held to"
                    ),
                )
            )
        else:
            oz = max(thicknesses) / _OZ_MM
            klass = classes.copper_class(oz, layers)
            if klass is None:
                findings.append(
                    Finding(
                        key="copper_weight",
                        detail=(
                            f"{oz:.2g} oz copper on {layers} layers is outside "
                            f"every process class {classes.name} publishes "
                            f"({classes.source}); kforge will not approximate it "
                            "to the nearest one"
                        ),
                    )
                )

        if klass:
            checks += [
                (
                    "min_track_width",
                    design.rules.get("min_track_width"),
                    klass.limits.get(RULE_LIMITS["min_track_width"]),
                    "design rule min_track_width",
                    classes,
                ),
                (
                    "min_clearance",
                    design.rules.get("min_clearance"),
                    klass.limits.get(RULE_LIMITS["min_clearance"]),
                    "design rule min_clearance",
                    classes,
                ),
                (
                    "track_width",
                    min((t.width_mm for t in design.tracks), default=None),
                    klass.limits.get("min_track_width_mm"),
                    "the narrowest track on the board",
                    classes,
                ),
            ]

        closest = _closest_holes(design)
        for key, value, limit_key, what in (
            (
                "min_through_hole_diameter",
                design.rules.get("min_through_hole_diameter"),
                RULE_LIMITS["min_through_hole_diameter"],
                "design rule min_through_hole_diameter",
            ),
            (
                "via_drill",
                min(mechanical, default=None),
                "min_drill_mm",
                "the smallest via drill on the board",
            ),
            (
                "laser_drill",
                min(laser, default=None) if hdi else None,
                "min_laser_drill_mm",
                "the smallest laser via drill on the board",
            ),
            (
                "min_microvia_drill",
                design.rules.get("min_microvia_drill") if hdi else None,
                RULE_LIMITS["min_microvia_drill"],
                "design rule min_microvia_drill",
            ),
            (
                "min_via_diameter",
                design.rules.get("min_via_diameter"),
                RULE_LIMITS["min_via_diameter"],
                "design rule min_via_diameter",
            ),
            # KiCad's min_via_annular_width holds every via, laser ones too,
            # and a laser via's ring is not the mechanical figure; on an HDI
            # board the mechanical vias' own rings are measured instead.
            (
                "via_annular_ring",
                min(rings, default=None) if hdi else None,
                "min_annular_ring_mm",
                "the narrowest mechanical via annular ring on the board",
            ),
            (
                "min_via_annular_width",
                None if hdi else design.rules.get("min_via_annular_width"),
                RULE_LIMITS["min_via_annular_width"],
                "design rule min_via_annular_width",
            ),
            (
                "min_hole_to_hole",
                design.rules.get("min_hole_to_hole"),
                RULE_LIMITS["min_hole_to_hole"],
                "design rule min_hole_to_hole",
            ),
            (
                "hole_to_hole",
                closest[0] if closest else None,
                "min_hole_to_hole_mm",
                f"the narrowest web between two drilled holes ({closest[1]} "
                f"and {closest[2]})"
                if closest
                else "",
            ),
            (
                "min_text_height",
                design.rules.get("min_text_height"),
                RULE_LIMITS["min_text_height"],
                "design rule min_text_height",
            ),
            (
                "min_text_thickness",
                text_mm,
                RULE_LIMITS["min_text_thickness"],
                text_what,
            ),
            (
                "min_copper_edge_clearance",
                design.rules.get("min_copper_edge_clearance"),
                RULE_LIMITS["min_copper_edge_clearance"],
                "design rule min_copper_edge_clearance",
            ),
        ):
            floor, source = limit(limit_key)
            checks.append((key, value, floor, what, source))

        checked = 0
        measured = 0
        for key, value, floor, what, source in checks:
            if value is None or floor is None:
                continue
            checked += 1
            measured += int(what.startswith("the "))
            if value < floor - _ROUNDING_MM:
                findings.append(
                    Finding(
                        # The value is part of the key: an accept is for this
                        # figure, and a worse one later is a new finding.
                        key=f"{key}@{round(value, 3):g}",
                        detail=(
                            f"{what} is {value:g}mm, below {source.name}'s "
                            f"{floor:g}mm ({source.source}, verified "
                            f"{source.verified_on})"
                        ),
                    )
                )

        # Ceilings: only HDI publishes any so far.
        widest, source = limit("max_laser_drill_mm")
        if hdi and laser and widest is not None:
            checked += 1
            measured += 1
            if max(laser) > widest + _ROUNDING_MM:
                findings.append(
                    Finding(
                        key="laser_drill_max",
                        detail=(
                            f"the largest laser via drill on the board is "
                            f"{max(laser):g}mm, above {source.name}'s "
                            f"{widest:g}mm ({source.source}, verified "
                            f"{source.verified_on})"
                        ),
                    )
                )
        ratio, source = limit("max_aspect_ratio")
        thick = design.stackup.board_thickness_mm
        if through and thick and ratio is not None and min(through) > 0:
            checked += 1
            measured += 1
            got = thick / min(through)
            if got > ratio + 0.05:
                findings.append(
                    Finding(
                        key="aspect_ratio",
                        detail=(
                            f"a {min(through):g}mm through via in a {thick:g}mm "
                            f"board is {got:.3g}:1, past {source.name}'s "
                            f"{ratio:g}:1 ({source.source}, verified "
                            f"{source.verified_on})"
                        ),
                    )
                )

        # Thickness and layer count: no HDI page publishes them yet, so the
        # house's standard process answers.
        limits = profile.limits
        thickness = design.stackup.board_thickness_mm
        supported = limits.get("board_thickness_mm")
        offered = f"{profile.name} offers"
        if isinstance(supported, dict):
            # A flex process lists its thicknesses per layer count.
            offered = f"{profile.name} offers at {layers} layer{'s' * (layers > 1)}"
            supported = supported.get(str(layers), [])
            if thickness is not None and not supported:
                findings.append(
                    Finding(
                        key="board_thickness",
                        detail=(
                            f"{profile.name} {profile.process} publishes no "
                            f"thickness for {layers} layers ({profile.source})"
                        ),
                    )
                )
        if thickness is not None and supported:
            checked += 1
            # The stackup sum carries float noise (0.799999 for 0.8).
            if not any(abs(thickness - t) < 0.005 for t in supported):
                findings.append(
                    Finding(
                        key="board_thickness",
                        detail=(
                            f"board is {thickness:g}mm thick; {offered} "
                            f"{', '.join(f'{t:g}' for t in supported)}mm "
                            f"({profile.source})"
                        ),
                    )
                )

        max_layers = limits.get("max_copper_layers")
        if layers and max_layers:
            checked += 1
            if layers > max_layers:
                findings.append(
                    Finding(
                        key="copper_layers",
                        detail=(
                            f"{layers} copper layers; {profile.name} builds up to "
                            f"{max_layers} ({profile.source})"
                        ),
                    )
                )

        # A slot between two tracks of one net: DRC never measures it, since
        # both sides are the same net, but the house still has to etch it.
        spacing = profile.min_same_net_spacing
        same_net = ""
        if spacing is None:
            same_net = (
                f"; same-net track spacing not checked: {profile.name} "
                "publishes no min_same_net_spacing_mm"
            )
        elif design.tracks:
            checked += 1
            measured += 1
            narrowest: dict[str, SameNetGap] = {}
            for gap in same_net_gaps(design, spacing.value_mm - _ROUNDING_MM):
                # 0.1 mm: far coarser than float noise, and the copper on
                # either side has to move for the place to change.
                key = (
                    f"same_net_gap:{gap.net}@{round(gap.x_mm, 1) + 0.0:.1f},"
                    f"{round(gap.y_mm, 1) + 0.0:.1f}"
                )
                if key not in narrowest or gap.gap_mm < narrowest[key].gap_mm:
                    narrowest[key] = gap
            for key, gap in sorted(narrowest.items()):
                w1, w2 = gap.widths_mm
                findings.append(
                    Finding(
                        key=key,
                        detail=(
                            f"net {gap.net} on {gap.layer}: tracks {w1:g}mm and "
                            f"{w2:g}mm wide leave {gap.gap_mm:.4g}mm of bare "
                            f"board between them at ({gap.x_mm:.2f}, "
                            f"{gap.y_mm:.2f}), under {profile.name}'s "
                            f"{spacing.value_mm:g}mm same-net spacing "
                            f"({spacing.source}); widen one until they "
                            "overlap, or move them the limit apart"
                        ),
                    )
                )

        # Cost cliffs: inside the process, past the price. The board is
        # buildable, so these come last and never stand in for a limit.
        plated = [
            (v.drill_mm, f"via at ({v.x_mm:g}, {v.y_mm:g})")
            for v in design.vias
            if not v.laser and v.drill_mm > 0
        ] + [
            (land.drill_mm, f"{part.ref} pad {land.number}")
            for part in design.parts.values()
            for land in part.lands
            if land.pad_type == "thru_hole" and land.drill_mm > 0
        ]
        for cliff in profile.cost_cliffs:
            if not plated or layers < cliff.min_layers:
                continue
            checked += 1
            measured += 1
            small = [h for h in plated if h[0] < cliff.min_drill_mm - _ROUNDING_MM]
            if not small:
                continue
            drill, where = min(small)
            findings.append(
                Finding(
                    key=cliff.key,
                    detail=(
                        f"{len(small)} plated hole(s) under {cliff.min_drill_mm:g}mm "
                        f"on {layers} layers, the smallest {drill:g}mm ({where}): "
                        f"{cliff.cost} ({cliff.source})"
                    ),
                )
            )

        process = f"{profile.name} {profile.process}"
        questions = len(profile.open_questions)
        verified = profile.verified_on
        if hdi:
            process += f" and {hdi.name}"
            questions += len(hdi.open_questions)
            verified += f", HDI {hdi.verified_on}"
        return finish(
            self,
            ctx,
            findings,
            # Says which limits came from where, because "11 limits checked"
            # reads as eleven properties of the board when all but two are
            # properties of its design rules.
            f"{process}: {checked} limit(s) checked "
            f"({measured} measured from the board, the rest from its design "
            f"rules), {questions} open question(s) not "
            f"checked (verified {verified}){same_net}",
            notes=(
                [RULES_FIX]
                if any(f.key.split("@")[0] in RULE_LIMITS for f in findings)
                else []
            ),
        )
