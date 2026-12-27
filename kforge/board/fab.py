"""A fab package from a board: gerbers, drill, BOM and CPL, for JLCPCB or
PCBWay as the board's kforge.toml names its house (JLCPCB when it names none).

Every plot flag is spelled out here, never read from the board's stored plot
settings: drift there once put drill marks on every layer and silk on 517
pads (field notes, "Fab output and verification"). The gerbers and drill are
the same for both houses. KiCad writes one drill file per via layer pair, so
a board with laser or blind vias gets one per span beside the through-hole
file; the package is refused if a span has none.

JLCPCB's CPL applies each part's measured rotation fact, the correction
JLCPCB needs on top of KiCad's own angle because it places its own EasyEDA
footprint (kforge.model.rotation_match), and its BOM leaves out DNP parts.
Bottom-side parts are written as kicad-jlcpcb-tools writes them; see
cpl_rows.

PCBWay places against the board's own footprints, so its CPL is KiCad's own
placement on both sides with no correction; see pcbway_cpl_rows. Its BOM is
one line per manufacturer part number.

NextPCB's BOM is the same shape under the column names its help centre
requires, with each part's maker from LCSC where the schematic names none
(lcsc_makers), and NextPCB takes it as a spreadsheet: bom.xlsx and cpl.xlsx
are written beside the CSVs. Its CPL is what NextPCB's own KiCad plugin
uploads: KiCad's angle on top, 180 minus it on the bottom; see
nextpcb_cpl_rows.

A board's own kforge.toml table ([boards.<name>], kforge.config.board_config)
can declare it single-layer, which KiCad cannot store, and name the user
layer its flex stiffener is drawn on; both change what is plotted.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.board.package import (
    ARTIFACTS,
    ASSEMBLY,
    MANIFEST,
    MARKER,
    changes,
    record,
    write_manifest,
)
from kforge.config import board_config, board_names
from kforge.facts import (
    load_fab_profile,
    load_nonpolar,
    load_rotations,
    resolve_placement,
)
from kforge.kicad import _run
from kforge.model import Design, library_basename
from kforge.model.from_pcb import load_pcb
from kforge.model.rotation_match import fact_pads
from kforge.source.jlcpcb import Fetch, stock

# Copper layers come from the board; these are the rest JLCPCB needs.
NON_COPPER = (
    "F.Paste", "B.Paste", "F.Silkscreen", "B.Silkscreen", "F.Mask", "B.Mask",
    "Edge.Cuts",
)  # fmt: skip

STIFFENER_NAME = "Stiffener"


# The houses kforge writes a package for, by the name their facts file gives.
VENDORS = ("JLCPCB", "PCBWay", "NextPCB")


@dataclass(frozen=True)
class AssemblySummary:
    """What the factory is asked to assemble, read from the parts that are
    fitted and placed, so an order form can be filled from it."""

    smt_front: int
    smt_back: int
    tht_parts: tuple[str, ...]  # refs of fitted, placed parts with a plated hole
    tht_joints: int  # plated holes on those parts
    # (ref, plated holes) of parts that are not fitted: hand wiring or
    # mechanical, not factory assembly.
    hand_wired: tuple[tuple[str, int], ...]

    def lines(self) -> list[str]:
        if self.tht_parts:
            tht = (
                f"{len(self.tht_parts)} part{'s' * (len(self.tht_parts) != 1)}, "
                f"{self.tht_joints} joint{'s' * (self.tht_joints != 1)} "
                f"({', '.join(self.tht_parts)})"
            )
        else:
            tht = "none to order"
        out = [
            f"SMT parts: {self.smt_front} front, {self.smt_back} back",
            f"through-hole assembly: {tht}",
        ]
        if self.hand_wired:
            holes = sum(n for _, n in self.hand_wired)
            groups = ", ".join(f"{ref} ({n})" for ref, n in self.hand_wired)
            out.append(
                f"plated holes on no fitted part: {holes} in {groups}; "
                "hand-wired or mechanical, not factory assembly"
            )
        return out


def assembly_summary(design: Design) -> AssemblySummary:
    """Count what the factory assembles. A part is assembled when it is in
    the BOM, not DNP, placed (not excluded from the position file) and has
    pads. It is through-hole when any pad is a plated drilled one, the rule
    pcbway_bom_rows uses for Type. Plated holes on any other part are
    listed apart. Vias are not holes here, and unplated (NPTH) holes are
    left out: they carry no joint either way."""
    front = back = joints = 0
    tht: list[str] = []
    hand: list[tuple[str, int]] = []
    for p in sorted(design.parts.values(), key=lambda p: p.ref):
        plated = sum(1 for land in p.lands if land.pad_type == "thru_hole")
        if p.in_bom and not p.dnp and p.lands and not p.exclude_from_pos:
            if plated:
                tht.append(p.ref)
                joints += plated
            elif p.side == "B":
                back += 1
            else:
                front += 1
        elif plated:
            hand.append((p.ref, plated))
    return AssemblySummary(front, back, tuple(tht), joints, tuple(hand))


@dataclass
class FabReport:
    out: Path
    layers: list[str]
    bom_lines: int
    placed: int
    vendor: str = "JLCPCB"
    drills: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what the package lacks
    assembly: AssemblySummary | None = None


def package_vendor(house: str | None) -> str:
    """Whose package to write for a kforge.toml fab house. A house names a
    facts file (jlcpcb, jlcpcb-flex, pcbway); its vendor is the profile's
    name. A board that names no house gets JLCPCB's, as it always has."""
    if not house:
        return "JLCPCB"
    vendor = load_fab_profile(house).name
    if vendor not in VENDORS:
        raise ForgeError(
            f"kforge writes fab packages for {' and '.join(VENDORS)}, not {vendor}"
        )
    return vendor


