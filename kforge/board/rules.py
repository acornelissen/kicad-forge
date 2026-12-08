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
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.config import board_config, board_names
from kforge.facts import FabProfile, load_fab_profile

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
    rule: str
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
    written: bool = False


def _stated(pro: Path) -> tuple[dict, dict]:
    """(the whole project file, its design rules table). A board with no
    project file gets one holding only the rules: KiCad fills in everything
    it does not find."""
    if not pro.exists():
        rules: dict = {}
        data = {
            "board": {"design_settings": {"rules": rules}},
            "meta": {"filename": pro.name, "version": 3},
        }
        return data, rules
    try:
        data = json.loads(pro.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ForgeError(f"{pro} is not a KiCad project file: {e}") from e
    if not isinstance(data, dict):
        raise ForgeError(f"{pro} is not a KiCad project file")
    rules = (
        data.setdefault("board", {})
        .setdefault("design_settings", {})
        .setdefault("rules", {})
    )
    return data, rules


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
    data, rules = _stated(pro)
    report = RulesReport(house=profile.name, layers=layers, oz=oz, project=pro)
    for rule, (floor, source) in floors.items():
        stated = rules.get(rule)
        was = stated if isinstance(stated, (int, float)) else None
        change = RuleChange(rule=rule, was=was, floor=floor, source=source.name)
        # A rule the file does not state is KiCad's default, which may
        # already be stricter than the house: writing the floor would
        # loosen it.
        holds = was if was is not None else KICAD_DEFAULTS.get(rule, 0.0)
        if holds < floor - ROUNDING_MM:
            rules[rule] = floor
            report.raised.append(change)
        else:
            report.kept.append(change)
    if write and report.raised:
        # KiCad writes its project files this way, so nothing else in the
        # file changes: a round trip of one it wrote is byte for byte.
        end = "\n" if not pro.exists() or pro.read_text().endswith("\n") else ""
        pro.write_text(json.dumps(data, indent=2, ensure_ascii=False) + end)
        report.written = True
    return report
