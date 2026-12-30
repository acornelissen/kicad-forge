"""Quarantine for KiCad process-coupled code.

This is the ONLY package allowed to import pcbnew (enforced by
tests/test_dependency_rule.py). pcbnew itself is imported only by
_swig39.py, which runs under KiCad's bundled Python 3.9. This module is the
pure side of that contract: it turns a netlist, an outline and a placement
file into a plain JSON plan, runs _swig39.py on it, and reads a JSON report
back. The plan is data only, so a KiCad 11 IPC implementation can take the
same plan.

The first operation is sync: the headless form of KiCad's "Update PCB from
Schematic". A part already on the board keeps its position unless a
placement names it.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import functools
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kforge import ForgeError
from kforge.board.dxf import read_dxf
from kforge.board.pour import WHERE as POUR
from kforge.board.pour import PourConfig, solid_pads
from kforge.board.project import keep_frame, kept_frame
from kforge.config import env
from kforge.kicad import library_dir, refill_zones
from kforge.model import ZoneOutline
from kforge.sch.netlist import load_netlist_file

if TYPE_CHECKING:
    from kforge.board.connection_width import Found

BUNDLED_PYTHON = "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/3.9/bin/python3"
BUNDLED_FOOTPRINTS = "/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints"
_SWIG39 = Path(__file__).with_name("_swig39.py")

# A new board's drawing frame sits on KiCad's page with the outline's
# top-left corner this far right of and below KiCad's origin.
PAGE_MARGIN_MM = 20.0

# (x_mm, y_mm, rotation_deg, side "F" or "B"), in the DXF's frame.
Placement = tuple[float, float, float, str]


@dataclass
class RouteReport:
    tracks: int
    vias: int
    log: str  # Freerouting's own summary lines
    # Pads on a net within the edge clearance, which the router cannot
    # reach (router.pads_inside_edge), as "REF:NUMBER".
    inside_edge: list[str] = field(default_factory=list)
    # Named nets with nothing unconnected, so left as they were (route
    # with nets); when every named net is, the router did not run.
    complete: list[str] = field(default_factory=list)
    ran: bool = True
    # Pads the router left open that route closed with a straight stub
    # (_close_open_pads), and those it could not, as "REF:NUMBER".
    closed: list[str] = field(default_factory=list)
    still_open: list[str] = field(default_factory=list)


@dataclass
class StitchReport:
    vias: int
    tracks: int
    unplaced: list[str]  # targets no clear spot was found for
    # stitch only: the exposed pads ("REF:PAD") that got a via at their centre.
    in_exposed_pads: list[str] = field(default_factory=list)
    # clean only: vias DRC called dangling that were left in, as "x, y" in
    # mm, because taking each out left more of the board unconnected.
    kept: list[str] = field(default_factory=list)


@dataclass
class SyncReport:
    added: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    placed: list[str] = field(default_factory=list)
    # New parts with no placement, put in rows below the outline.
    parked: list[str] = field(default_factory=list)


# Where to look for a Python that has pcbnew when none is named and there is
# no macOS bundle: on Linux KiCad installs pcbnew into the system Python.
_PYTHONS = ("/usr/bin/python3", "python3")


@functools.lru_cache(maxsize=1)
def _python_with_pcbnew() -> str | None:
    """The first of _PYTHONS that can import pcbnew. Asked once a run: it
    means starting each candidate. Run in an empty folder, since `python -c`
    looks for modules in the working folder first and that may be a board
    repo."""
    for candidate in _PYTHONS:
        exe = shutil.which(candidate)
        if not exe:
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="kforge-python-") as empty:
                r = subprocess.run(
                    [exe, "-c", "import pcbnew"],
                    capture_output=True,
                    check=False,
                    timeout=60,
                    cwd=empty,
                )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0:
            return exe
    return None


def kicad_python() -> str:
    """The Python that has pcbnew: the one named, the macOS bundle's own, or
    a system Python that can import it."""
    exe = env("KICAD_PYTHON") or os.environ.get("KICAD_PY")
    if not exe and os.path.exists(BUNDLED_PYTHON):
        exe = BUNDLED_PYTHON
    exe = exe or _python_with_pcbnew()
    if not exe:
        raise ForgeError(
            "no Python with KiCad's pcbnew found; set KFORGE_KICAD_PYTHON to "
            "the one KiCad installs it into"
        )
    return exe


# ---------------------------------------------------------------- libraries

_LIB = re.compile(
    r'\(lib\s+\(name\s+"?([^")\s]+)"?\)\s*\(type\s+"?[^")\s]+"?\)\s*\(uri\s+"([^"]+)"\)'
)


def footprint_libraries(pcb: Path) -> dict[str, str]:
    """Nickname to .pretty directory: every library in KiCad's stock
    footprint directory, overridden by the fp-lib-table beside the board."""
    stock = str(library_dir("footprints") or BUNDLED_FOOTPRINTS)
    libs: dict[str, str] = {}
    if os.path.isdir(stock):
        for d in sorted(os.listdir(stock)):
            if d.endswith(".pretty"):
                libs[d[: -len(".pretty")]] = os.path.join(stock, d)
    here = Path(pcb).resolve().parent
    table = here / "fp-lib-table"
    if table.exists():
        for name, uri in _LIB.findall(table.read_text()):
            uri = uri.replace("${KIPRJMOD}", str(here))
            uri = re.sub(r"\$\{KICAD\d*_FOOTPRINT_DIR\}", stock, uri)
            libs[name] = os.path.normpath(uri)
    return libs


# ---------------------------------------------------------------- plan


def _extent(e) -> tuple[list[float], list[float]]:
    if e.kind == "line":
        return [e.x1, e.x2], [e.y1, e.y2]
    return [e.cx - e.r, e.cx + e.r], [e.cy - e.r, e.cy + e.r]


def _box(ents) -> list[float]:
    xs = [x for e in ents for x in _extent(e)[0]]
    ys = [y for e in ents for y in _extent(e)[1]]
    return [min(xs), min(ys), max(xs), max(ys)]


def _ends(e) -> list[tuple[float, float]]:
    """A line's or arc's two endpoints, rounded to 1 um; a circle has none."""
    if e.kind == "line":
        pts = [(e.x1, e.y1), (e.x2, e.y2)]
    elif e.kind == "arc":
        pts = [
            (
                e.cx + e.r * math.cos(math.radians(a)),
                e.cy + e.r * math.sin(math.radians(a)),
            )
            for a in (e.start_deg, e.end_deg)
        ]
    else:
        return []
    return [(round(x, 3), round(y, 3)) for x, y in pts]


def _loops(ents, where: str) -> list[list]:
    """Group a layer's entities into closed loops: entities joined end to
    end. Two loops that only touch (one standing on another's side) stay two.
    Raises ForgeError on a loop with a free end."""
    groups: list[list] = []
    by_end: dict[tuple[float, float], int] = {}
    for e in ents:
        hits = sorted({by_end[p] for p in _ends(e) if p in by_end})
        if not hits:
            groups.append([e])
            gid = len(groups) - 1
        else:
            gid = hits[0]
            groups[gid].append(e)
            for other in hits[1:]:
                groups[gid] += groups[other]
                groups[other] = []
                for p, g in by_end.items():
                    if g == other:
                        by_end[p] = gid
        for p in _ends(e):
            by_end[p] = gid
    loops = [g for g in groups if g]
    for g in loops:
        count: dict[tuple[float, float], int] = {}
        for e in g:
            for p in _ends(e):
                count[p] = count.get(p, 0) + 1
        if any(n % 2 for n in count.values()):
            raise ForgeError(f"{where}: a loop is not closed")
    return loops


def _entity_points(e, step_deg: float = 5.0) -> list[tuple[float, float]]:
    """A line's two ends, or an arc sampled every few degrees, start to end."""
    if e.kind == "line":
        return [(e.x1, e.y1), (e.x2, e.y2)]
    a0, a1 = e.start_deg, e.end_deg
    if a1 <= a0:
        a1 += 360.0
    n = max(2, math.ceil((a1 - a0) / step_deg))
    return [
        (
            e.cx + e.r * math.cos(math.radians(a0 + (a1 - a0) * k / n)),
            e.cy + e.r * math.sin(math.radians(a0 + (a1 - a0) * k / n)),
        )
        for k in range(n + 1)
    ]


def _loop_points(loop) -> list[tuple[float, float]]:
    """A closed loop of entities as the polygon it draws, in order: lines
    joined end to end, arcs and circles sampled. A keep-out used to be the
    loop's bounding box, which made an L block its whole square and a round
    keep-out over an LED field block the board."""
    if len(loop) == 1 and loop[0].kind == "circle":
        e = loop[0]
        return [
            (e.cx + e.r * math.cos(2 * math.pi * k / 72),
             e.cy + e.r * math.sin(2 * math.pi * k / 72))
            for k in range(72)
        ]  # fmt: skip

    def key(p):
        return (round(p[0], 3), round(p[1], 3))

    left = [_entity_points(e) for e in loop]
    pts = left.pop(0)
    while left:
        end = key(pts[-1])
        for i, run in enumerate(left):
            if key(run[0]) == end:
                pts += run[1:]
            elif key(run[-1]) == end:
                pts += run[::-1][1:]
            else:
                continue
            left.pop(i)
            break
        else:
            raise ForgeError("a keep-out loop does not join end to end")
    if key(pts[-1]) == key(pts[0]):
        pts.pop()
    return pts


def _outline_plan(outline: Path, layer_map: dict[str, str]) -> tuple[list[dict], float]:
    ents = read_dxf(outline)
    edge = [e for e in ents if layer_map.get(e.layer) == "Edge.Cuts"]
    if not edge:
        raise ForgeError(f"{outline.name}: no entity on a layer mapped to Edge.Cuts")
    ys = [y for e in ents if e.layer in layer_map for y in _extent(e)[1]]
    shapes = [
        {**e.__dict__, "target": layer_map[e.layer]}
        for e in ents
        if e.layer in layer_map
    ]
    return shapes, max(ys)


def sync(
    netlist: Path,
    pcb: Path,
    *,
    outline: Path | None = None,
    layer_map: dict[str, str] | None = None,
    placements: dict[str, Placement] | None = None,
    copper_layers: int | None = None,
    thickness_mm: float | None = None,
    refresh: bool = False,
    zones: dict[str, str] | None = None,
    keepouts: list[str] | None = None,
    power_layers: list[str] | None = None,
    parts_keepouts: list[str] | None = None,
    pours: list[dict] | None = None,
    no_model: list[str] | None = None,
    pour: PourConfig | None = None,
) -> SyncReport:
    """Make pcb match netlist: add, replace and remove footprints, set every
    pad's net, redraw the mapped outline layers, and apply placements.

    Placements are in the outline drawing's own frame (mm, y up, the DXF's
    origin at its bottom-left); without an outline, KiCad's own frame with y up.
    copper_layers and thickness_mm apply only when the board is created.
    refresh reloads every footprint from its library, keeping its place, so a
    library fix reaches the board without rebuilding it (which would lose
    what only the board file holds, such as the stackup).
    zones maps a net to the copper layer it pours over the whole outline, as
    a filled plane; keepouts names DXF layers whose extent becomes a
    no-copper rule area on every copper layer. parts_keepouts names DXF
    layers whose every closed loop becomes a rule area that refuses
    footprints and allows copper, such as the corridor an FPC lies in over
    the component side. pours draws a net's copper over an outline of its
    own, given as points in the outline drawing's frame ({"net", "layers",
    "outline"}): above the planes, pads joined solidly, for a path the
    router's tracks are too thin for. All four are redrawn whenever they
    are not what the sync asks for, as is the outline.
    power_layers are typed power, which KiCad's Specctra export marks as
    planes, so Freerouting routes no tracks on them.
    no_model names parts whose footprint keeps no 3D model on the board:
    for a library footprint that names a model its library does not ship
    (KiCad 10.0.9 has none for its own HRO USB-C receptacle). Pass it on
    every sync: a part synced without it again gets its model back only
    when its footprint is reloaded.
    pour is how zones and pours are filled, and the pads they join whole
    (kforge.board.pour); None takes kforge's defaults. A pad once joined
    whole stays so until its footprint is reloaded.
    Raises ForgeError, before writing anything, on a footprint no library
    has or a placement for a part the netlist does not have.
    """
    for drawn in pours or []:
        if len(drawn.get("outline", [])) < 3:
            raise ForgeError(
                f"pour {drawn.get('net')!r}: its outline needs at least three points"
            )
    pcb = Path(pcb)
    nl = load_netlist_file(Path(netlist))
    unknown = sorted(set(no_model or []) - set(nl.components))
    if unknown:
        raise ForgeError(f"--no-model names parts the netlist does not have: {unknown}")
    libs = footprint_libraries(pcb)
    components: list[dict[str, Any]] = []
    for ref, c in sorted(nl.components.items()):
        if ref.startswith("#") or c.exclude_from_board or not c.footprint:
            continue
        nick, _, name = c.footprint.partition(":")
        lib_dir = libs.get(nick)
        if lib_dir is None or not os.path.exists(
            os.path.join(lib_dir, f"{name}.kicad_mod")
        ):
            raise ForgeError(
                f"{ref}: footprint {c.footprint} is in no footprint library"
            )
        components.append(
            {
                "ref": ref,
                "value": c.value,
                "footprint": c.footprint,
                "lib_dir": lib_dir,
                "fields": {
                    **dict(c.fields),
                    "Datasheet": c.datasheet,
                    "Description": c.description,
                },
                "dnp": c.dnp,
                "exclude_from_bom": c.exclude_from_bom,
                "path": c.path,
                "sheet": c.sheet,
                "sheet_file": c.sheet_file,
            }
        )
    refs = {c["ref"] for c in components}
    unknown = sorted(set(placements or {}) - refs)
    if unknown:
        raise ForgeError(f"placements name parts the netlist does not have: {unknown}")
    for c in components:
        c["no_model"] = c["ref"] in set(no_model or [])
    pour = pour or PourConfig()
    unknown = sorted(set(pour.nets) - {net.name for net in nl.nets})
    if unknown:
        raise ForgeError(
            f"{POUR}: nets names {', '.join(unknown)}, which the netlist does not "
            "have; settings for one board go under [boards.<name>.pour]"
        )
    pads: dict[str, dict[str, str]] = {}
    # unconnected-(...) nets included: KiCad's parity check expects a free
    # pin to carry its own.
    for net in nl.nets:
        for ref, pin in net.nodes:
            if ref in refs:
                pads.setdefault(ref, {})[pin] = net.name
    solid = solid_pads(pour.solid, components, pads)
    for c in components:
        c["solid"] = solid.get(c["ref"], ())
    shapes: list[dict] = []
    height = 0.0
    areas: list[dict] = []
    if outline is not None:
        lmap = layer_map or {"OUTLINE": "Edge.Cuts"}
        shapes, height = _outline_plan(Path(outline), lmap)
        ents = read_dxf(Path(outline))
        edge = [e for e in ents if lmap.get(e.layer) == "Edge.Cuts"]
        for net, layer in (zones or {}).items():
            areas.append(
                {
                    "kind": "plane",
                    "net": net,
                    "layer": layer,
                    "box": _box(edge),
                    **pour.of(net),
                }
            )
        for dxf_layer in keepouts or []:
            on = [e for e in ents if e.layer == dxf_layer]
            if not on:
                raise ForgeError(
                    f"{Path(outline).name}: no entity on layer {dxf_layer}"
                )
            areas.append({"kind": "keepout", "name": dxf_layer, "box": _box(on)})
        for dxf_layer in parts_keepouts or []:
            on = [e for e in ents if e.layer == dxf_layer]
            if not on:
                raise ForgeError(
                    f"{Path(outline).name}: no entity on layer {dxf_layer}"
                )
            for loop in _loops(on, f"{Path(outline).name} {dxf_layer}"):
                areas.append(
                    {
                        "kind": "parts",
                        "name": dxf_layer,
                        "box": _box(loop),
                        "points": [list(p) for p in _loop_points(loop)],
                    }
                )
        for drawn in pours or []:
            pts = [tuple(float(v) for v in p) for p in drawn["outline"]]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            areas.append(
                {
                    "kind": "pour",
                    "net": drawn["net"],
                    "layer": ",".join(drawn["layers"]),
                    "box": (min(xs), min(ys), max(xs), max(ys)),
                    "points": [list(p) for p in pts],
                    **pour.of(drawn["net"]),
                }
            )
    elif zones or keepouts or parts_keepouts or pours:
        raise ForgeError(
            "zones and keepouts are drawn from the outline; pass --outline"
        )
    plan = {
        "pcb": str(pcb),
        "create": {"copper_layers": copper_layers, "thickness_mm": thickness_mm},
        "refresh": refresh,
        "components": components,
        "pads": pads,
        "shapes": shapes,
        "frame": {"x0_mm": PAGE_MARGIN_MM, "y0_mm": PAGE_MARGIN_MM + height},
        "placements": {k: list(v) for k, v in (placements or {}).items()},
        "areas": areas,
        "power_layers": list(power_layers or []),
    }
    from kforge.board.backend import select
    from kforge.board.edits import to_json
    from kforge.board.sync_plan import moved_fields, plan_sync, read_board

    # Decided here, from kforge's own reading of the board and the
    # libraries, before anything is written; the backend only carries the
    # edits out. Nothing to change writes nothing.
    planned = plan_sync(plan)
    # A new board is saved with KiCad's default project settings, over any
    # .kicad_pro already there: its rules and net classes. Put it back
    # before the pours are filled, which reads its clearances.
    pro = pcb.with_suffix(".kicad_pro")
    kept = pro.read_bytes() if not pcb.exists() and pro.exists() else None
    backend = select()
    # The ids KiCad 10 gives what each pass adds follow from the board it
    # starts from and the pass, as they did when each was a step of its own
    # (_swig39._seed); KiCad 11 names them from the same (ipc.named).
    if planned.edits:
        before = pcb.read_bytes() if pcb.exists() else None
        was = read_board(pcb) if before is not None else None
        backend.run(
            {"pcb": str(pcb), "edits": to_json(planned.edits), "seed_step": "sync"},
            "apply",
        )
        # The fields of the parts it changed, as saved: KiCad 11.0.0-rc1
        # turns a footprint's text set through its API, without a word.
        moved = [] if was is None else moved_fields(was, read_board(pcb), planned.edits)
        if moved and before is not None:
            pcb.write_bytes(before)
            raise ForgeError(
                f"{backend.name} turned or moved fields of {len(moved)} parts "
                f"({', '.join(moved[:8])}{', ...' if len(moved) > 8 else ''}) "
                f"that sync keeps where they are, so {pcb.name} is left as it "
                "was. KiCad 11.0.0-rc1 sets a footprint's text through its API "
                "without its angle (fixed after rc1, in KiCad commit b29b6329); "
                "run board sync with KiCad 10 or a later KiCad 11"
            )
    if kept is not None:
        pro.write_bytes(kept)
    # The frame this sync placed by, kept for the next one.
    keep_frame(pcb, list(planned.frame))
    # kforge's zones are drawn on the board as saved, in a pass of their
    # own, then filled by kicad-cli with the project's clearances.
    if planned.zones:
        backend.run(
            {"pcb": str(pcb), "edits": to_json(planned.zones), "seed_step": "pour"},
            "apply",
        )
    if (planned.edits or planned.zones) and "(zone" in pcb.read_text():
        refill_zones(pcb)
    return SyncReport(**planned.report)


# wxWidgets asserts pcbnew prints on every run outside its own app. They say
# nothing about the board and used to be the first thing an error showed.
_WX_NOISE = re.compile(r"^\./src/\S+\(\d+\): assert .*$", re.MULTILINE)


def _what_pcbnew_said(output: str) -> str:
    return _WX_NOISE.sub("", output).strip()


# The steps whose board is saved with its pours to be filled: kicad-cli
# fills them once pcbnew has saved (kforge.kicad.refill_zones).
_REFILLED = {
    "apply",
}  # fmt: skip


def _run(plan: dict, mode: str) -> dict:
    pcb = Path(plan["pcb"])
    saved = pcb.stat().st_mtime_ns if pcb.exists() else None
    from kforge.board.backend import select

    report = select().run(plan, mode)
    changed = pcb.exists() and pcb.stat().st_mtime_ns != saved
    if mode in _REFILLED and changed and "(zone" in pcb.read_text():
        refill_zones(pcb)
    return report


def _run_swig(plan: dict, mode: str) -> dict:
    # Every step reads the board in the frame recorded for it.
    plan = {**plan, "kept_frame": kept_frame(Path(plan["pcb"]))}
    with tempfile.TemporaryDirectory() as td:
        plan_path, report_path = Path(td) / "plan.json", Path(td) / "report.json"
        plan_path.write_text(json.dumps(plan))
        r = subprocess.run(
            [kicad_python(), str(_SWIG39), str(plan_path), str(report_path), mode],
            capture_output=True,
            text=True,
            check=False,
        )
        if r.returncode != 0 or not report_path.exists():
            # A negative code is a signal: pcbnew crashed, and its last stderr
            # line is often a harmless wx assert that would read as the cause.
            how = (
                f"killed by signal {-r.returncode}"
                if r.returncode < 0
                else f"exit {r.returncode}"
            )
            said = _what_pcbnew_said(r.stderr or r.stdout)
            if r.returncode == 1 and said and "Traceback" not in said:
                # The step stopped itself with a sentence for the person
                # (a locked part, a net that is not there): that is the error.
                raise ForgeError(said.splitlines()[-1])
            raise ForgeError(f"board {mode} failed ({how}): {said[-800:]}")
        return json.loads(report_path.read_text())


def _has_pcbnew() -> bool:
    """KiCad 10, whose pcbnew merges copper exactly as its DRC does. KiCad 11
    has no pcbnew, so kforge.board.copper merges it there: the same outlines
    to within a nanometre, but with Clipper, not KiCad's Clipper2, so a
    neck that hangs on where Clipper2 starts a hole's outline can differ."""
    from kforge.board.backend import SwigBackend, select

    return isinstance(select(), SwigBackend)


def neck_copper(pcb: Path, sets: list[tuple[str, str]]) -> dict:
    """Each (net, layer)'s copper as KiCad's connection-width check merges
    and fractures it: pcbnew's own on KiCad 10, kforge.board.copper's on
    KiCad 11. {"epsilon", "max_error", "sets": [{"net", "layer",
    "chains"}]}, in the order asked."""
    from kforge.board.copper import net_copper

    if _has_pcbnew():
        return _run(
            {"pcb": str(Path(pcb).resolve()),
             "sets": [{"net": n, "layer": layer} for n, layer in sets]},
            "copper",
        )  # fmt: skip
    return net_copper(Path(pcb), sets)


def board_necks(pcb: Path, wanted: list[tuple[str, str, float]]) -> dict:
    """Where KiCad's connection_width DRC finds necks: for each (net, layer,
    minimum width in mm), the necks narrower than it, as KiCad's own check
    finds them (kforge.model.necks), keyed by (net, layer)."""
    from kforge.board.connection_width import EXTRA_CLEARANCE_NM
    from kforge.model.necks import find_necks

    d = neck_copper(pcb, [(n, layer) for n, layer, _ in wanted])
    epsilon = 2 * (d["epsilon"] + d["max_error"] + EXTRA_CLEARANCE_NM)
    out = {}
    for (net, layer, min_mm), s in zip(wanted, d["sets"]):
        limit = min_mm * 1_000_000 - epsilon
        out[(net, layer)] = [
            neck
            for chain in s["chains"]
            for neck in find_necks([tuple(p) for p in chain], limit)
        ]
    return out


def board_slivers(pcb: Path, layers: list[str]) -> dict[str, list[tuple[float, float]]]:
    """Where KiCad's copper_sliver DRC finds slivers on each of `layers`, in
    mm, in the order it reports them (kforge.model.slivers)."""
    from kforge.board.copper import layer_copper
    from kforge.model.slivers import find_slivers

    if _has_pcbnew():
        d = _run({"pcb": str(Path(pcb).resolve()), "layers": layers}, "layer_copper")
        merged = d["layers"]
    else:
        merged = layer_copper(Path(pcb), layers)
    return {
        layer: [
            (x / 1_000_000, y / 1_000_000)
            for chain in chains
            for x, y in find_slivers([(p[0], p[1]) for p in chain])
        ]
        for layer, chains in merged.items()
    }


# ---------------------------------------------------------------- route


# The release board route is written against, and the digest GitHub
# publishes for its jar. A new board repo's setup task fetches exactly this.
FREEROUTING_VERSION = "2.4.1"
FREEROUTING_SHA256 = "251101c3eeac22d7e7dfcf6796603279e5d1000283eb82d8f093780f7afc6aa9"


def _java() -> str:
    return env("JAVA") or shutil.which("java") or "java"


def freerouting_jar() -> Path:
    """Where board route looks for Freerouting unless told otherwise."""
    named = env("FREEROUTING_JAR")
    if named:
        return Path(named)
    jar = f"freerouting-{FREEROUTING_VERSION}.jar"
    return Path.home() / ".cache" / "kforge" / jar


# Freerouting 2.4.1 is compiled for Java 25 (class file 69).
FREEROUTING_JAVA = 25
_JAVA_VERSION = re.compile(r'version "(\d+)(?:\.(\d+))?')


def java_major(exe: str) -> int | None:
    """The major version `exe -version` reports, or None if it won't run.
    Pre-9 Javas report 1.x, so "1.8.0_392" is 8."""
    try:
        r = subprocess.run(
            [exe, "-version"], capture_output=True, text=True, check=False, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = _JAVA_VERSION.search(r.stderr + r.stdout)
    if not m:
        return None
    first, second = int(m.group(1)), m.group(2)
    return int(second) if first == 1 and second else first


def require_java() -> str:
    """The Java to run Freerouting with, refused up front when it is too old:
    otherwise the router dies mid-run with an UnsupportedClassVersionError."""
    exe = _java()
    major = java_major(exe)
    if major is None:
        raise ForgeError(
            f"Java not found or not runnable at {exe}; Freerouting needs Java "
            f"{FREEROUTING_JAVA} or later - set KFORGE_JAVA"
        )
    if major < FREEROUTING_JAVA:
        raise ForgeError(
            f"{exe} is Java {major}; Freerouting 2.4.1 needs Java "
            f"{FREEROUTING_JAVA} or later - set KFORGE_JAVA, or pin "
            f'java = "temurin-{FREEROUTING_JAVA}" in mise.toml'
        )
    return exe


# Freerouting's HTTP client is pointed here: a proxy on this machine that
# nothing should be listening on, so its release check goes nowhere.
_NO_PROXY = ("127.0.0.1", "9")


def _freerouting_command(
    java: str, jar: Path, dsn: Path, ses: Path, *, passes: int
) -> list[str]:
    """Freerouting 2.4.1 headless, with nothing sent off the machine. It
    sends usage data unless told not to (allow_telemetry defaults to true
    in its user profile): -da is its documented switch for that
    (docs/command_line_arguments.md; GlobalSettings.applyCommandLineArguments).
    It also asks GitHub for its latest release on every start
    (VersionChecker, run from Freerouting.main), with no switch: the JVM's
    proxy settings point that request at a port on this machine instead,
    and Freerouting keeps a proxy the JVM was given
    (NetworkProxyConfig.configure sets one only where none is set)."""
    host, port = _NO_PROXY
    return [
        java,
        f"-Dhttps.proxyHost={host}", f"-Dhttps.proxyPort={port}",
        f"-Dhttp.proxyHost={host}", f"-Dhttp.proxyPort={port}",
        "-jar", str(jar), "-de", str(dsn), "-do", str(ses),
        "-mp", str(passes), "--gui.enabled=false", "-da",
    ]  # fmt: skip


def _no_vias_in_pads(dsn: str) -> str:
    """Tell Freerouting not to drop vias inside SMD pads. KiCad's export
    leaves via_at_smd unset, and the router's default puts them there."""
    if "via_at_smd" in dsn:
        return dsn
    return dsn.replace("(structure", "(structure\n    (control (via_at_smd off))", 1)


def _dsn_end(dsn: str, start: int) -> int:
    """The index just past the parenthesis that closes the one at start in
    the router's input. A Specctra string has no escapes: a quote ends it."""
    depth = 0
    quoted = False
    for i in range(start, len(dsn)):
        c = dsn[i]
        if c == '"':
            quoted = not quoted
        elif quoted:
            continue
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
    raise ForgeError("the router's input is not laid out as KiCad writes it")


def _dsn_blocks(dsn: str, start: int, end: int) -> list[tuple[int, int]]:
    """Where each parenthesised item between start and end begins and ends."""
    out = []
    at = dsn.find("(", start, end)
    while at != -1:
        close = _dsn_end(dsn, at)
        out.append((at, close))
        at = dsn.find("(", close, end)
    return out


_EXPORTER_MAJOR = re.compile(r'\(host_version "(\d+)\.')
_EDGE_KEEPOUT = re.compile(r'\s*\(keepout "" \(polygon signal 0 ([^()]*)\)\)')


def _no_edge_keepouts(dsn: str, edge_clearance_mm: float) -> str:
    """KiCad 11's export, unlike KiCad 10's, keeps copper off the board
    edge itself: after the outline's cutouts (a keep-out each) it writes a
    keep-out along every side of the outline and of each cutout, when the
    copper-to-edge clearance is over 0.01 mm (fillBOUNDARY in
    specctra_export.cpp, 11.0.0-rc1). Those last ones are left out, so the
    router gets what it gets on KiCad 10."""
    m = _EXPORTER_MAJOR.search(dsn)
    if not m or int(m.group(1)) < 11 or round(edge_clearance_mm * 1e6) <= 10_000:
        return dsn
    start = dsn.find("(boundary")
    if start == -1:
        raise ForgeError("the router's input is not laid out as KiCad writes it")
    end = _dsn_end(dsn, start)
    # Each closed path repeats its first point: n + 1 points, n sides.
    sides = sum(
        len(path.split()) // 2 - 1
        for path in re.findall(r"\(path pcb 0 ([^()]*)\)", dsn[start:end])
    )
    run: list[tuple[int, int]] = []  # (where it begins, the sides of it)
    at = end
    while m := _EDGE_KEEPOUT.match(dsn, at):
        run.append((at, len(m.group(1).split()) // 2 - 1))
        at = m.end()
    # The first `cutouts` are the cutouts; one keep-out follows per side.
    for cutouts in range(len(run)):
        edges = sides + sum(n for _, n in run[:cutouts])
        if cutouts + edges == len(run):
            return dsn[: run[cutouts][0]] + dsn[at:]
    raise ForgeError(
        "the router's input does not have the edge keep-outs KiCad 11 writes "
        "for this outline"
    )


def _um6(nm: int) -> str:
    """A length as KiCad 10's export writes it: micrometres to six
    significant figures (%.6g in specctra.h), never "-0"."""
    text = f"{nm / 1000:.6g}"
    return "0" if text == "-0" else text


def _plane_rings(zone: ZoneOutline, layer: str) -> str:
    """A zone's outline and its holes as KiCad 10's export writes a plane
    (specctra_export.cpp, 10.0: the zone's first outline as drawn, each
    hole a window), y up, closed."""

    def ring(points) -> str:
        nm = [(round(x * 1e6), round(y * 1e6)) for x, y in points]
        nm.append(nm[0])
        return "  ".join(f"{_um6(x)} {_um6(-y)}" for x, y in nm)

    rings = zone.outline
    text = f"(polygon {layer} 0  {ring(rings[0])})"
    for hole in rings[1:]:
        text += f"\n      (window (polygon {layer} 0  {ring(hole)}))"
    return text


def _drawn_zone(polygon: str, net: str, zones) -> ZoneOutline | None:
    """The zone of zones whose outline KiCad 11 fractured into polygon, the
    text of its `(polygon LAYER 0 x y ...)`: on net (11 names a zone with
    no net @:no_net_N), on that layer, and with every corner it draws
    among the polygon's (fracturing adds corners where it cuts to a hole,
    and takes none away). None when no one zone's outline fits."""
    words = polygon[len("(polygon ") : -1].split()
    layer = words[0]
    nums = words[2:]
    corners = {
        (round(float(x) * 1000), round(-float(y) * 1000))
        for x, y in zip(nums[::2], nums[1::2])
    }
    netless = net.startswith("@:no_net_")
    found = {
        z.outline: z
        for z in zones
        if not z.is_keepout
        and z.outline
        and (not z.net if netless else z.net == net.strip('"'))
        and _zone_on(z, layer)
        and {(round(x * 1e6), round(y * 1e6)) for r in z.outline for x, y in r}
        <= corners
    }
    return next(iter(found.values())) if len(found) == 1 else None


def _zone_on(zone: ZoneOutline, layer: str) -> bool:
    """Whether a zone declares a layer, as a board file writes its
    layers: by name, F&B.Cu for both outer ones or *.Cu for all."""
    outer = ("F.Cu", "B.Cu")
    return any(
        d == layer or d == "*.Cu" or (d == "F&B.Cu" and layer in outer)
        for d in zone.layers
    )


def _zone_planes(dsn: str, zones=()) -> str:
    """KiCad 11's export gives the router each copper zone as protected
    wiring, `(wire (polygon ...)(net N)(type protect))`; KiCad 10's gave it
    as a plane, `(plane N (polygon ...))`, after the outline. Both are that
    net's copper to the router, but it routes them differently, so each
    goes back to being a plane. 11 also fractures a zone with a hole into
    one outline with a zero-width cut to it, where 10 writes the outline
    as drawn and the hole as a window: given the board's zones (kforge's
    own reading), the plane is written from the zone as 10 writes it. The
    session KiCad 11 reads back skips wiring polygons, so nothing changes
    on the way back."""
    at = dsn.find("\n  (wiring")
    if at == -1:
        return dsn
    start = at + len("\n  ")
    end = _dsn_end(dsn, start)
    planes, kept = [], []
    for a, b in _dsn_blocks(dsn, start + 1, end - 1):
        wire = dsn[a:b]
        if not wire.startswith("(wire (polygon "):
            kept.append(wire)
            continue
        parts = [wire[x:y] for x, y in _dsn_blocks(wire, 1, len(wire) - 1)]
        nets = [p[len("(net ") : -1] for p in parts if p.startswith("(net ")]
        if len(nets) != 1:
            raise ForgeError("the router's input has a zone with no net")
        zone = _drawn_zone(parts[0], nets[0], zones)
        if zone is not None:
            planes.append(f"(plane {nets[0]} {_plane_rings(zone, parts[0].split()[1])}")
            planes[-1] += "\n    )" if len(zone.outline) > 1 else ")"
            continue
        windows = "".join(f"\n      {p}" for p in parts if p.startswith("(window "))
        planes.append(
            f"(plane {nets[0]} {parts[0]}" + (windows + "\n    )" if windows else ")")
        )
    if not planes:
        return dsn
    rest = "".join(f"    {w}\n" for w in kept)
    dsn = dsn[:start] + "(wiring\n" + rest + "  )" + dsn[end:]
    outline = dsn.find("(boundary")
    if outline == -1:
        raise ForgeError("the router's input is not laid out as KiCad writes it")
    after = _dsn_end(dsn, outline)
    return dsn[:after] + "".join(f"\n    {p}" for p in planes) + dsn[after:]


_WIRE = re.compile(
    r"\(wire \(path (\S+) (\S+)  (\S+) (\S+)  (\S+) (\S+)\)"
    r'\(net ("[^"\n]*"|[^\s()]+)\)\(type (\w+)\)\)'
)
_VIA = re.compile(r'\(via (?:"[^"\n]*"|\S+) [^()]*\(net (?:"[^"\n]*"|[^\s()]+)\)')


def _nm_at(x: str, y: str) -> tuple[int, int]:
    """A point of the router's input (micrometres, y up) in the board's
    nanometres (y down)."""
    return round(float(x) * 1000), round(-float(y) * 1000)


def _in_board_order(items: list[str], order) -> list[str]:
    """The router's tracks, or its vias, in the order the board has them
    (order: kforge.board.edits.routed_items of the board, in file order).
    KiCad 10 keeps a board's order through route's edits; KiCad 11 saves a
    track it was asked over its API to lock in another place, and
    Freerouting given the same wiring in another order routes it another
    way. An item the board does not have keeps its place after the rest."""
    places: dict[tuple, list[int]] = {}
    for i, r in enumerate(order):
        key = (r.net, r.at) if r.kind == "via" else (r.net, r.ends)
        places.setdefault(key, []).append(i)

    def key_of(item: str) -> tuple:
        m = _WIRE.fullmatch(item)
        if m:
            _, _, x0, y0, x1, y1, net, _ = m.groups()
            return (net.strip('"'), (*_nm_at(x0, y0), *_nm_at(x1, y1)))
        words = item.split()
        net = item[item.rindex("(net ") + 5 : item.rindex(")(type")]
        return (net.strip('"'), _nm_at(words[2], words[3]))

    ranked = []
    for n, item in enumerate(items):
        found = places.get(key_of(item))
        ranked.append((found.pop(0) if found else len(order) + n, item))
    return [item for _, item in sorted(ranked)]


def _routing_as_kicad_10(dsn: str, order=()) -> str:
    """KiCad 11's export writes the board's tracks and vias as protected
    wiring, which Freerouting may not move, and each track as a wire of its
    own (specctra_export.cpp, 11.0.0-rc1). 10 writes them as route, which
    it may, and joins each run of tracks in the board's order that carries
    on from the last (same net, width and layer, starting where it ended)
    into one path, of the kind of the run's first track: a locked track
    goes over as fix, or as route if it carries on from an unlocked one.
    Both are put as 10 writes them, in the board's order (order, as
    _in_board_order takes it) where it is given."""
    at = dsn.find("\n  (wiring")
    if at == -1:
        return dsn
    start = at + len("\n  ")
    end = _dsn_end(dsn, start)
    wires, vias = [], []
    for a, b in _dsn_blocks(dsn, start + 1, end - 1):
        item = dsn[a:b]
        if _WIRE.fullmatch(item):
            wires.append(item)
        elif _VIA.match(item):
            if item.endswith("(type protect))"):
                item = item[: -len("(type protect))")] + "(type route))"
            vias.append(item)
        else:
            raise ForgeError(
                "the router's input has wiring KiCad 11 does not write: " + item[:60]
            )
    if order:
        wires, vias = _in_board_order(wires, order), _in_board_order(vias, order)
    paths: list[list] = []  # layer, width, net, kind, points
    for m in (_WIRE.fullmatch(item) for item in wires):
        if m is None:
            raise ForgeError("the router's input lost a track")
        layer, width, x0, y0, x1, y1, net, kind = m.groups()
        last = paths[-1] if paths else None
        if last and last[:3] == [layer, width, net] and last[4][-1] == (x0, y0):
            last[4].append((x1, y1))
        else:
            kind = "fix" if kind == "fix" else "route"
            paths.append([layer, width, net, kind, [(x0, y0), (x1, y1)]])
    text = []
    for layer, width, net, kind, points in paths:
        path = "  ".join(f"{x} {y}" for x, y in points)
        text.append(f"(wire (path {layer} {width}  {path})(net {net})(type {kind}))")
    body = "".join(f"\n    {w}" for w in text + vias)
    return dsn[:start] + "(wiring" + body + "\n  )" + dsn[end:]


_FIGURES = re.compile(r'"[^"\n]*"|(?<=[\s(])-?\d+\.\d+(?=[\s)]|$)')


def _six_figures(dsn: str) -> str:
    """KiCad 10's export writes a length to six significant figures, 11's
    to ten (FormatDouble2Str in 11.0.0-rc1's specctra.h): 1244.998, where
    10 wrote 1245. Each number 11 writes with more than six goes back to
    six; a part's place, which both write in full, is left as it is."""

    def six(m: re.Match) -> str:
        text = m.group(0)
        if text.startswith('"'):
            return text
        digits = text.lstrip("-").replace(".", "").lstrip("0")
        if len(digits) <= 6:
            return text
        out = f"{float(text):.6g}"
        return "0" if out == "-0" else out

    lines = dsn.split("\n")
    for i, line in enumerate(lines):
        if not line.lstrip().startswith("(place "):
            lines[i] = _FIGURES.sub(six, line)
    return "\n".join(lines)


def _as_kicad_10_exports(dsn: str, edge_clearance_mm: float, zones=(), order=()) -> str:
    """The router's input as KiCad 10 writes it, from either KiCad's
    export: route's behaviour was set and proven on KiCad 10's, and the
    same board routes the same on both. KiCad 10's own is left as it is.
    zones are the board's zones as kforge reads them, for the planes, and
    order its tracks and vias (edits.routed_items), for the wiring."""
    m = _EXPORTER_MAJOR.search(dsn)
    if not m or int(m.group(1)) < 11:
        return dsn
    dsn = _zone_planes(_no_edge_keepouts(dsn, edge_clearance_mm), zones)
    return _six_figures(_routing_as_kicad_10(dsn, order))


_EDGE_CLASS = "kforgeedge"
_CUTOUT = re.compile(r'(\(keepout "" \(polygon signal 0 [^()]*\))\)')


def _edge_clearance(dsn: str, edge_clearance_mm: float) -> str:
    """Tell the router to keep copper the board's copper-to-edge clearance
    off the outline and off each cutout, from either KiCad's export as
    KiCad 10 writes it (_as_kicad_10_exports).

    Without it Freerouting 2.4.1 holds its own 0.5 mm from the outline
    (copper_to_edge_clearance_um, applied when the outline has no
    clearance class, which KiCad never gives it) and only the default
    clearance from a cutout, whatever the board asks. So the outline and
    every cutout (each `(keepout "" (polygon signal ...))` KiCad writes)
    get a clearance class of their own, made in the structure's rule as
    the clearance between it and the default class: a class must be made
    there, as the outline and keep-outs are read before the network's
    classes, and each net class made later starts as a copy of the
    default's, so holds it too (Structure.setClearanceRule and
    ClearanceMatrix.appendClass, Freerouting 2.4.1)."""
    um = f"{round(edge_clearance_mm * 1000, 3):g}"
    start = dsn.find("(boundary")
    end = dsn.find("\n  (placement")
    rule = dsn.rfind("\n    (rule", 0, end)
    if start == -1 or end == -1 or rule == -1:
        raise ForgeError("the router's input is not laid out as KiCad writes it")
    rule_end = _dsn_end(dsn, rule + 5)
    dsn = (
        dsn[: rule_end - 1].rstrip()
        + f"\n      (clearance {um} (type {_EDGE_CLASS}_default))\n    )"
        + dsn[rule_end:]
    )
    outline_end = _dsn_end(dsn, start)
    dsn = (
        dsn[: outline_end - 1].rstrip()
        + f"\n      (clearance_class {_EDGE_CLASS})\n    )"
        + dsn[outline_end:]
    )
    return _CUTOUT.sub(rf"\1 (clearance_class {_EDGE_CLASS}))", dsn)


def _edge_clearance_mm(pcb: Path) -> float:
    """The board's copper-to-edge clearance, as its export reads it: from
    the project file, or KiCad's default without one."""
    from kforge.board.rules import KICAD_DEFAULTS
    from kforge.model.from_pcb import load_project_rules

    pro = pcb.with_suffix(".kicad_pro")
    rules = load_project_rules(pro)[0] if pro.exists() else {}
    key = "min_copper_edge_clearance"
    return rules.get(key, KICAD_DEFAULTS[key])


def _keep_clear(dsn: str, pads: list[dict], pours: Sequence[dict] = ()) -> str:
    """Give the router a keepout over each pad that has no net and a
    clearance of its own, which KiCad's export leaves out (see
    router.keep_clear_pads). Each is the pad grown by its clearance, so
    copper stays at least that far away. And one over each pour's outline
    on its layers (router.pour_outlines): the router crosses a pour
    otherwise; other nets take the other layers, and the pour carries its
    own net."""
    if not pads and not pours:
        return dsn
    lines = "".join(
        f'    (keepout "" (circle {layer} {p["diameter_um"]} '
        f"{p['x_um']} {p['y_um']}))\n"
        for p in pads
        for layer in p["layers"]
    )
    for pour in pours:
        ring = [*pour["points_um"], pour["points_um"][0]]
        coords = " ".join(f"{x} {y}" for x, y in ring)
        lines += "".join(
            f'    (keepout "" (polygon {layer} 0 {coords}))\n'
            for layer in pour["layers"]
        )
    # The last thing in (structure ...), which ends where (placement begins
    # or, in a board with no parts, with the file.
    end = dsn.find("\n  (placement")
    if end == -1:
        end = dsn.rstrip().rfind("\n")
    head = dsn[:end].rstrip()
    if not head.endswith(")"):
        raise ForgeError("the router's input is not laid out as KiCad writes it")
    return head[:-1].rstrip() + "\n" + lines + "  )" + dsn[end:]


_PATH_WIRE = re.compile(
    r"\(wire \(path (\S+) (\S+)\s+([^()]*)\)"
    r'\(net ("[^"\n]*"|[^\s()]+)\)\(type (\w+)\)\)'
)


def _locked_apart(dsn: str, order) -> str:
    """Every locked track goes to the router fixed, every unlocked one as
    route. KiCad 10's export joins a run of tracks into one path of the
    kind of its first track (specctra_export.cpp, 10.0), so a locked track
    carrying on from an unlocked one went over as route and Freerouting
    could move it, and an unlocked one carrying on from a locked one went
    over fixed and did not come back in the session. A path that mixes
    them is cut where the kind changes; each piece keeps 10's form. order
    is the board's tracks (edits.routed_items); a piece of a path the
    board does not have keeps the path's kind."""
    locked: dict[tuple, bool] = {}
    for r in order:
        if r.kind != "via" and r.ends:
            x0, y0, x1, y1 = (
                _um6(v) for v in (r.ends[0], -r.ends[1], r.ends[2], -r.ends[3])
            )
            locked[(r.net, x0, y0, x1, y1)] = r.locked
            locked[(r.net, x1, y1, x0, y0)] = r.locked
    at = dsn.find("\n  (wiring")
    if at == -1 or not locked:
        return dsn
    start = at + len("\n  ")
    end = _dsn_end(dsn, start)
    pieces = []
    for a, b in _dsn_blocks(dsn, start + 1, end - 1):
        item = dsn[a:b]
        m = _PATH_WIRE.fullmatch(item)
        if m is None:
            pieces.append(item)
            continue
        layer, width, numbers, net, kind = m.groups()
        words = numbers.split()
        points = list(zip(words[::2], words[1::2]))
        runs: list[tuple[str, list]] = []
        for p, q in itertools.pairwise(points):
            lock = locked.get((net.strip('"'), *p, *q))
            want = kind if lock is None else "fix" if lock else "route"
            if runs and runs[-1][0] == want:
                runs[-1][1].append(q)
            else:
                runs.append((want, [p, q]))
        if len(runs) == 1 and runs[0][0] == kind:
            pieces.append(item)
            continue
        for want, pts in runs:
            path = "  ".join(f"{x} {y}" for x, y in pts)
            pieces.append(
                f"(wire (path {layer} {width}  {path})(net {net})(type {want}))"
            )
    body = "".join(f"\n    {w}" for w in pieces)
    return dsn[:start] + "(wiring" + body + "\n  )" + dsn[end:]


def _router_input(exported: str, design, edge_clearance_mm: float, order=()) -> str:
    """What Freerouting is given, from either KiCad's Specctra export of
    the board: put as KiCad 10 writes it, then what kforge adds. order is
    the board's tracks and vias (edits.routed_items) before route's edits."""
    from kforge.board import router

    text = _as_kicad_10_exports(
        exported, edge_clearance_mm, design.zone_outlines, order
    )
    text = _locked_apart(text, order)
    text = _no_vias_in_pads(_edge_clearance(text, edge_clearance_mm))
    text = _keep_clear(
        text, router.keep_clear_pads(design), router.pour_outlines(design)
    )
    return _pin_clearances(text, router.own_clearance_pins(design))


def _dsn_name(name: str) -> str:
    """A name as the router's input writes it: bare when it is plain,
    quoted otherwise."""
    if re.fullmatch(r"[A-Za-z0-9_.+-]+", name):
        return name
    return '"' + name.replace('"', "") + '"'


def _pin_clearances(dsn: str, pins: list[dict]) -> str:
    """Give each pin that asks for a clearance of its own (see
    router.own_clearance_pins) a clearance class in the router's input.

    Freerouting reads `(pin N (clearance_class C))` on a part's placement,
    and makes a clearance class of every net class with a clearance rule,
    held that far from everything. So each clearance asked for becomes a
    net class with no nets, and each pin is put in its class. On the
    example board this took a VBUS track from 0.235 mm off a ground pad
    asking for 0.6 mm to clear of it."""
    if not pins:
        return dsn
    lines = dsn.split("\n")
    by_ref: dict[str, list[str]] = {}
    for p in pins:
        by_ref.setdefault(p["ref"], []).append(
            f"(pin {_dsn_name(p['pin'])} (clearance_class kforge{p['clearance_um']}))"
        )
    for ref, extra in by_ref.items():
        head = f"(place {_dsn_name(ref)} "
        at = next(
            (i for i, ln in enumerate(lines) if ln.lstrip().startswith(head)), None
        )
        if at is None or not lines[at].rstrip().endswith(")"):
            raise ForgeError(
                f"the router's input has no placement for {ref}, so its pad "
                "clearance cannot be passed on"
            )
        line = lines[at].rstrip()
        lines[at] = line[:-1] + " " + " ".join(extra) + ")"
    classes = sorted({p["clearance_um"] for p in pins})
    at = next(
        (i for i, ln in enumerate(lines) if ln.lstrip().startswith("(class ")), None
    )
    if at is None:
        raise ForgeError("the router's input has no net class to add to")
    indent = lines[at][: len(lines[at]) - len(lines[at].lstrip())]
    lines[at:at] = [
        f"{indent}(class kforge{um} (rule (clearance {um})))" for um in classes
    ]
    return "\n".join(lines)


def _require(pcb: Path, nets=(), refs=()) -> None:
    """Refuse a net or a part the board does not have, before anything runs.

    Every step here acts on what matches a name, so a name that matches
    nothing did nothing and said so as a count: "stitched: 0 vias" for a
    mistyped net reads as work done."""
    from kforge.model.from_pcb import load_pcb

    design = load_pcb(pcb)
    missing = [r for r in refs if r not in design.parts]
    if missing:
        raise ForgeError(f"{pcb.name} has no part {', '.join(missing)}")
    known = {land.net for p in design.parts.values() for land in p.lands}
    known |= {t.net for t in design.tracks} | {v.net for v in design.vias}
    known |= {z.net for z in design.zone_outlines}
    missing = [n for n in nets if n not in known]
    if missing:
        raise ForgeError(f"{pcb.name} has no net named {', '.join(missing)}")


def _copy_board(pcb: Path, folder: Path) -> Path:
    """The board and the project files KiCad reads with it, copied into
    folder: a copy to change while the board itself stays as it is."""
    folder.mkdir()
    for suffix in (".kicad_pcb", ".kicad_pro", ".kicad_prl", ".kicad_dru"):
        if pcb.with_suffix(suffix).exists():
            shutil.copyfile(pcb.with_suffix(suffix), folder / (pcb.stem + suffix))
    return folder / pcb.name


def _put_back(copy: Path, pcb: Path) -> None:
    """Make the board, and its project files as the copy's saves left them
    (as a save of the board itself would have), the copy's: each written
    beside the file it replaces and renamed over it, so an interrupted
    write never leaves half a board. The board goes last."""
    for suffix in (".kicad_pro", ".kicad_prl", ".kicad_pcb"):
        src, dst = copy.with_suffix(suffix), pcb.with_suffix(suffix)
        if not src.exists():
            continue
        # A new file of kforge's own (mkstemp opens it exclusively, so never
        # through a link left in its place), with the old file's mode.
        fd, part = tempfile.mkstemp(dir=dst.parent, prefix=f".{dst.name}.")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(src.read_bytes())
            if dst.exists():
                shutil.copymode(dst, part)
            os.replace(part, dst)
        except BaseException:
            Path(part).unlink(missing_ok=True)
            raise


def route(
    pcb: Path,
    *,
    jar: Path,
    passes: int = 20,
    timeout_s: int = 1800,
    fresh: bool = False,
    nets: Sequence[str] = (),
) -> RouteReport:
    """Autoroute pcb with Freerouting and write the result back into it.

    KiCad exports a copy of the board as a Specctra DSN, Freerouting routes
    it headless, and KiCad imports the session into another copy, which
    replaces the board once kforge has checked it; then the zones are
    refilled. Existing tracks go to the router as a start and come back as
    it leaves them; fresh=True deletes the unlocked ones first, which is
    what a moved placement needs; locked fanout stays. The board on disk is
    written once, after the router has answered: a router that fails
    leaves it as it was.

    With `nets`, only those are routed. A named net with nothing
    unconnected (kforge.board.connectivity) is left as it is, held like
    any other net, and named in the report; when every named net is, the
    router does not run. To re-route a whole net, unroute it first (or
    route the whole board with fresh=True). Of the rest, their unlocked
    tracks and vias go,
    their locked ones stay where they are (to re-route those, unlock them
    first), every other track and via is held where it is, and of what
    the router brings back only those nets' copper is kept. Another net
    left unrouted stays unrouted (Freerouting 2.4.1 applies its own
    "ignore these net classes" only in its window, not headless). A
    finished board's last few nets are one run, and nothing else moves.

    kforge decides all of it from its own reading of the board; KiCad only
    removes, locks, exports and imports (kforge.board.edits), so the same
    route runs on KiCad 10's pcbnew and KiCad 11's IPC API.
    """
    from kforge.board import router
    from kforge.board.backend import select
    from kforge.board.edits import Lock, Remove, routed_items
    from kforge.model.from_pcb import load_pcb

    pcb = Path(pcb).resolve()
    jar = Path(jar)
    nets = list(nets)
    if nets and fresh:
        raise ForgeError(
            "--fresh deletes every unlocked track, and --net keeps all but "
            "its own nets: pass one or the other"
        )
    complete: list[str] = []
    if nets:
        _require(pcb, nets=nets)
        complete = _whole_nets(pcb, nets)
        nets = [n for n in nets if n not in complete]
        if not nets:
            items = routed_items(pcb)
            return RouteReport(
                tracks=sum(i.kind == "segment" for i in items),
                vias=sum(i.kind == "via" for i in items),
                log="",
                complete=complete,
                ran=False,
            )
    if not jar.exists():
        raise ForgeError(f"Freerouting not found at {jar}; set KFORGE_FREEROUTING_JAR")
    java = require_java()
    design = load_pcb(pcb)
    edge = _edge_clearance_mm(pcb)
    items = routed_items(pcb)
    wanted = set(nets)
    # The board the router starts from and its session goes back into:
    # without the loose routing (fresh) or the named nets' copper, and with
    # every other net's held where it is.
    if fresh:
        gone = [i for i in items if not i.locked]
    else:
        gone = [i for i in items if i.net in wanted and not i.locked]
    held = [i for i in items if wanted and i.net not in wanted and not i.locked]
    start: list[Remove | Lock] = []
    if gone:
        start.append(Remove(tuple(i.uuid for i in gone)))
    if held:
        start.append(Lock(tuple(i.uuid for i in held)))
    # The router's copy only, never the board: KiCad's export writes every
    # rule area as a copper keep-out, so one that lets tracks and vias
    # through (a parts keep-out over an FPC corridor) would keep the router
    # out (MRBP v3, 2026-10-15). And a route of named nets leaves out the
    # outer pours: filled, they left a net added late no room, and they
    # refill round its tracks afterwards (dyad.ink main, 2026-10-03).
    outer = {"F.Cu", "B.Cu", "F&B.Cu", "*.Cu"}
    unseen = [
        z.uuid
        for z in design.zone_outlines
        if (z.is_keepout and not {"tracks", "vias"} & z.forbids)
        or (wanted and not z.is_keepout and outer & set(z.layers))
    ]
    backend = select()

    def apply(copy: Path, edits: list) -> None:
        # Straight to the backend, not _run: a copy is not refilled.
        from kforge.board.edits import to_json

        if edits:
            backend.run({"pcb": str(copy), "edits": to_json(edits)}, "apply")

    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        dsn, ses = work / "board.dsn", work / "board.ses"
        given = _copy_board(pcb, work / "router")
        apply(given, start + ([Remove(tuple(unseen))] if unseen else []))
        backend.run({"pcb": str(given), "dsn": str(dsn)}, "export_dsn")
        # The tracks as the router's copy has them: what is held, locked.
        kept = [dataclasses.replace(i, locked=True) if i in held else i for i in items]
        dsn.write_text(_router_input(dsn.read_text(), design, edge, kept))
        try:
            r = subprocess.run(
                _freerouting_command(java, jar, dsn, ses, passes=passes),
                capture_output=True, text=True, check=False, timeout=timeout_s,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise ForgeError(
                f"Freerouting was still running after {timeout_s} s and was "
                "stopped; the board is unchanged"
            ) from None
        if r.returncode != 0 or not ses.exists():
            raise ForgeError(
                f"Freerouting failed: {(r.stderr or r.stdout).strip()[-800:]}"
            )
        summary = [
            ln for ln in r.stdout.splitlines() if "completed" in ln or "unrouted" in ln
        ]
        routed = _copy_board(pcb, work / "routed")
        apply(routed, start)
        before = {i.uuid for i in routed_items(routed)}
        # The new tracks' ids follow from the board and the step, as when
        # one pcbnew run did the whole import (_swig39._seed).
        backend.run(
            {"pcb": str(routed), "ses": str(ses), "seed_pcb": str(pcb),
             "seed_step": "ses"},
            "import_ses",
        )  # fmt: skip
        after = routed_items(routed)
        dropped = set()
        if wanted:
            # KiCad keeps locked copper through the import, as the same
            # items: let go what was held for the router, and keep of the
            # router's own copper only the nets asked for.
            ids = {i.uuid for i in held}
            extra = [i for i in after if i.uuid not in before and i.net not in wanted]
            dropped = {i.net for i in extra}
            follow: list[Remove | Lock] = []
            if ids:
                follow.append(
                    Lock(tuple(i.uuid for i in after if i.uuid in ids), False)
                )
            if extra:
                follow.append(Remove(tuple(i.uuid for i in extra)))
            apply(routed, follow)
            after = routed_items(routed)
        _put_back(routed, pcb)
    if "(zone" in pcb.read_text():
        refill_zones(pcb)
    routed_nets = sorted(wanted) or sorted(
        {land.net for p in design.parts.values() for land in p.lands if land.net}
    )
    closed, still_open = _close_open_pads(pcb, routed_nets)
    if closed:
        after = routed_items(pcb)
    log = summary[-3:]
    if dropped:
        log.append(
            "not asked for, so not kept: the router's copper on "
            + ", ".join(sorted(dropped))
        )
    return RouteReport(
        tracks=sum(i.kind == "segment" for i in after),
        vias=sum(i.kind == "via" for i in after),
        log="\n".join(log),
        inside_edge=router.pads_inside_edge(design, edge),
        complete=complete,
        closed=closed,
        still_open=still_open,
    )


def route_grid(
    pcb: Path,
    *,
    repo: Path,
    passes: int | None = None,
    fresh: bool = False,
    nets: Sequence[str] = (),
    progress: Callable[[str], None] | None = None,
) -> RouteReport:
    """Route pcb with kforge's own grid router (kforge.board.grid_router),
    for small dense boards, and write the result into it.

    `fresh` and `nets` mean what they mean to route: fresh deletes every
    unlocked track and via first; nets routes only those, after deleting
    their unlocked copper, and a named net with nothing unconnected is
    left as it is. Everything else on the board stays and is an obstacle.
    The router reads its settings from the board's [board.grid_route] in
    repo's kforge.toml, and the board's rules from its project file.

    The board is written once, after the router has answered: a router
    that refuses leaves it as it was. A net the router could not route,
    or could not clear of every other, is left out and named in
    still_open. The grid's clearances are conservative, but it reads no
    custom .kicad_dru rules: KiCad's DRC, through the layout gates, has
    the last word."""
    from kforge.board import router
    from kforge.board.clearance import Copper
    from kforge.board.edits import AddTrack, AddVia, Remove, routed_items, to_json
    from kforge.board.grid_router import TABLE, grid_config, plan_grid_route
    from kforge.config import board_config, board_names
    from kforge.model.from_pcb import load_pcb

    pcb = Path(pcb).resolve()
    nets = list(nets)
    if nets and fresh:
        raise ForgeError(
            "--fresh deletes every unlocked track, and --net keeps all but "
            "its own nets: pass one or the other"
        )
    complete: list[str] = []
    if nets:
        _require(pcb, nets=nets)
        complete = _whole_nets(pcb, nets)
        nets = [n for n in nets if n not in complete]
        if not nets:
            items = routed_items(pcb)
            return RouteReport(
                tracks=sum(i.kind == "segment" for i in items),
                vias=sum(i.kind == "via" for i in items),
                log="",
                complete=complete,
                ran=False,
            )
    config = grid_config(board_config(repo, board_names(repo, pcb)).get(TABLE))
    items = routed_items(pcb)
    wanted = set(nets)
    if fresh:
        gone = [i for i in items if not i.locked]
    else:
        gone = [i for i in items if i.net in wanted and not i.locked]
    copper = Copper(pcb)
    ids = {i.uuid for i in gone}
    for item in [i for i in copper.items if i.uuid in ids and i.kind != "pad"]:
        copper.replace(item, None)
    plan = plan_grid_route(copper, config, nets or None, passes, progress)
    edits: list = [Remove(tuple(i.uuid for i in gone))] if gone else []
    edits += [AddTrack(t.start, t.end, t.width, t.layer, t.net) for t in plan.tracks]
    edits += [AddVia(v.at, v.width, v.drill, v.net, layers=v.layers) for v in plan.vias]
    if edits:
        _run({"pcb": str(pcb), "edits": to_json(edits), "seed_step": "grid"}, "apply")
    after = routed_items(pcb)
    return RouteReport(
        tracks=sum(i.kind == "segment" for i in after),
        vias=sum(i.kind == "via" for i in after),
        log="\n".join(plan.log[-3:]),
        inside_edge=router.pads_inside_edge(load_pcb(pcb), _edge_clearance_mm(pcb)),
        complete=complete,
        ran=bool(edits or plan.unrouted),
        still_open=[plan.unrouted[n] for n in sorted(plan.unrouted)],
    )


def _close_open_pads(pcb: Path, nets: list[str]) -> tuple[list[str], list[str]]:
    """Close what the router left open on nets with one straight stub a
    pad, where the stub keeps every rule (kforge.board.close_plan, which
    names the Freerouting 2.4.1 fault this works round), and hold each
    stub to KiCad's DRC as stitch and fanout do (_checked): one a new
    finding names, or that could have made a neck, comes out again.
    Returns the pads closed and the pads still open. A board kforge cannot
    read that way is left as the router left it, its open pads unnamed."""
    from kforge.board.close_plan import plan_close
    from kforge.board.edits import to_json

    try:
        plan = plan_close(pcb, nets)
    except ForgeError:
        return [], []
    still_open = list(plan.open)
    if not plan.edits:
        return [], still_open
    before = _before(pcb, {g["net"] for g in plan.added})
    _run(
        {"pcb": str(pcb), "edits": to_json(plan.edits), "seed_step": "close"},
        "apply",
    )
    result = {"vias": 0, "tracks": len(plan.added), "unplaced": [], "added": plan.added}
    report = _checked(pcb, result, before)
    refused = {u.removesuffix(" (DRC)") for u in report.unplaced}
    closed = [g["label"] for g in plan.added if g["label"] not in refused]
    return closed, still_open + sorted(refused)


def _whole_nets(pcb: Path, nets: list[str]) -> list[str]:
    """Of nets, those with nothing unconnected: all their copper is one
    cluster of the ratsnest, as kforge.board.connectivity reads the board
    (zones as last filled). None when the board's copper cannot be read
    that way, so every net is routed as asked."""
    from kforge.board.clearance import Copper
    from kforge.board.connectivity import clusters

    try:
        found = clusters(Copper(pcb), nets)
    except ForgeError:
        return []
    return [n for n in nets if sum(c.in_ratsnest for c in found[n]) == 1]


# ---------------------------------------------------------------- stitch


def stitch(
    pcb: Path,
    nets: list[str],
    *,
    clearance_mm: float | None = None,
    via_drill_mm: float | None = None,
    via_pad_mm: float | None = None,
    track_mm: float | None = None,
    search_mm: float = 3.0,
    pads: Sequence[str] = (),
    in_pads: Sequence[str] = (),
    have_mm: float = 1.0,
) -> StitchReport:
    """Join a plane net's stranded copper to its plane with vias.

    kforge reads which of each net's copper is joined, as KiCad's
    connectivity joins it (kforge.board.connectivity): every cluster but
    the plane's, the one with the most pour, is stranded. From its first
    pad or track end, a via goes as near as KiCad's DRC would pass it (the
    board's own clearances, hole, edge and rule-area rules), its ring clear
    of every SMD pad, joined by a short track; then every outer-layer pour
    island of
    those nets that holds no via gets one. Zones are refilled. Routers
    leave exactly this undone: they treat a plane net as connected by the
    plane and never drop the via. clearance_mm, when given, is a floor on
    every copper clearance, on top of the board's rules. Each via and
    track takes its own net's class via and track width, as the router and
    DRC take them, unless a size is given for every net.

    `pads` ("REF:PAD") are pads that are connected but sit too far from the
    plane, a converter's ground return above all: each gets a via of its own
    beside it, unless one of its net already lies within have_mm of the pad.
    `in_pads` puts a via at the centre of every pad with that number (an
    exposed pad's thermal vias), only on a board declared plugged and capped.

    Every exposed pad PCB-PLACE flags with no via (kforge.gates.pcb_place
    .exposed_pads_without_a_via, the gate's own rule) on one of `nets` gets
    a via of its net at its centre, only on a board declared plugged and
    capped (as for in_pads); on any other each such pad is reported
    unplaced, with that reason. A pad narrower than the via is reported,
    not filled. Those that got one are in the report's in_exposed_pads.

    kforge decides every via and track from its own reading of the board
    (kforge.board.stitch_plan); the backend only adds them, and kicad-cli
    fills the pours. KiCad's DRC checks the reading, and stitch refuses
    where the two disagree on what is joined. After the refill, a via or
    track a new spacing finding names, or that could have made a new neck
    kforge finds (kforge.board.connection_width), is taken out again and
    reported unplaced; see _checked.
    """
    from kforge.board.connectivity import check_against_drc
    from kforge.board.edits import to_json
    from kforge.board.stitch_plan import EXPOSED, plan_islands, plan_stitch, stranded
    from kforge.kicad import DRC_EXTENDED_ERROR_LIMIT, drc_json

    pcb = Path(pcb).resolve()
    _require(pcb, nets=nets)
    if (via_pad_mm is None) != (via_drill_mm is None):
        raise ForgeError("stitch: give a via's pad and drill both, or neither")
    # Which copper is stranded is kforge's reading of the board, the same
    # every run; KiCad's DRC names either end of a missing connection, in
    # any order, from run to run, so it only checks that reading.
    targets, found = stranded(pcb, list(nets))
    check_against_drc(found, drc_json(pcb), DRC_EXTENDED_ERROR_LIMIT)
    for kind, named in (("near_pad", pads), ("in_pad", in_pads)):
        for spec in named:
            ref, sep, number = spec.partition(":")
            if not sep or not ref or not number:
                raise ForgeError(f"stitch: pad {spec!r} is not REF:PAD")
            targets.append({"kind": kind, "ref": ref, "pad": number})
    from kforge.gates.pcb_place import exposed_pads_without_a_via
    from kforge.model.from_pcb import load_pcb
    from kforge.model.vias import absolute_pad_center

    _, bare = exposed_pads_without_a_via(load_pcb(pcb))
    for part, land in bare:
        if land.net in nets:
            x, y = absolute_pad_center(part, land)
            targets.append(
                {"kind": "exposed_pad", "ref": part.ref, "pad": land.number,
                 "x": x, "y": y, "min_side": min(land.size_x_mm, land.size_y_mm)}
            )  # fmt: skip
    # Each net's class via and track unless given: a fixed 0.40 mm via
    # broke a board's 0.45 mm minimum (ICARUS Rev A.2, 2026-10-06), and a
    # fixed 0.25 mm track a narrower class's connection width (dyad.ink).
    via = None
    if via_pad_mm is not None and via_drill_mm is not None:
        via = (round(via_pad_mm * 1e6), round(via_drill_mm * 1e6))
    track = None if track_mm is None else round(track_mm * 1e6)
    floor_nm = round(clearance_mm * 1e6) if clearance_mm is not None else 0
    before = _before(pcb, nets)
    plan = plan_stitch(
        pcb, targets, via, track, round(search_mm * 1e6), round(have_mm * 1e6),
        floor_nm,
    )  # fmt: skip
    if plan.edits:
        # The new items get ids that follow from the board and the step
        # (_swig39._seed, ipc.named); kicad-cli refills the pours after.
        _run(
            {"pcb": str(pcb), "edits": to_json(plan.edits), "seed_step": "stitch"},
            "apply",
        )
    elif "(zone" in pcb.read_text():
        refill_zones(pcb)
    # Pour islands, as the refill left them, with no via of their own.
    islands = plan_islands(pcb, list(nets), via, floor_nm)
    if islands.edits:
        _run(
            {"pcb": str(pcb), "edits": to_json(islands.edits),
             "seed_step": "stitch-islands"},
            "apply",
        )  # fmt: skip
    added = plan.added + islands.added
    result = {
        "vias": sum(1 for g in added if g["via"]),
        "tracks": sum(1 for g in added if g["track"]),
        "unplaced": plan.unplaced,
        "added": added,
    }
    report = _checked(pcb, result, before)
    report.in_exposed_pads = [
        label
        for label in (
            g["label"].removesuffix(EXPOSED)
            for g in added
            if g["label"].endswith(EXPOSED)
        )
        if f"{label}{EXPOSED} (DRC)" not in report.unplaced
    ]
    return report


# DRC findings a via or track kforge added must never cause.
SPACING = (
    "clearance",
    "hole_clearance",
    "hole_to_hole",
    "shorting_items",
    "connection_width",
    "tracks_crossing",
    "copper_edge_clearance",
)

# What _checked takes an item stitch or fanout added out for: a spacing
# finding, or a mask opening it bridged (a via's own, where it is not
# tented). widen and fixvias go by SPACING alone.
CHECKED = SPACING + ("solder_mask_bridge",)


# How near a group must come to an item a spacing finding names to be the
# one named: KiCad's report gives positions to the micron, and names a
# track by a point on it and a via by its centre.
HIT_NM = 1_000


def _within(px: float, py: float, group: dict, reach_nm: int) -> bool:
    """Whether the group's via or track comes within reach_nm of the point
    (mm)."""
    from kforge.board.clearance import _point_sq

    p = (round(px * 1e6), round(py * 1e6))
    reach2 = reach_nm * reach_nm
    if group["via"]:
        vx, vy = group["via"]
        if (vx - p[0]) ** 2 + (vy - p[1]) ** 2 <= reach2:
            return True
    if group["track"]:
        ax, ay, bx, by = group["track"]
        if _point_sq((ax, ay), (bx, by), p) <= reach2:
            return True
    return False


def _remove(pcb: Path, groups: list[dict], *, keep_ties: bool = False) -> dict:
    """Take out groups a DRC check flagged: each a via (its centre, in nm,
    matched within 1 um since a DRC report gives millimetres), a straight
    track (its two ends, exactly), or any item by its uuid.

    With keep_ties, a via goes only if the board is no less connected
    without it: DRC can call a via dangling when some pour hangs from it,
    and removing it leaves a pad open on a board every command then
    reports as fine. Connection is counted by KiCad's own DRC with the
    pours filled afresh, the same on KiCad 10 and 11. Returns the vias
    kept, as [x, y] in mm."""
    from kforge.board.edits import Remove, routed_items, to_json
    from kforge.kicad import drc_json

    vias = [tuple(g["via"]) for g in groups if g.get("via")]
    tracks = {tuple(g["track"]) for g in groups if g.get("track")}
    uuids = {g["uuid"] for g in groups if g.get("uuid")}
    held, gone = [], []
    for i in routed_items(pcb):
        via_hit = (
            i.kind == "via"
            and i.at is not None
            and any(
                abs(i.at[0] - x) <= 1000 and abs(i.at[1] - y) <= 1000 for x, y in vias
            )
        )
        track_hit = i.kind == "segment" and i.ends in tracks
        if via_hit and keep_ties:
            held.append(i)
        elif via_hit or track_hit or i.uuid in uuids:
            gone.append(i)

    def take(items) -> None:
        if items:
            edits = to_json([Remove(tuple(i.uuid for i in items))])
            _run({"pcb": str(pcb), "edits": edits}, "apply")

    def unconnected() -> int:
        return len(drc_json(pcb, refill=True).get("unconnected_items", []))

    if not held:
        take(gone)
        return {"kept": []}
    before = unconnected()
    files = [pcb, pcb.with_suffix(".kicad_pro")]
    take(gone)
    kept: list[list[float]] = []

    def settle(vias: list) -> None:
        # Taking a via out never connects anything, so the count only grows
        # as vias go: a batch that leaves it no higher can all go together,
        # which gives the same vias as taking them one at a time, in order,
        # with a DRC run for each batch instead of each via.
        if not vias:
            return
        saved = {f: f.read_bytes() for f in files if f.exists()}
        take(vias)
        if unconnected() <= before:
            return
        for f, data in saved.items():
            f.write_bytes(data)
        if len(vias) == 1:
            x, y = vias[0].at or (0, 0)
            kept.append([round(x / 1e6, 4), round(y / 1e6, 4)])
            return
        half = len(vias) // 2
        settle(vias[:half])
        settle(vias[half:])

    settle(sorted(held, key=lambda v: v.at or (0, 0)))
    return {"kept": kept}


def _cut_off(pcb: Path) -> set[tuple[int, int]]:
    """Where, in nm, the pads and tracks are that DRC finds unconnected:
    each end of a missing connection but a zone, whose position is any
    point of it."""
    from kforge.kicad import drc_json

    return {
        (round(item["pos"]["x"] * 1e6), round(item["pos"]["y"] * 1e6))
        for v in drc_json(pcb).get("unconnected_items", [])
        for item in v["items"]
        if "pos" in item and not item.get("description", "").startswith("Zone")
    }


def _spacing_findings(
    report: dict, types: tuple[str, ...] = SPACING
) -> list[list[tuple[float, float]]]:
    """Each spacing finding in a DRC report (or each of `types`), as the
    positions (mm) of the items it names, zones aside: KiCad places a zone
    at any point of it. connection_width is left out: a neck's finding
    names a different few of the items near it from run to run, so the
    steps go by the necks kforge finds itself (_necks_made)."""
    return [
        [
            (round(item["pos"]["x"], 3), round(item["pos"]["y"], 3))
            for item in v["items"]
            if "pos" in item and not item.get("description", "").startswith("Zone")
        ]
        for v in report.get("violations", [])
        if v["type"] in types and v["type"] != "connection_width"
    ]


def _spacing_spots(pcb: Path) -> set[tuple[float, float]]:
    from kforge.kicad import drc_json

    return {s for f in _spacing_findings(drc_json(pcb)) for s in f}


def _checked_spots(pcb: Path) -> set[tuple[float, float]]:
    """Where the findings _checked goes by already are, before a step."""
    from kforge.kicad import drc_json

    return {s for f in _spacing_findings(drc_json(pcb), CHECKED) for s in f}


@dataclass
class _Before:
    """The board before a step, as the check after it compares: the spots
    of the findings already there (_checked_spots), kforge's necks on the
    nets the step can change, those nets, and the files to put back if
    KiCad's report cannot be squared with kforge's necks."""

    spots: set[tuple[float, float]]
    necks: Found
    nets: set[str]
    files: dict[Path, bytes]


def _before(pcb: Path, nets, *, spots: bool = True) -> _Before:
    """_Before for a step on `nets`: a neck can come in their copper, or in
    a pour of any net the step's copper cuts into. Read from a copy with
    its pours filled afresh, as the board after the step will be: a fill
    saved by an older KiCad, or before the last edit, has necks of its own
    a step did not make (ICARUS rev A: two of five moved by a refill
    alone). With spots false, the findings are not read."""
    from kforge.board import connection_width as cw

    nets = set(nets) | cw.zone_nets(pcb)
    files = {
        f: f.read_bytes() for f in (pcb, pcb.with_suffix(".kicad_pro")) if f.exists()
    }
    with tempfile.TemporaryDirectory() as td:
        copy = Path(td) / pcb.name
        for f in (pcb, *(pcb.with_suffix(e) for e in (".kicad_pro", ".kicad_dru"))):
            if f.exists():
                shutil.copyfile(f, Path(td) / f.name)
        if "(zone" in files[pcb].decode(errors="replace"):
            refill_zones(copy)
        found = _checked_spots(copy) if spots else set()
        return _Before(found, cw.necks(copy, nets), nets, files)


def _necks_made(pcb: Path, report: dict, before: _Before) -> list:
    """The necks on before's nets that were not on the board before the step,
    as kforge finds them. KiCad's report (DRC run on the board as it is now)
    is the cross-check: a connection_width finding none of kforge's necks
    accounts for puts the board back as it was and refuses, as kforge
    would otherwise decide on copper it does not see as KiCad does."""
    from kforge.board import connection_width as cw
    from kforge.board.copper import _Board

    violations = report.get("violations", [])
    found = cw.necks(pcb, before.nets | cw.drc_nets(violations))
    missed = []
    if any(v.get("type") == "connection_width" for v in violations):
        missed = cw.unexplained(violations, found, _Board(pcb).aliases)
    if missed:
        for f, data in before.files.items():
            f.write_bytes(data)
        raise ForgeError(
            "KiCad's DRC reports a neck kforge does not find ("
            + "; ".join(missed)
            + "), so kforge cannot tell what made it; the board is as it was"
        )
    return [n for n in cw.new_necks(found, before.necks) if n.net in before.nets]


def _checked(pcb: Path, result: dict, before: _Before) -> StitchReport:
    """Hold everything stitch or fanout added to the board as KiCad checks
    it: a group (a via and its track) is taken out again and reported
    unplaced when a new CHECKED finding names it, or when it comes near
    enough to a new neck to have made it (connection_width.near, within
    fill_reach). The neck is kforge's own, the same every run; the items a
    finding names are those two items KiCad found apart, which do not
    change. Findings and necks on the board beforehand are not kforge's."""
    from kforge.board import connection_width as cw
    from kforge.kicad import drc_json

    added = result.pop("added")
    report = drc_json(pcb)
    spots = [
        s
        for f in _spacing_findings(report, CHECKED)
        if any(s not in before.spots for s in f)
        for s in f
    ]
    bad = [g for g in added if any(_within(x, y, g, HIT_NM) for x, y in spots)]
    made = _necks_made(pcb, report, before)
    if made:
        reach = cw.fill_reach(pcb)
        bad += [
            g for g in added if g not in bad and any(cw.near(g, n, reach) for n in made)
        ]
    if bad:
        _remove(pcb, bad)
        result["vias"] -= sum(1 for g in bad if g["via"])
        result["tracks"] -= sum(1 for g in bad if g["track"])
        result["unplaced"] += [f"{g['label']} (DRC)" for g in bad]
    return StitchReport(**result)


def fanout(
    pcb: Path,
    refs: list[str],
    *,
    nets: list[str] | None = None,
    width_mm: float | None = None,
    length_mm: float = 0.4,
    via: bool = True,
    clearance_mm: float | None = None,
    via_drill_mm: float | None = None,
    via_pad_mm: float | None = None,
    to_pour: bool = False,
    reach_mm: float = 3.0,
) -> StitchReport:
    """Fan out the pads of tight parts before routing: from each SMD pad on
    a net (only `nets`, if given), a stub along the pad's escape
    direction, ending in a via when `via`: straight out where it fits,
    else angled away from the middle of the row, a dogbone. Stubs and vias
    are locked, so Freerouting keeps them and unroute leaves them.

    Each stub takes its net's class track width and each via its net's
    class via, as the router and DRC take them, unless a size is given
    here for every net: a fixed 0.40/0.20 via came out under a board's
    0.45 mm minimum (MRBP v3, 2026-10-15). clearance_mm, when given, is a
    floor on every copper clearance, on top of the board's rules.

    With to_pour, each pad is joined to its own net's pour (a
    kforge:pour zone) instead: a lead length_mm straight out, then straight
    on to the nearest point inside the pour within reach_mm that fits,
    with a via there when the pour is on another layer. The router left
    such short links to a fine-pitch part's pour unjoined in some runs and
    not others (dyad.ink Rev B, 2026-12-13); drawn here and locked, they
    are the same every run. A pad it cannot join is reported with the
    reason.

    kforge decides every stub and via from its own reading of the board
    (kforge.board.fanout_plan, on kforge.board.clearance: the clearances,
    hole, edge and rule-area rules KiCad applies); the backend only adds
    them, and kicad-cli fills the pours. After the refill, a stub or via a
    new spacing finding names, or that could have made a new neck, is
    taken out again and reported unplaced; see _checked."""
    from kforge.board.edits import to_json
    from kforge.board.fanout_plan import plan_fanout

    pcb = Path(pcb).resolve()
    _require(pcb, nets=nets or (), refs=refs)

    def nm(mm: float | None) -> int | None:
        return None if mm is None else round(mm * 1e6)

    plan = plan_fanout(
        pcb, list(refs), list(nets or []), width=nm(width_mm),
        via_size=(nm(via_pad_mm), nm(via_drill_mm)), length=round(length_mm * 1e6),
        via=via, to_pour=to_pour, reach_mm=reach_mm, floor_nm=nm(clearance_mm) or 0,
    )  # fmt: skip
    before = _before(pcb, {g["net"] for g in plan.added})
    if plan.edits:
        # The new items get ids that follow from the board and the step
        # (_swig39._seed, ipc.named); kicad-cli refills the pours after.
        _run(
            {"pcb": str(pcb), "edits": to_json(plan.edits), "seed_step": "fanout"},
            "apply",
        )
    elif "(zone" in pcb.read_text():
        refill_zones(pcb)
    result = {
        "vias": sum(1 for g in plan.added if g["via"]),
        "tracks": sum(1 for g in plan.added if g["track"]),
        "unplaced": plan.unplaced,
        "added": plan.added,
    }
    return _checked(pcb, result, before)


def join(
    pcb: Path,
    src: str,
    dst: str,
    *,
    mirror: bool = False,
    lead_mm: float = 1.0,
    width_mm: float | None = None,
    layer: str = "F.Cu",
    pads: list[str] | None = None,
) -> StitchReport:
    """Connect pad n of src to pad n of dst, or to pad N+1-n with mirror,
    each with three tracks on one layer: straight out of each pad towards
    the other part for lead_mm, then straight across. This is a single-layer
    flex: the strip cannot reorder its conductors, so each pair is its own
    run, where an autorouter joins a multi-pin net as a tree and crosses.
    Raises ForgeError if the two parts' numbered pads differ in count or a
    pair's pads are on different nets. pads limits it to those numbers of
    src, for a part whose other pads belong to a pour (a coaxial
    receptacle's ground). Each track takes its net's class track width
    unless width_mm is given, which may not be under the board's minimum.
    kforge decides the tracks (kforge.board.join_plan); the backend only
    adds them."""
    from kforge.board.edits import to_json
    from kforge.board.join_plan import plan_join

    pcb = Path(pcb).resolve()
    if src == dst:
        raise ForgeError(f"join needs two parts; {src} was given as both")
    _require(pcb, refs=(src, dst))
    edits = plan_join(
        pcb, src, dst, mirror=mirror, lead=round(lead_mm * 1e6),
        width=None if width_mm is None else round(width_mm * 1e6),
        layer=layer, pads=pads,
    )  # fmt: skip
    # The new tracks get ids that follow from the board and the step.
    _run({"pcb": str(pcb), "edits": to_json(edits), "seed_step": "join"}, "apply")
    return StitchReport(vias=0, tracks=len(edits), unplaced=[])


@dataclass
class UnrouteReport:
    tracks: int  # left on the board
    vias: int
    removed_tracks: int
    removed_vias: int


def unroute(
    pcb: Path, *, everything: bool = False, nets: list[str] | None = None
) -> UnrouteReport:
    """Delete every unlocked track and via; locked fanout stays unless
    everything=True, which a new placement needs. With nets, only those nets'
    tracks and vias go, locked ones included: moving one connector then
    costs only its own routing."""
    from kforge.board.edits import Remove, routed_items, to_json

    pcb = Path(pcb).resolve()
    _require(pcb, nets=nets or ())
    wanted = set(nets or ())
    items = routed_items(pcb)
    goes = [
        i for i in items if (i.net in wanted if wanted else everything or not i.locked)
    ]
    if goes:
        edits = [Remove(tuple(i.uuid for i in goes))]
        _run({"pcb": str(pcb), "edits": to_json(edits)}, "apply")
    left = [i for i in items if i not in goes]
    vias = sum(i.kind == "via" for i in left)
    gone_vias = sum(i.kind == "via" for i in goes)
    return UnrouteReport(
        vias=vias,
        tracks=len(left) - vias,
        removed_vias=gone_vias,
        removed_tracks=len(goes) - gone_vias,
    )


def clean(pcb: Path) -> StitchReport:
    """Delete every via and track KiCad's DRC reports as dangling, locked or
    not.

    KiCad's own "Cleanup Tracks & Vias" skips locked items, so a fanout via
    the router never used would survive it. The stub it sat on stays unless
    DRC calls it dangling too, as it does the stubs a moved part leaves.

    Two things keep it from taking a via the board needs. The pours are
    filled before DRC is asked, since a pour changed after the last fill is
    not there for it and a via into that pour looks tied on one layer only.
    And a via whose removal leaves more of the board unconnected is put
    back and reported in `kept`: it was some pour's only tie to its net,
    whatever DRC called it.
    """
    from kforge.kicad import drc_json

    pcb = Path(pcb).resolve()
    groups, tracks = [], 0
    for v in drc_json(pcb, refill=True).get("violations", []):
        for item in v["items"]:
            desc = item.get("description", "")
            if v["type"] == "via_dangling" and desc.startswith("Via"):
                via = [round(item["pos"]["x"] * 1e6), round(item["pos"]["y"] * 1e6)]
                groups.append({"via": via, "track": None, "label": "dangling via"})
            elif v["type"] == "track_dangling" and desc.startswith("Track"):
                groups.append(
                    {"via": None, "track": None, "uuid": item["uuid"],
                     "label": "dangling track"}
                )  # fmt: skip
                tracks += 1
    kept: list[str] = []
    if groups:
        done = _remove(pcb, groups, keep_ties=True)
        kept = [f"{x:g}, {y:g}" for x, y in done.get("kept", [])]
    return StitchReport(
        vias=len(groups) - tracks - len(kept), tracks=tracks, unplaced=[], kept=kept
    )


@dataclass
class LabelReport:
    placed: int
    fab: list[str]  # references moved to the Fab layer: no clear spot


def labels(
    pcb: Path,
    *,
    height_mm: float = 1.0,
    thickness_mm: float = 0.15,
    gap_mm: float = 0.15,
    edge_mm: float = 0.3,
) -> LabelReport:
    """Put every reference label where it clears each pad's mask opening,
    all other silkscreen, the labels already placed and the board edge by
    gap_mm (edge_mm to the edge), trying spots around its part, larger parts
    first and parts out of the BOM (a fiducial, a test pad) last. A spot nearer another part's pad than the label's own is passed
    over: there the label would name the wrong part. A label that fits
    nowhere goes to the Fab layer, so it stays on the assembly drawing. The defaults are JLCPCB's minimum legible text:
    1.0 mm high, 0.15 mm stroke.
    """
    from kforge.board.backend import select
    from kforge.board.edits import SetLabel, to_json
    from kforge.board.label_plan import labels_on, plan_labels
    from kforge.board.layout import _nm

    pcb = Path(pcb).resolve()
    # Decided here, from kforge's own reading of the board; the backend
    # only sets each label where the plan says.
    planned = plan_labels(
        pcb, height_mm=height_mm, thickness_mm=thickness_mm, gap_mm=gap_mm,
        edge_mm=edge_mm,
    )  # fmt: skip
    height, thickness = _nm(height_mm), _nm(thickness_mm)
    edits = [
        SetLabel(p.uuid, p.layer, p.at[0], p.at[1], p.angle, height, thickness)
        for p in planned.labels
    ]
    before = pcb.read_bytes()
    backend = select()
    # Ids KiCad gives anything it adds on loading follow from the board and
    # this step, as when the step ran whole in pcbnew (_swig39._seed).
    backend.run(
        {"pcb": str(pcb), "edits": to_json(edits), "seed_step": "labels"}, "apply"
    )
    # The labels as saved, against the plan: KiCad 11.0.0-rc1 drops a
    # footprint text's angle set through its API, and saves without a word.
    found = labels_on(pcb)
    wrong = []
    for e in edits:
        got = found.get(e.uuid)
        if (
            got is None
            or got[0] != e.layer
            or abs(got[1][0] - e.x) > 1
            or abs(got[1][1] - e.y) > 1
            or got[2] != e.angle % 360.0
            or got[3:] != (e.height, e.thickness, True)
        ):
            wrong.append(next(p.ref for p in planned.labels if p.uuid == e.uuid))
    if wrong:
        pcb.write_bytes(before)
        raise ForgeError(
            f"{backend.name} saved {len(wrong)} labels ({', '.join(wrong[:8])}"
            f"{', ...' if len(wrong) > 8 else ''}) not where kforge put them, so "
            f"{pcb.name} is left as it was. KiCad 11.0.0-rc1 drops a label's "
            "angle set through its API; run board labels with KiCad 10 or a "
            "later KiCad 11"
        )
    return LabelReport(placed=planned.placed, fab=planned.fab)


def fixvias(
    pcb: Path,
    *,
    clearance_mm: float | None = None,
    search_mm: float = 3.0,
    plane_nets: list[str] | None = None,
) -> StitchReport:
    """Bring every through via up to its net class's via, and move any via
    sitting in an SMD pad, whose ring reaches one on a board not declared
    for via-in-pad, that KiCad's DRC names in a spacing or size finding (a
    neck's: one near enough to a neck kforge finds for KiCad to name it), or
    that would collide where it is once grown, to the nearest spot where KiCad's DRC would pass it and its
    ring clears every SMD pad; the tracks and pads that met it are joined
    to it again. A via DRC is content with that keeps its size, or grows
    clear where it is, is never moved. A via on one of
    plane_nets with no clear spot is taken out, and stitch joins what it
    served to the plane again.

    kforge decides every change from its own reading of the board
    (kforge.board.fixvias_plan, on kforge.board.clearance: the clearances,
    hole and edge rules KiCad applies); clearance_mm, when given, is a
    floor on every copper clearance. The backend only moves, resizes and
    removes vias and adds tracks. Returns how many vias changed and any
    that found no spot."""
    from kforge.board import connection_width as cw
    from kforge.board.edits import routed_items, to_json
    from kforge.board.fixvias_plan import plan_fixvias
    from kforge.kicad import drc_json

    pcb = Path(pcb).resolve()
    # A neck's finding names a different few of the vias near it from run to
    # run (connection_width.py), so those are kforge's: every via KiCad's
    # finding could name. Every other finding names the vias it is about.
    flagged = [
        (round(item["pos"]["x"] * 1e6), round(item["pos"]["y"] * 1e6))
        for v in drc_json(pcb).get("violations", [])
        if v["type"] in SPACING + ("via_diameter", "annular_width")
        and v["type"] != "connection_width"
        for item in v["items"]
        if item.get("description", "").startswith("Via")
    ]
    via_nets = {i.net for i in routed_items(pcb) if i.kind == "via" and i.net}
    plan = plan_fixvias(
        pcb,
        flagged,
        floor_nm=round(clearance_mm * 1e6) if clearance_mm is not None else 0,
        search_nm=round(search_mm * 1e6),
        plane_nets=tuple(plane_nets or ()),
        # Any neck KiCad's search could report, whichever of a crowd of
        # them a run reports.
        necks=list(cw.necks(pcb, via_nets | cw.zone_nets(pcb)).pairs),
    )
    if plan.edits:
        _run(
            {"pcb": str(pcb), "edits": to_json(plan.edits), "seed_step": "fixvias"},
            "apply",
        )
    report = StitchReport(vias=plan.changed, tracks=0, unplaced=plan.unplaced)
    if plane_nets:
        # Vias taken out on plane nets leave pads and track ends for stitch.
        again = stitch(pcb, list(plane_nets), clearance_mm=clearance_mm)
        report.unplaced += again.unplaced
    return report


def widen(
    pcb: Path,
    nets: list[str],
    *,
    width_mm: float,
    step_mm: float = 0.05,
    clearance_mm: float | None = None,
    passes: int = 8,
) -> StitchReport:
    """Widen every straight track on `nets` to width_mm, or as near as it
    fits: each track gets the widest step below width_mm that KiCad's DRC
    would pass against the copper, holes, board edge and no-track rule
    areas around it (kforge.board.clearance: the clearances KiCad applies,
    from the board, its net classes, local overrides and custom rules), and
    never less than it had. clearance_mm, when given, is a floor on every
    copper clearance. A router leaves power nets at their class width; this
    gives a battery or supply path the copper its current needs without a
    re-route.

    kforge decides each width from its own reading of the board, and the
    backend only sets them (kforge.board.widen_plan); kicad-cli refills the
    pours. Then a widened track a new spacing finding names, or near enough
    to a new neck kforge finds to have made it (a pour neck the refill
    made; kforge.board.connection_width), steps down and is checked again;
    KiCad's DRC reporting a neck kforge does not find puts the board back
    and refuses. When the refill loses a connection, each widened
    track that narrowed a pour's channel below what it fills steps back
    until the channel opens (kforge.board.widen_plan.pour_caps), up to
    `passes` times. Any finding still left, and any connection the
    refilled pours lost, comes back as unplaced."""
    from kforge.board import connection_width as cw
    from kforge.board.edits import to_json
    from kforge.board.widen_plan import finding_caps, neck_caps, plan_widen, pour_caps
    from kforge.kicad import drc_json

    pcb = Path(pcb).resolve()
    _require(pcb, nets=nets)
    report = drc_json(pcb)
    before = {s for f in _spacing_findings(report) for s in f}
    open_before = len(report.get("unconnected_items", []))
    cut_before = _cut_off(pcb)
    necks_before = _before(pcb, nets, spots=False)
    reach = cw.fill_reach(pcb)
    width_nm = round(width_mm * 1e6)
    step_nm = round(step_mm * 1e6)
    floor_nm = round(clearance_mm * 1e6) if clearance_mm is not None else 0

    def run(caps: dict[str, dict] | None) -> list[dict]:
        edits, changed = plan_widen(pcb, nets, width_nm, step_nm, floor_nm, caps)
        if edits:
            # The stubs get the ids the old pcbnew step gave them
            # (_swig39._seed): the board it starts from, and "widen".
            _run(
                {"pcb": str(pcb), "edits": to_json(edits), "seed_step": "widen"},
                "apply",
            )
        return changed

    widened = {g["key"]: g for g in run(None)}
    # How far from a pad or track the refill cut off to look for the track
    # that cut it: twice as far each pass that wins none back, and the
    # whole board (None) once that finds nothing, or when only a pour lost
    # a piece of itself (DRC places a zone at any point of it).
    radius_nm: int | None = 2_000_000
    was_open = None
    for _ in range(passes):
        report = drc_json(pcb)
        # A new finding names the widened track it is about; a new neck,
        # which kforge finds itself, steps back every widened track that
        # could have made it.
        new = [f for f in _spacing_findings(report) if any(s not in before for s in f)]
        caps = finding_caps(list(widened.values()), new, step_nm, HIT_NM)
        made = _necks_made(pcb, report, necks_before)
        for key, cap in neck_caps(list(widened.values()), made, step_nm, reach).items():
            caps.setdefault(key, cap)
        # A pour the refill cut in two: step back what narrowed its channel.
        now_open = len(report.get("unconnected_items", []))
        if now_open > open_before:
            if radius_nm is not None and was_open is not None and now_open >= was_open:
                radius_nm *= 2
            was_open = now_open
            lost = [p for p in _cut_off(pcb) if p not in cut_before]
            if not lost:
                radius_nm = None
            while True:
                found = pour_caps(pcb, list(widened.values()), step_nm, lost, radius_nm)
                if found or radius_nm is None:
                    break
                radius_nm = radius_nm * 2 if radius_nm < 64_000_000 else None
            for key, cap in found.items():
                if key not in caps or cap["max"] < caps[key]["max"]:
                    caps[key] = cap
        if not caps:
            break
        again = run(caps)
        for key in caps:
            widened.pop(key, None)
        widened.update({g["key"]: g for g in again if g["width"] > g["orig"]})
    report = drc_json(pcb)
    unplaced = [
        f"DRC finding at {x:.2f},{y:.2f} after widening"
        for x, y in sorted({s for f in _spacing_findings(report) for s in f})
        if (x, y) not in before
    ]
    unplaced += [
        f"neck of {n.net} on {n.layer} at {n.at[0] / 1e6:.2f},{n.at[1] / 1e6:.2f}"
        " after widening"
        for n in _necks_made(pcb, report, necks_before)
    ]
    open_after = len(report.get("unconnected_items", []))
    if open_after > open_before:
        unplaced.append(
            f"{open_after - open_before} connection(s) lost in the refilled pours"
        )
    return StitchReport(vias=0, tracks=len(widened), unplaced=unplaced)


def _net_classes(pcb: Path, nets: list[str]) -> list[dict] | None:
    """Each of `nets`' net class, as the .kicad_pro beside the board defines
    it: its explicit assignment, else the first pattern it matches, else
    Default. None if there is no project file."""
    pro = pcb.with_suffix(".kicad_pro")
    if not pro.exists():
        return None
    settings = json.loads(pro.read_text()).get("net_settings", {})
    by_name = {c.get("name"): c for c in settings.get("classes", [])}
    assigned = settings.get("netclass_assignments") or {}
    patterns = settings.get("netclass_patterns") or []

    def class_of(net: str) -> str:
        if net in assigned:
            a = assigned[net]
            return a[0] if isinstance(a, list) else a
        for p in patterns:
            if fnmatch.fnmatchcase(net, p.get("pattern", "")):
                return p.get("netclass", "Default")
        return "Default"

    return [by_name.get(class_of(n), by_name.get("Default", {})) for n in nets]