def fitted(design: Design):
    """Parts JLCPCB buys and places: in the BOM, not DNP, with pads."""
    return [
        p for p in sorted(design.parts.values(), key=lambda p: p.ref)
        if p.in_bom and not p.dnp and p.lands
    ]  # fmt: skip


def bom_rows(design: Design) -> list[dict[str, str]]:
    """JLCPCB's BOM: one line per LCSC part, designators joined."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for p in fitted(design):
        key = (p.value or "", library_basename(p.footprint), p.lcsc or "")
        groups.setdefault(key, []).append(p.ref)
    return [
        {"Comment": v, "Designator": ",".join(refs), "Footprint": fp,
         "JLCPCB Part #": lcsc}
        for (v, fp, lcsc), refs in sorted(groups.items(), key=lambda kv: kv[1][0])
    ]  # fmt: skip


def cpl_rows(design: Design, repo: Path | None) -> list[dict[str, str]]:
    """JLCPCB's CPL for every placed part, rotation corrected. Positions are
    KiCad's own placement in the gerbers' frame, mm and Y up, for both sides:
    JLCPCB reads a bottom part's position as seen from the top.

    A bottom part's angle is 180 minus KiCad's, then the same EasyEDA
    correction as on top, as kicad-jlcpcb-tools writes it (fabrication.py,
    _rotation_for_match, at 1aa06eb): a back-side footprint is the library's
    mirrored about its own Y axis. Its EasyEDA origin goes through that same
    reflection, (dx, dy) landing at (dx cos t + dy sin t, dx sin t - dy cos t)
    from KiCad's placement; KiCad 10.0.3 puts every pad of four back-side
    parts at 0, 90 and 180 degrees exactly there (ICARUS Rev A.2, 2026-10-06).
    No JLCPCB order has confirmed the bottom angle yet: check it in the
    assembly preview."""
    rotations = load_rotations(repo)
    nonpolar = load_nonpolar()
    rows = []
    refused: dict[str, list[str]] = {}
    for p in fitted(design):
        if p.exclude_from_pos:
            continue
        # JLCPCB places its EasyEDA footprint's origin at Mid X/Y. A fact
        # records where that origin sits in our footprint (Y-up); a listed
        # non-polar chip has both origins at the body centre.
        fact = rotations.on(p.lcsc, p.footprint)
        placed = resolve_placement(p.footprint, fact, nonpolar, fact_pads(p))
        if placed.status != "ok":
            if placed.status == "elsewhere" and fact is not None:
                said = f"{p.ref} (measured on {fact.footprint})"
            elif placed.status == "incompatible" and fact is not None:
                said = f"{p.ref} ({p.lcsc} on {p.footprint}: {fact.incompatible})"
            else:
                said = p.ref
            refused.setdefault(placed.status, []).append(said)
            continue
        correction = placed.rotation
        dx, dy = placed.origin
        angle = p.rotation_deg or 0.0
        t = math.radians(angle)
        if p.side == "B":
            mid_x = p.x_mm + dx * math.cos(t) + dy * math.sin(t)
            mid_y = -p.y_mm + dx * math.sin(t) - dy * math.cos(t)
            rotation = (180 - angle + correction) % 360
        else:
            mid_x = p.x_mm + dx * math.cos(t) - dy * math.sin(t)
            mid_y = -p.y_mm + dx * math.sin(t) + dy * math.cos(t)
            rotation = (angle + correction) % 360
        rows.append(
            {
                "Designator": p.ref,
                "Mid X": f"{mid_x:.4f}",
                "Mid Y": f"{mid_y:.4f}",
                "Layer": "Bottom" if p.side == "B" else "Top",
                "Rotation": f"{rotation:g}",
            }
        )
    if "incompatible" in refused:
        raise ForgeError(
            "parts that do not fit their footprints at any angle, as their "
            f"rotation facts record: {'; '.join(refused['incompatible'])}. Put "
            "each on a footprint drawn for it"
        )
    if "missing" in refused:
        raise ForgeError(
            f"no measured rotation for {refused['missing']}: "
            "kforge facts verify-rotation REF --record"
        )
    if "no_origin" in refused:
        raise ForgeError(
            f"no measured origin for {refused['no_origin']}: kforge facts "
            "verify-rotation REF --record"
        )
    if "redrawn" in refused:
        raise ForgeError(
            f"rotation facts for {refused['redrawn']} were measured on a "
            "footprint of the same name drawn differently: its pads sit "
            "elsewhere. Measure this one: kforge facts verify-rotation REF "
            "--record"
        )
    if "elsewhere" in refused:
        raise ForgeError(
            f"rotation facts for another footprint: {', '.join(refused['elsewhere'])}; "
            "a fact holds only on the footprint it was measured on, so "
            "re-measure on this one: kforge facts verify-rotation REF --record"
        )
    if "unknown_land" in refused:
        raise ForgeError(
            f"the rotation facts for {refused['unknown_land']} do not say which "
            "footprint they were measured on: kforge facts verify-rotation REF "
            "--record"
        )
    return rows


def _by_mpn(design: Design, vendor: str) -> list[tuple[str, list]]:
    """Fitted parts grouped by manufacturer part number, for a house that
    buys by it. A part without one is refused, and so is one MPN carrying
    two values or packages - that is a value and a part number drifting
    apart."""
    placed = fitted(design)
    no_mpn = [p.ref for p in placed if not p.mpn]
    if no_mpn:
        raise ForgeError(f"no MPN for {no_mpn}: {vendor} buys by part number")
    groups: dict[str, list] = {}
    for p in placed:
        groups.setdefault(p.mpn, []).append(p)
    out = sorted(groups.items(), key=lambda kv: kv[1][0].ref)
    for mpn, parts in out:
        drifted = sorted(
            {(p.value or "", library_basename(p.footprint), p.lcsc or "")
             for p in parts}
        )  # fmt: skip
        if len(drifted) > 1:
            raise ForgeError(
                f"{mpn} is fitted as {drifted} on {[p.ref for p in parts]}: "
                "one part number, one value, one package"
            )
    return out


def pcbway_bom_rows(design: Design) -> list[dict[str, str]]:
    """PCBWay's BOM: one line per manufacturer part number (_by_mpn),
    designators joined, DNP and out-of-BOM parts left out. An LCSC number,
    where the part has one, goes in as the supplier's code. Type is THT when
    any pad is drilled: KiCad's own smd/through_hole attribute is wrong on
    imported footprints often enough not to be the authority. The columns
    cover those PCBWay asks a turnkey BOM for
    (pcbway.com/assembly-file-requirements.html, read 2026-10-04)."""
    rows = []
    for mpn, parts in _by_mpn(design, "PCBWay"):
        first = parts[0]
        package = library_basename(first.footprint)
        tht = any(land.pad_type == "thru_hole" for p in parts for land in p.lands)
        rows.append(
            {
                "Item": str(len(rows) + 1),
                "Designator": ",".join(p.ref for p in parts),
                "Qty": str(len(parts)),
                "Manufacturer": first.manufacturer or "",
                "Manufacturer Part Number": mpn,
                "Description/Value": first.value or "",
                "Package": package,
                "Type": "THT" if tht else "SMD",
                "Supplier": "LCSC" if first.lcsc else "",
                "Supplier Part Number": first.lcsc or "",
            }
        )
    return rows


def pcbway_cpl_rows(design: Design) -> list[dict[str, str]]:
    """PCBWay's centroid file for every placed part, front and back.

    PCBWay places against the board's own footprints, so nothing from the
    rotation facts applies: those correct KiCad's angle to EasyEDA's library,
    which only JLCPCB uses. Each row is the footprint's anchor in the
    gerbers' frame (mm, absolute, Y up) and its angle exactly as the board
    file stores it, normalised to 0-360.

    That is the convention `kicad-cli pcb export pos --side both` writes, and
    for bottom-side parts too: measured on KiCad 10.0.3, its Rot for a
    B.Cu footprint is the board file's own angle (as seen from the top, not
    mirrored or negated), and its PosX is not negated (that is the opt-in
    --bottom-negate-x). tests/test_board_fab.py holds the two to each other.
    PCBWay's own KiCad plugin (pcbway/PCBWay-Plug-in-for-Kicad, read
    2026-10-04) writes the same angle, unchanged on both sides.
    """
    rows, nowhere = [], []
    for p in fitted(design):
        if p.exclude_from_pos:
            continue
        if p.side not in ("F", "B"):
            nowhere.append(p.ref)
            continue
        rows.append(
            {
                "Designator": p.ref,
                "Mid X": f"{p.x_mm:.4f}",
                "Mid Y": f"{-p.y_mm:.4f}",
                "Layer": "Top" if p.side == "F" else "Bottom",
                "Rotation": f"{(p.rotation_deg or 0.0) % 360:g}",
            }
        )
    if nowhere:
        raise ForgeError(f"{nowhere} sit on neither F.Cu nor B.Cu")
    return rows


def _same_mpn(a: str, b: str) -> bool:
    """LCSC writes some makers' part numbers without their dashes: Molex
    104031-0811 is 1040310811 there."""
    return re.sub(r"[\s-]", "", a).upper() == re.sub(r"[\s-]", "", b).upper()


_LOOKUPS = 8  # LCSC queries at once, as SRC-LIVE makes them


def lcsc_makers(
    design: Design, vendor: str, fetch: Fetch | None = None
) -> tuple[dict[str, str], list[str]]:
    """The maker of each fitted MPN whose parts name none, from LCSC's
    catalogue, and why any is still unknown.

    LCSC's maker is taken only when LCSC's own part number for the part's
    LCSC code is the part's MPN (_same_mpn): a code and an MPN that name
    different parts would put one maker's name on another's part, so that
    is reported, not guessed. A lookup that fails raises, as SRC-LIVE's do.
    """
    need = [(mpn, parts) for mpn, parts in _by_mpn(design, vendor)
            if not parts[0].manufacturer]  # fmt: skip
    unknown = [
        f"{mpn} ({','.join(p.ref for p in parts)}): no Manufacturer field "
        "and no LCSC number to look one up by"
        for mpn, parts in need
        if not parts[0].lcsc
    ]
    lookups = [(mpn, parts) for mpn, parts in need if parts[0].lcsc]
    if not lookups:
        return {}, unknown
    with ThreadPoolExecutor(max_workers=min(_LOOKUPS, len(lookups))) as pool:
        found = list(pool.map(lambda m: stock(m[1][0].lcsc, fetch=fetch), lookups))
    makers = {}
    for (mpn, parts), s in zip(lookups, found):
        lcsc = parts[0].lcsc
        if s is None:
            unknown.append(f"{mpn}: LCSC {lcsc} is not in JLCPCB's catalogue")
        elif not _same_mpn(s.model, mpn):
            unknown.append(f"{mpn}: LCSC {lcsc} is {s.model!r}, not this part")
        elif not s.brand:
            unknown.append(f"{mpn}: LCSC {lcsc} names no maker")
        else:
            makers[mpn] = s.brand
    return makers, unknown


def nextpcb_bom_rows(
    design: Design, makers: dict[str, str] | None = None
) -> list[dict[str, str]]:
    """NextPCB's BOM. Its help centre: the BOM "must include the Manufacturer
    Part Number, Designator and Quantity"; parts it should not buy or solder
    are removed. One line per MPN (_by_mpn), DNP and out-of-BOM parts left
    out; the other columns are the ones NextPCB's own KiCad plugin writes
    (Huaqiu-Electronics/kicad-nextpcb-plugin). A part's Manufacturer field
    names its maker, else `makers` (lcsc_makers) does."""
    makers = makers or {}
    return [
        {
            "Designator": ",".join(p.ref for p in parts),
            "Quantity": str(len(parts)),
            "Manufacturer Part Number": mpn,
            "Manufacturer": parts[0].manufacturer or makers.get(mpn, ""),
            "Package/Footprint": library_basename(parts[0].footprint),
            "Description": parts[0].value or "",
        }
        for mpn, parts in _by_mpn(design, "NextPCB")
    ]


def nextpcb_cpl_rows(design: Design) -> list[dict[str, str]]:
    """NextPCB's centroid file, front and back, as its own KiCad plugin
    writes it: the same columns, the footprint's anchor in the gerbers'
    frame (mm, Y up), KiCad's angle on top and 180 minus it on the bottom,
    with no rotation correction (the plugin's correction table is empty).

    NextPCB publishes no convention of its own: its help centre says the
    rotation "should be used as a reference only" and asks for the
    coordinate to "center on the part origin if possible". The plugin puts
    a through-hole part at its bounding-box centre instead; kforge keeps the
    origin, as the help centre asks, for every part. Unverified by a
    NextPCB order (decided 2026-10-04).
    """
    rows, nowhere = [], []
    for p in fitted(design):
        if p.exclude_from_pos:
            continue
        if p.side not in ("F", "B"):
            nowhere.append(p.ref)
            continue
        angle = p.rotation_deg or 0.0
        if p.side == "B":
            angle = 180.0 - angle
        rows.append(
            {
                "Designator": p.ref,
                "Val": p.value or "",
                "Package": library_basename(p.footprint),
                "Mid X": f"{p.x_mm:.4f}",
                "Mid Y": f"{-p.y_mm:.4f}",
                "Rotation": f"{angle % 360:g}",
                "Layer": "top" if p.side == "F" else "bottom",
            }
        )
    if nowhere:
        raise ForgeError(f"{nowhere} sit on neither F.Cu nor B.Cu")
    return rows


def drill_spans(plots: Path) -> dict[str, tuple[int, int]]:
    """Each plated drill file kicad-cli wrote, by name, with the copper layer
    span its X2 FileFunction header names (1 is the top)."""
    out = {}
    for f in plots.glob("*.drl"):
        for line in f.read_text().splitlines()[:20]:
            if "TF.FileFunction,Plated," in line:
                a, b = line.split("TF.FileFunction,Plated,", 1)[1].split(",")[:2]
                out[f.name] = (int(a), int(b))
    return out


def check_drill_spans(design: Design, plots: Path) -> list[str]:
    """Refuse a package with a via span no drill file covers. A laser via
    left out of the drill set is copper with no hole, and nothing downstream
    of the zip notices."""
    index = {name: i + 1 for i, name in enumerate(design.stackup.copper_layers)}
    spans = drill_spans(plots)
    missing = sorted(
        {
            f"{v.top_layer}-{v.bottom_layer}"
            for v in design.vias
            if v.kind != "through"
            and (index.get(v.top_layer), index.get(v.bottom_layer))
            not in spans.values()
        }
    )
    if missing:
        raise ForgeError(
            f"no drill file for the via span(s) {missing}; kicad-cli wrote "
            f"{sorted(spans)}"
        )
    return sorted(spans)


def plot_layers(design: Design, cfg: dict) -> list[str]:
    """The layers to plot, from the board and its kforge.toml settings.

    KiCad keeps F.Cu and B.Cu on every board, so a single-layer board says
    so (layers = 1) and plots only its front. A flex board's stiffener goes
    on a user layer of its own (stiffener_layer), plotted with the rest.
    silkscreen names the sides that carry ink (default both).
    """
    copper = list(design.stackup.copper_layers)
    if not copper:
        raise ForgeError(f"{design.source.name}: no copper layers in its layer table")
    declared = cfg.get("layers")
    non_copper = list(NON_COPPER)
    if declared == 1:
        copper = copper[:1]
        non_copper = [n for n in non_copper if not n.startswith("B.")]
    elif declared and declared != len(copper):
        raise ForgeError(
            f"kforge.toml declares {declared} copper layers; the board has {len(copper)}"
        )
    silk = cfg.get("silkscreen")
    if silk is not None:
        # the sides that carry ink, e.g. ["B"] for a board whose front is a
        # display face: no top silkscreen is plotted, so none is ordered
        bad = [s for s in silk if s not in ("F", "B")]
        if bad:
            raise ForgeError(
                f'kforge.toml silkscreen sides must be "F" or "B", not {bad}'
            )
        non_copper = [
            n for n in non_copper if not n.endswith(".Silkscreen") or n[0] in silk
        ]
    stiffener = cfg.get("stiffener_layer")
    return [*copper, *non_copper, *([stiffener] if stiffener else [])]


def stiffener_spec(cfg: dict) -> dict | None:
    """kforge.toml's stiffener side, material and thickness, when all three
    are declared and the side is one the job file can name; FAB-FLEX fails
    a board that leaves any out."""
    keys = ("stiffener_side", "stiffener_material", "stiffener_thickness_mm")
    spec = {k: cfg.get(k) for k in keys}
    mm = spec["stiffener_thickness_mm"]
    if (
        spec["stiffener_side"] not in ("F", "B")
        or not isinstance(spec["stiffener_material"], str)
        or isinstance(mm, bool)
        or not isinstance(mm, (int, float))
    ):
        return None
    return spec


def job_as_plotted(
    job: dict,
    renamed: dict[str, str],
    layers: int,
    flex: bool = False,
    stiffener: dict | None = None,
) -> dict:
    """kicad-cli's gerber job file, corrected to the package kforge wrote:
    the copper layer count it plotted and the names it gave the files.

    MaterialStackup is KiCad's board stackup, which on a flex board or a
    rigid board declared single-layer is still KiCad's default two-copper
    FR4 stack. kforge holds no polyimide or coverlay
    figures to describe a flex build with, so the stackup is left out
    whenever it cannot be true: the process is flex, or it stacks a
    different number of copper layers than were plotted. The job file
    format makes it optional, and no stackup is better than a wrong one.

    `stiffener` is what kforge.toml says the stiffener is (stiffener_side,
    stiffener_material, stiffener_thickness_mm). The drawing says only where
    it goes, so the stiffener file's entry gains a Stiffener object with its
    side (Top or Bot), material and thickness: the job file format has no
    attribute for any of them, and a reader ignores a name it does not know."""
    job = json.loads(json.dumps(job))
    job["GeneralSpecs"]["LayerNumber"] = layers
    for f in job.get("FilesAttributes", []):
        f["Path"] = renamed.get(f["Path"], f["Path"])
        if f["Path"].removesuffix(".gbr").endswith(f"-{STIFFENER_NAME}"):
            f["FileFunction"] = f"Other,{STIFFENER_NAME}"
            if stiffener:
                f[STIFFENER_NAME] = {
                    "Side": {"F": "Top", "B": "Bot"}[stiffener["stiffener_side"]],
                    "Material": stiffener["stiffener_material"],
                    "Thickness": float(stiffener["stiffener_thickness_mm"]),
                }
    stack = job.get("MaterialStackup")
    if stack is not None:
        copper = sum(1 for m in stack if m.get("Type") == "Copper")
        if flex or copper != layers:
            del job["MaterialStackup"]
    return job


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def checked_rows(name: str, rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """The rows, unchanged, once none of them holds a cell a spreadsheet
    would run. A cell starting with = + - or @ is a formula to Excel and its
    kin, and a part's Value comes from the board file. The usual cure is a
    quote in front of the cell, but a fab house's own reader gets that file
    too, so the part is refused instead and the file left as it would be."""
    for row in rows:
        for column, cell in row.items():
            text = str(cell)
            if text[:1] in ("=", "+", "-", "@") and not _is_number(text):
                which = row.get("Designator") or "a row with no designator"
                raise ForgeError(
                    f"{name}: {which} has {column} {text!r}, which a spreadsheet "
                    "would run as a formula. Change the field on the board so "
                    "it does not start with = + - or @"
                )
    return rows


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


# Columns a spreadsheet holds as numbers; everything else is text.
_NUMBERS = {"Quantity": int, "Mid X": float, "Mid Y": float, "Rotation": float}


def _write_xlsx(path: Path, rows: list[dict[str, str]], sheet: str) -> None:
    """The rows as one sheet. Text cells are set as text: openpyxl reads a
    string starting with '=' as a formula, and a value or description off
    the schematic must never become one in the fab's spreadsheet."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for col, name in enumerate(rows[0], start=1):
        ws.cell(row=1, column=col).value = name
    for r, row in enumerate(rows, start=2):
        for col, (name, value) in enumerate(row.items(), start=1):
            cell = ws.cell(row=r, column=col)
            if name in _NUMBERS and value != "":
                cell.value = _NUMBERS[name](value)
            else:
                cell.value = value
                cell.data_type = "s"
    wb.save(path)


def unplaced_notes(design) -> list[str]:
    """One line for each fitted part in the BOM that the placement file
    leaves out. PCB-CPL refuses these; board fab can be run without the
    gates, so it says so itself."""
    return [
        f"{ref} is in the BOM but excluded from the placement file: it will "
        "be bought and not placed"
        for ref, p in sorted(design.parts.items())
        if p.in_bom and not p.dnp and p.exclude_from_pos
    ]


def stiffener_plot(plots: Path, layer: str) -> Path:
    """The one file kicad-cli plotted for the stiffener layer. It plots
    nothing for a layer the board does not have, and says nothing."""
    found = sorted(plots.glob(f"*-{layer.replace('.', '_')}.*"))
    if len(found) != 1:
        raise ForgeError(
            f"{layer}, the stiffener layer kforge.toml names, "
            + (
                "did not plot: the board has no such layer"
                if not found
                else f"plotted as {len(found)} files, where one was expected: "
                + ", ".join(p.name for p in found)
            )
        )
    return found[0]


def _replace(out: Path, staged: Path, pcb: Path, before: dict) -> None:
    """Move a whole package from `staged` into `out`, in place of the one
    there. Only `board fab`'s own files are touched: anything else kept in
    `out` stays. The record goes first and comes back last, so a run cut
    off in between leaves a package with no record, which FAB-PACKAGE
    refuses, never one whose record vouches for files it did not list."""
    out.mkdir(parents=True, exist_ok=True)
    (out / MANIFEST).unlink(missing_ok=True)
    written = []
    for name in ARTIFACTS:
        if (staged / name).is_file():
            os.replace(staged / name, out / name)
            written.append(out / name)
        else:
            # Never leave a previous run's file to be uploaded with this one.
            (out / name).unlink(missing_ok=True)
    # What this package was written from, so that a later change to the
    # board is seen (FAB-PACKAGE, kforge next).
    write_manifest(out, pcb, written, before=before)


def export_fab(
    pcb: Path,
    out: Path,
    repo: Path | None = None,
    house: str | None = None,
    fetch: Fetch | None = None,
) -> FabReport:
    """Write gerbers.zip, bom.csv and cpl.csv into `out`, for the house
    named by `house` or else the board's kforge.toml fab. The BOM and CPL are
    checked before anything is plotted, so a refused part leaves no half-made
    package behind. A board with nothing to assemble, such as a flex tail,
    gets no BOM or CPL. A NextPCB package also gets them as spreadsheets,
    and looks up on LCSC the maker of any part whose schematic names none
    (`fetch` is the lookup's test seam).

    Every file of a package comes from one state of the board. The BOM and
    CPL are read from the board before kicad-cli plots it, so a save in
    between would pair them with gerbers of another state; the board and
    everything else the package depends on (kforge.board.package.record) is
    digested before and after, and a run that saw them change is refused.
    The package is written into a staging folder beside `out` and moved in
    only once it is whole, so a refused or failed run leaves the last
    package as it was."""
    pcb = Path(pcb).resolve()
    # Before anything reads the board: the record must describe what the
    # package is made from, and no earlier state of it.
    before = record(repo, pcb, house)
    design = load_pcb(pcb)
    cfg = board_config(repo, board_names(repo, pcb)) if repo else {}
    vendor = package_vendor(house or cfg.get("fab"))
    notes: list[str] = []
    if vendor == "PCBWay":
        bom, cpl = pcbway_bom_rows(design), pcbway_cpl_rows(design)
    elif vendor == "NextPCB":
        makers, unknown = lcsc_makers(design, vendor, fetch)
        bom, cpl = nextpcb_bom_rows(design, makers), nextpcb_cpl_rows(design)
        notes = [f"no Manufacturer for {u}" for u in unknown]
    else:
        bom, cpl = bom_rows(design), cpl_rows(design, repo)
        unsourced = [r["Designator"] for r in bom if not r["JLCPCB Part #"]]
        if unsourced:
            raise ForgeError(f"no LCSC number for {unsourced}")
    checked_rows("bom.csv", bom)
    checked_rows("cpl.csv", cpl)
    notes += unplaced_notes(design)
    assembly = assembly_summary(design)
    layers = plot_layers(design, cfg)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Beside `out`, so that moving a file in is a rename on one filesystem.
    with (
        tempfile.TemporaryDirectory() as td,
        tempfile.TemporaryDirectory(
            dir=out.resolve().parent, prefix=f".{out.name}.kforge-"
        ) as sd,
    ):
        plots, staged = Path(td), Path(sd)
        _run(
            [
                "pcb", "export", "gerbers", "--layers", ",".join(layers),
                "--subtract-soldermask", "--precision", "6", "--no-netlist",
                "-o", str(plots) + "/", str(pcb),
            ]
        )  # fmt: skip
        _run(
            [
                "pcb", "export", "drill", "--format", "excellon",
                "--drill-origin", "absolute", "--excellon-units", "mm",
                "--excellon-zeros-format", "decimal", "--excellon-oval-format",
                "alternate", "--excellon-separate-th", "-o", str(plots) + "/",
                str(pcb),
            ]
        )  # fmt: skip
        drills = check_drill_spans(design, plots)
        renamed = {}
        stiffener = cfg.get("stiffener_layer")
        if stiffener:
            # kicad-cli names a user layer's plot by the layer (User_3); the
            # fab reads the file name, so say what it is.
            plot = stiffener_plot(plots, stiffener)
            new = plot.with_name(f"{pcb.stem}-{STIFFENER_NAME}.gbr")
            plot.rename(new)
            renamed[plot.name] = new.name
        copper = sum(1 for name in layers if name.endswith(".Cu"))
        fab_house = house or cfg.get("fab")
        flex = bool(fab_house) and load_fab_profile(fab_house).flex
        spec = stiffener_spec(cfg)
        for job_file in plots.glob("*.gbrjob"):
            job = json.loads(job_file.read_text())
            plotted = job_as_plotted(job, renamed, copper, flex, spec)
            job_file.write_text(json.dumps(plotted, indent=2) + "\n")
        files = sorted(f for f in plots.iterdir() if f.is_file())
        with zipfile.ZipFile(staged / MARKER, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(f, f.name)
        for name, rows in (("bom", bom), ("cpl", cpl)):
            if rows:
                _write_csv(staged / f"{name}.csv", rows)
            if rows and vendor == "NextPCB":
                _write_xlsx(staged / f"{name}.xlsx", rows, name.upper())
        (staged / ASSEMBLY).write_text(
            "# Assembly\n\n" + "".join(f"- {line}\n" for line in assembly.lines())
        )
        moved = changes(before, record(repo, pcb, house), pcb.name)
        if moved:
            raise ForgeError(
                f"{', '.join(moved)} changed while the package was being "
                f"written, so its files would not all come from one state of "
                f"the board; {out} was left as it was. Run kforge board fab "
                "again"
            )
        _replace(out, staged, pcb, before)
    return FabReport(
        out=out, layers=layers, bom_lines=len(bom), placed=len(cpl),
        vendor=vendor, drills=drills, notes=notes, assembly=assembly,
    )  # fmt: skip
