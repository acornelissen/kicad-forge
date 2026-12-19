"""kforge board rules: a board's design rules, raised to its fab house's floor.

KiCad's DRC holds a board to the minimums in its project file, and a new
project's are KiCad's own: two of them zero, which switches the check off,
and the rest looser or tighter than any one house by accident. A board
checked against those passes DRC with copper nobody can make. PCB-ARMED
refuses the zeros and FAB-DFM refuses every rule under the house's floor;
this sets them, so the fix is one command and not a walk through Board
Setup with the house's capability page open.

It only ever raises a rule. A minimum someone set stricter than the house
needs is a decision about the board, and stays.

The house's legend floor is a floor for characters, and goes in the
board's .kicad_dru as a rule that holds silkscreen text only (see
kforge.model.dru), not in min_text_thickness: KiCad 11 holds every silk
line to that, and KiCad's own footprints draw silk at 0.12 mm.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.board.project import read_project, write_project
from kforge.config import board_config, board_names
from kforge.facts import FabProfile, load_fab_profile
from kforge.model.dru import (
    TEXT_RULE_NAME,
    kforge_text_rule_mm,
    silk_text_floor,
    text_rule,
)
from kforge.model.from_pcb import project_rule_name

OZ_MM = 0.035  # 1 oz/ft2 of copper is 35 um

# Fab houses publish in mils and boards are drawn in mm: a rule 2 um under
# a floor it plainly meets is not under it. The same tolerance FAB-DFM uses.
ROUNDING_MM = 0.005

# KiCad 10's own minimums in a new project, which it also takes for a rule
# the project file does not state. Two are zero, which switches the check
# off.
KICAD_DEFAULTS = {
    "min_clearance": 0.0,
    "min_connection": 0.0,
    "min_track_width": 0.2,
    "min_through_hole_diameter": 0.3,
    "min_microvia_drill": 0.1,
    "min_via_diameter": 0.5,
    "min_via_annular_width": 0.1,
    "min_hole_to_hole": 0.25,
    "min_text_height": 0.8,
    "min_text_thickness": 0.08,
    "min_copper_edge_clearance": 0.5,
}

# Design rule -> the limit a fab profile publishes for it. FAB-DFM checks a
# board's rules against these same pairs. A connection narrower than the
# thinnest track the house etches is not copper it can make, so
# min_connection takes the track floor; PCB-ARMED is the gate that reads it.
RULE_LIMITS = {
    "min_track_width": "min_track_width_mm",
    "min_clearance": "min_clearance_mm",
    "min_connection": "min_track_width_mm",
    "min_through_hole_diameter": "min_drill_mm",
    "min_microvia_drill": "min_laser_drill_mm",
    "min_via_diameter": "min_via_diameter_mm",
    "min_via_annular_width": "min_annular_ring_mm",
    "min_hole_to_hole": "min_hole_to_hole_mm",
    "min_text_height": "min_text_height_mm",
    "min_text_thickness": "min_text_thickness_mm",
    "min_copper_edge_clearance": "min_copper_to_edge_mm",
}

# The floor that goes in the .kicad_dru rather than the project file, and
# how a report names it.
TEXT_FLOOR_RULE = "min_text_thickness"
TEXT_RULE_LABEL = "text_thickness (.kicad_dru)"

# KiCad 11's own min_silk_line_width in a new project (DEFAULT_SILK_TEXT_WIDTH
# * 0.8, board_design_settings.cpp, 11.0.0-rc1): what its footprints' 0.12 mm
# silk is drawn to pass.
KICAD_11_SILK_LINE_MM = 0.12

# Track and space move with copper weight: the house publishes them per
# class, and nowhere else.
_CLASS_RULES = ("min_track_width", "min_clearance", "min_connection")


def rule_floors(
    profile: FabProfile, layers: int, oz: float, hdi_board: bool = False
) -> dict[str, tuple[float, FabProfile]]:
    """Each design rule this house publishes a floor for, on a board of this
    many layers and this copper weight: rule -> (floor in mm, the profile
    that publishes it).

    The lookup is FAB-DFM's: on a board with laser or blind vias the HDI
    page's own number, then the copper class where the house publishes the
    figure per weight, otherwise the house's standard one. Raises ForgeError
    when the house publishes no track and space class the board fits: a
    floor nobody published is not approximated.
    """
    hdi = profile.hdi if hdi_board else None
    if hdi_board and hdi is None:
        raise ForgeError(
            f"the board has laser or blind/buried vias and {profile.name} "
            f"declares no HDI process ({profile.source}), so its floors for "
            "this board are not known"
        )
    classes = hdi if hdi and hdi.copper_classes else profile
    klass = classes.copper_class(oz, layers)
    if klass is None:
        raise ForgeError(
            f"{classes.name} publishes no track and spacing limits for a "
            f"{layers}-layer, {oz:g} oz board ({classes.source})"
        )

    def limit(key: str):
        if hdi and key in hdi.limits:
            return hdi.limits[key], hdi
        if key in klass.limits:
            return klass.limits[key], classes
        return profile.limits.get(key), profile

    floors: dict[str, tuple[float, FabProfile]] = {}
    for rule, key in RULE_LIMITS.items():
        if rule == "min_microvia_drill" and not hdi:
            continue
        # KiCad's annular rule holds laser vias too, and theirs is not the
        # mechanical figure, so FAB-DFM measures the rings on an HDI board.
        if rule == "min_via_annular_width" and hdi:
            continue
        if rule in _CLASS_RULES:
            value, source = klass.limits.get(key), classes
        else:
            value, source = limit(key)
        if isinstance(value, (int, float)):
            floors[rule] = (float(value), source)
    return floors


@dataclass(frozen=True)
class RuleChange:
    rule: str  # as the project file names it (KiCad 11 renamed one)
    was: float | None  # as the project file states it; None when it does not
    floor: float
    source: str  # the profile that publishes the floor


@dataclass
class RulesReport:
    house: str
    layers: int
    oz: float
    project: Path
    raised: list[RuleChange] = field(default_factory=list)
    kept: list[RuleChange] = field(default_factory=list)
    written: bool = False  # the files were written
    files: list[Path] = field(default_factory=list)  # which
    changed: bool = False  # there was something to write
    # What else changed, or was left for the person to decide, in a line each.
    notes: list[str] = field(default_factory=list)


def _stated(pro: Path) -> tuple[dict, dict, dict]:
    """(the whole project file, its design settings, its design rules
    table). A board with no project file gets one holding only the rules."""
    data = read_project(pro)
    board = data.get("board")
    if not isinstance(board, dict):
        board = data["board"] = {}
    settings = board.setdefault("design_settings", {})
    rules = settings.setdefault("rules", {})
    return data, settings, rules


def raise_rules(
    pcb: Path, repo: Path, house: str | None = None, write: bool = True
) -> RulesReport:
    """Raise every design rule under the fab house's floor up to it, in the
    project file beside `pcb`. Never loosens one. With write=False it only
    reports."""
    from kforge.model.from_pcb import load_pcb

    pcb = Path(pcb)
    design = load_pcb(pcb)
    cfg = board_config(repo, board_names(repo, pcb))
    house = house or cfg.get("fab")
    if not house:
        raise ForgeError(
            "no fab house to take the floors from: name one in kforge.toml "
            '([board] fab = "jlcpcb") or pass --fab'
        )
    profile = load_fab_profile(house)
    # KiCad keeps F.Cu and B.Cu on every board, so a single-layer board has
    # to say so ([boards.<name>] layers = 1), as FAB-DFM reads it.
    layers = cfg.get("layers") or len(design.stackup.copper_layers)
    thicknesses = design.stackup.copper_thickness_mm.values()
    if not thicknesses:
        raise ForgeError(
            f"{pcb.name}'s stackup declares no copper weight, and track and "
            "spacing floors depend on it. Set it first: kforge board stackup "
            f"--pcb {pcb} --copper-oz <oz> --finish <finish>"
        )
    oz = max(thicknesses) / OZ_MM
    hdi_board = any(v.kind != "through" for v in design.vias)
    floors = rule_floors(profile, layers, oz, hdi_board)

    pro = pcb.with_suffix(".kicad_pro")
    data, settings, rules = _stated(pro)
    report = RulesReport(house=profile.name, layers=layers, oz=oz, project=pro)
    project_changed = False
    for rule, (floor, source) in floors.items():
        if rule == TEXT_FLOOR_RULE:
            continue
        # KiCad 11 keeps some rules under a new name; one written under the
        # old name in a project it saved is never read.
        named = project_rule_name(settings, rule)
        stated = rules.get(named)
        was = stated if isinstance(stated, (int, float)) else None
        change = RuleChange(rule=named, was=was, floor=floor, source=source.name)
        # A rule the file does not state is KiCad's default, which may
        # already be stricter than the house: writing the floor would
        # loosen it.
        holds = was if was is not None else KICAD_DEFAULTS.get(rule, 0.0)
        if holds < floor - ROUNDING_MM:
            rules[named] = floor
            project_changed = True
            report.raised.append(change)
        else:
            report.kept.append(change)

    dru = pcb.with_suffix(".kicad_dru")
    dru_text = dru.read_text() if dru.is_file() else ""
    new_dru = None
    if TEXT_FLOOR_RULE in floors:
        floor, source = floors[TEXT_FLOOR_RULE]
        new_dru, moved = _hold_text(report, settings, rules, dru_text, floor, source)
        project_changed = project_changed or moved

    report.changed = project_changed or (new_dru is not None and new_dru != dru_text)
    if write and project_changed:
        write_project(pro, data)
        report.files.append(pro)
    if write and new_dru is not None and new_dru != dru_text:
        dru.write_text(new_dru)
        report.files.append(dru)
    report.written = bool(report.files)
    return report


def _hold_text(
    report: RulesReport,
    settings: dict,
    rules: dict,
    dru_text: str,
    floor: float,
    source: FabProfile,
) -> tuple[str | None, bool]:
    """Hold silkscreen text to the house floor with kforge's .kicad_dru
    rule. Returns the .kicad_dru text to write (None when it needs no
    change) and whether the project's rules changed.

    Never loosens text: the rule takes the stricter of the floor and what
    holds text now. On a KiCad 10 project (design settings schema 3 or
    older) min_text_thickness only ever held text, and KiCad 11 would hold
    every silk line to it, so the rule takes it over and the project stops
    stating it. A KiCad 11 project's min_silk_line_width is a rule for silk
    lines, which no house publishes: it stays as the project has it.
    """
    named = project_rule_name(settings, TEXT_FLOOR_RULE)
    stated = rules.get(named)
    stated = stated if isinstance(stated, (int, float)) else None
    ours = kforge_text_rule_mm(dru_text)
    if ours is None and _OUR_RULE.search(dru_text):
        raise ForgeError(
            f"the .kicad_dru's rule {TEXT_RULE_NAME!r} is not as kforge writes "
            "it, so it may not hold every silkscreen text: rename it to keep "
            "it as your own, or delete it, and run kforge board rules again"
        )
    # What holds silkscreen text now: kforge's rule, else the project's
    # minimum (KiCad's default where it states none).
    if ours is not None:
        holds = ours
    elif stated is not None:
        holds = stated
    else:
        holds = KICAD_DEFAULTS[TEXT_FLOOR_RULE]
    change = RuleChange(
        rule=TEXT_RULE_LABEL,
        was=ours if ours is not None else stated,
        floor=floor,
        source=source.name,
    )
    if holds < floor - ROUNDING_MM:
        report.raised.append(change)
    else:
        report.kept.append(change)
    # A later custom rule of the person's can still hold some text to less.
    least, rule = silk_text_floor(with_text_rule(dru_text, max(floor, holds)), None)
    if least is not None and least < floor - ROUNDING_MM:
        report.notes.append(
            f"the .kicad_dru rule {rule!r} lets some silkscreen text be "
            f"{least:g} mm, under the floor; FAB-DFM will say so"
        )

    moved = False
    if named == TEXT_FLOOR_RULE and stated is not None:
        del rules[named]
        moved = True
        report.notes.append(
            f"min_text_thickness {stated:g} mm moved to the .kicad_dru rule "
            f"{TEXT_RULE_NAME!r}, which holds only text: KiCad 11 holds every "
            "silk line to min_text_thickness"
        )
    elif stated is not None and stated > KICAD_11_SILK_LINE_MM + ROUNDING_MM:
        report.notes.append(
            f"{named} {stated:g} mm kept: KiCad 11 holds every silk line to it, "
            f"and KiCad's own footprints draw silk at {KICAD_11_SILK_LINE_MM:g} "
            "mm. kforge holds text to the house's floor with its .kicad_dru "
            "rule; lower this in Board Setup if lines need not meet it"
        )

    if ours is not None and ours >= floor - ROUNDING_MM:
        return None, moved
    return with_text_rule(dru_text, max(floor, holds)), moved


_VERSION = re.compile(r"\(\s*version\s+\d+\s*\)[ \t]*\n?")
_OUR_RULE = re.compile(r'\(\s*rule\s+"' + re.escape(TEXT_RULE_NAME) + '"')


def with_text_rule(dru_text: str, min_mm: float) -> str:
    """The .kicad_dru text with kforge's text rule holding min_mm: replaced
    where it is, else put first, after the version, so a later rule of the
    person's still wins where it matches."""
    rule = text_rule(min_mm)
    found = _OUR_RULE.search(dru_text)
    if found:
        end = _close(dru_text, found.start())
        if dru_text[end : end + 1] == "\n":
            end += 1
        return dru_text[: found.start()] + rule + dru_text[end:]
    version = _VERSION.match(dru_text.lstrip())
    if not version:
        return "(version 1)\n" + rule + dru_text
    head = len(dru_text) - len(dru_text.lstrip()) + version.end()
    before = dru_text[:head]
    if not before.endswith("\n"):
        before += "\n"
    return before + rule + dru_text[head:]


def _close(text: str, start: int) -> int:
    """The index just past the parenthesis that closes the one at start,
    skipping quoted strings."""
    depth = 0
    quoted = False
    i = start
    while i < len(text):
        c = text[i]
        if quoted:
            if c == "\\":
                i += 1
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ForgeError(f"the .kicad_dru's rule {TEXT_RULE_NAME!r} is not closed")
