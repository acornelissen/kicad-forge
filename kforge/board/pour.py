"""How board sync pours copper, as kforge.toml's [board.pour] sets it.

    [board.pour]
    clearance_mm = 0.1      # to other nets' copper
    min_width_mm = 0.1      # the narrowest strip the fill keeps
    thermal_gap_mm = 0.15   # round a pad joined by spokes
    spoke_mm = 0.2          # each spoke's width
    solid = ["U1", "J2:3"]  # pads joined whole, not by spokes

    [board.pour.nets."+5V"]
    clearance_mm = 0.3      # that net's own, over the ones above

It applies to every zone sync draws, --zone planes and --pours alike.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from kforge import ForgeError
from kforge.config import CONFIG
from kforge.model import Part
from kforge.model.footprint_lib import footprint_node
from kforge.model.from_pcb import footprint_lands
from kforge.model.pads import exposed_pads
from kforge.sexpr import parse_file

TABLE = "pour"
WHERE = f"{CONFIG}: [board.{TABLE}]"

# pcbnew's own defaults are 0.5 mm clearance, thermal gap and spoke, coarse
# for 0.4 mm pitch parts: on dyad.ink's main board they left GND fill joined
# to tracks by necks under 0.1 mm, and thermals with room for one spoke.
DEFAULTS = {
    "clearance_mm": 0.25,
    "min_width_mm": 0.25,
    "thermal_gap_mm": 0.25,
    "spoke_mm": 0.25,
}


@dataclass(frozen=True)
class PourConfig:
    """The [board.pour] table, checked."""

    defaults: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULTS))
    nets: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    solid: tuple[str, ...] = ()  # "U1", its exposed pads, or "U1:41"

    def of(self, net: str) -> dict[str, float]:
        """What a zone on this net is poured with, by its key."""
        return {**self.defaults, **self.nets.get(net, {})}


def pour_config(table: object) -> PourConfig:
    """The [board.pour] table, checked. Every key is optional."""
    if table is None:
        return PourConfig()
    if not isinstance(table, dict):
        raise ForgeError(f"{WHERE} must be a table")
    own = {k: v for k, v in table.items() if k not in ("nets", "solid")}
    defaults = {**DEFAULTS, **_lengths(own, WHERE, more=("nets", "solid"))}
    _spokes_fit(defaults, WHERE)
    per_net = table.get("nets", {})
    if not isinstance(per_net, dict):
        raise ForgeError(
            f"{WHERE}: nets is a table, like [board.{TABLE}.nets.GND] clearance_mm = 0.1"
        )
    nets = {}
    for net, entry in per_net.items():
        where = f'{CONFIG}: [board.{TABLE}.nets."{net}"]'
        if not isinstance(entry, dict):
            raise ForgeError(f"{where} must be a table, like clearance_mm = 0.1")
        nets[net] = _lengths(entry, where)
        _spokes_fit({**defaults, **nets[net]}, where)
    solid = table.get("solid", [])
    if not isinstance(solid, list) or not all(
        isinstance(s, str) and s.strip() for s in solid
    ):
        raise ForgeError(
            f"{WHERE}: solid is a list of parts, for their exposed pads, or "
            'pads, like ["U1", "J2:3"]'
        )
    return PourConfig(defaults, nets, tuple(solid))


def _lengths(table: dict, where: str, more: tuple[str, ...] = ()) -> dict[str, float]:
    unknown = sorted(set(table) - set(DEFAULTS))
    if unknown:
        raise ForgeError(
            f"{where}: no setting {', '.join(unknown)} (settings: "
            f"{', '.join((*DEFAULTS, *more))})"
        )
    out = {}
    for key, value in table.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ForgeError(f"{where}: {key} must be a number, in mm")
        # No clearance of its own leaves a zone to its net class's.
        if value < 0 or (value == 0 and key != "clearance_mm"):
            raise ForgeError(f"{where}: {key} must be more than 0")
        out[key] = float(value)
    return out


def _spokes_fit(settings: Mapping[str, float], where: str) -> None:
    """KiCad fills nothing narrower than the minimum width, so a narrower
    spoke is left out and its pad is joined to nothing."""
    if settings["spoke_mm"] < settings["min_width_mm"]:
        raise ForgeError(
            f"{where}: spoke_mm {settings['spoke_mm']:g} is under min_width_mm "
            f"{settings['min_width_mm']:g}, so KiCad would fill no spoke and leave "
            "its pads unjoined; set both"
        )


def solid_pads(
    names: tuple[str, ...], components: list[dict], pads: dict[str, dict[str, str]]
) -> dict[str, tuple[str, ...]]:
    """The pad numbers of each part that `names` joins whole, as {ref:
    numbers}. A part's name alone means its exposed pads, read from its
    library footprint, since the board may not hold the part yet."""
    by_ref = {c["ref"]: c for c in components}
    out: dict[str, set[str]] = {}
    for name in names:
        ref, _, number = name.partition(":")
        if ref not in by_ref:
            raise ForgeError(
                f"{WHERE}: solid names {ref}, which the netlist does not have; "
                f"settings for one board go under [boards.<name>.{TABLE}]"
            )
        lands = _library_lands(by_ref[ref], pads.get(ref, {}))
        if number:
            if number not in {land.number for land in lands}:
                raise ForgeError(
                    f"{WHERE}: solid names {name}, a pad {ref}'s footprint "
                    "does not have"
                )
            numbers = {number}
        else:
            numbers = {land.number for land in exposed_pads(Part(ref, lands=lands))} - {
                ""
            }
            if not numbers:
                raise ForgeError(
                    f"{WHERE}: solid names {ref}, which has no numbered exposed "
                    f'pad; name the pad itself, as "{ref}:1"'
                )
        out.setdefault(ref, set()).update(numbers)
    return {ref: tuple(sorted(numbers)) for ref, numbers in out.items()}


def _library_lands(component: dict, nets: dict[str, str]):
    name = component["footprint"].partition(":")[2]
    path = Path(component["lib_dir"]) / f"{name}.kicad_mod"
    lands = footprint_lands(footprint_node(parse_file(path), path))
    return tuple(replace(land, net=nets.get(land.number)) for land in lands)
