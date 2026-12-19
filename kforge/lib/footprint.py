"""The pass an imported footprint needs before a board can trust it.

One board ran these by hand for twenty easyeda2kicad footprints:

  * easyeda2kicad writes the pre-KiCad-6 `(module ...)` format, which FP-KLC
    can only half-check; kicad-cli fp upgrade rewrites it, pads unchanged.
  * It writes each 3D model path relative to the directory it ran in
    ("hardware/lib/x.3dshapes/..."), but KiCad resolves a relative path
    from the project folder, so no model loads. The path becomes
    ${KIPRJMOD}-relative to a named project folder, and only if the file
    is there.
  * Its pads are often not the maker's land. A land fact measured from the
    datasheet (kforge.facts lands) sets each pad's position and size. Fact
    pads carry no numbers, so each is matched to the nearest pad; the match
    must be one to one and close, or the footprint is a different land and
    kforge refuses rather than guess. Pad shape and corner radius are not in
    a land fact and are left as they are.

Every edit is to the footprint's own text, spliced in place; the result is
then read back by kicad-cli, and the original is restored if it cannot be.
"""

from __future__ import annotations

import math
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.facts import LandFact, load_lands
from kforge.kicad import _run
from kforge.sexpr import child_span, dump, parse, spans


@dataclass
class FootprintReport:
    upgraded: bool
    model_fixed: bool
    land: str | None  # the MPN whose land fact was applied


def _fmt(mm: float) -> str:
    v = round(mm, 6)
    return f"{v + 0.0:g}"  # + 0.0 turns -0.0 into 0


def model_paths(text: str, repo: Path, project: Path) -> str:
    """Rewrite each repo-relative model path as ${KIPRJMOD}-relative to
    `project`. A path that starts with a variable or is absolute is left."""
    for a, b in sorted(spans(text, 0, len(text), "model"), reverse=True):
        path = parse(text[a:b]).atom()
        if path.startswith("${") or os.path.isabs(path):
            continue
        target = (Path(repo) / path).resolve()
        if not target.exists():
            raise ForgeError(
                f"model {path!r} names no file under {repo}; fix the path by hand"
            )
        rel = Path(os.path.relpath(target, Path(project).resolve())).as_posix()
        at = text.index('"', a)
        close = text.index('"', at + 1) + 1
        text = text[:at] + f'"${{KIPRJMOD}}/{rel}"' + text[close:]
    return text


def _pads(text: str):
    out = []
    for a, b in spans(text, 0, len(text), "pad"):
        p = parse(text[a:b])
        at = [float(v) for v in p.need("at").atoms()]
        out.append((a, b, p.atom(), at))
    return out


def apply_land(text: str, fact: LandFact) -> str:
    """Set each pad's position and size from the land fact."""
    pads = _pads(text)
    if len(pads) != fact.pad_count:
        raise ForgeError(
            f"footprint has {len(pads)} pads, the land fact ({fact.source}) "
            f"{fact.pad_count}"
        )
    taken: dict[int, tuple[float, float, float, float]] = {}
    for fx, fy, sx, sy in fact.pads:
        free = [i for i in range(len(pads)) if i not in taken]
        i = min(free, key=lambda i: math.dist((fx, fy), pads[i][3][:2]))
        if math.dist((fx, fy), pads[i][3][:2]) >= min(sx, sy) / 2:
            raise ForgeError(
                f"no pad near the land fact's pad at ({_fmt(fx)}, {_fmt(fy)}): "
                "this footprint is a different land, not one to correct"
            )
        taken[i] = (fx, fy, sx, sy)
    for i in sorted(taken, key=lambda i: pads[i][0], reverse=True):
        a, b, number, at = pads[i]
        fx, fy, sx, sy = taken[i]
        turn = (at[2] if len(at) > 2 else 0.0) % 180
        if turn not in (0.0, 90.0):
            raise ForgeError(f"pad {number} is turned {turn:g} degrees; set it by hand")
        if turn == 90.0:  # a pad's size is along its own axes
            sx, sy = sy, sx
        pad = text[a:b]
        rot = f" {_fmt(at[2])}" if len(at) > 2 else ""
        for head, value in (
            ("at", f"{_fmt(fx)} {_fmt(fy)}{rot}"),
            ("size", f"{_fmt(sx)} {_fmt(sy)}"),
        ):
            s = child_span(pad, 0, len(pad), head)
            if s is None:
                raise ForgeError(f"pad {number} has no ({head} ...)")
            pad = pad[: s[0]] + f"({head} {value})" + pad[s[1] :]
        text = text[:a] + pad + text[b:]
    return text


# The newest footprint file version KiCad 10 loads: the (version ...) of its
# own stock library (footprints/*.pretty/*.kicad_mod, KiCad 10.0.9). KiCad
# 10.0.9 refuses a file stamped newer ("Unable to load library"); KiCad 11
# loads this one too.
KICAD10_FOOTPRINT_VERSION = 20260206


def bare_footprint_text(text: str) -> str:
    """The footprint as a bare (footprint ...) file that KiCad 10 and 11
    both load. KiCad 11 writes (kicad_footprint_lib (version ..) (generator
    ..) (footprint ..)), which 10 cannot load: the wrapper's version and
    generator move into the footprint, after its name and in the order 10
    writes them, unless it has its own. A version newer than KiCad 10's
    (KICAD10_FOOTPRINT_VERSION) is lowered to it, since 10 refuses a newer
    file; an older or equal one is kept. A file that needs neither change is
    returned as it is."""
    from kforge.model.footprint_lib import footprint_node

    root = parse(text)
    if root.head not in ("kicad_footprint_lib", "footprint"):
        return text
    fp = footprint_node(root)
    changed = root is not fp
    if changed:
        moved = [
            n
            for head in ("version", "generator", "generator_version")
            if (n := root.first(head)) is not None and fp.first(head) is None
        ]
        at = next(i for i, x in enumerate(fp.items) if not isinstance(x, str))
        fp.items[at:at] = moved
    version = fp.first("version")
    if (
        version is not None
        and version.atoms()
        and version.atom().isdigit()
        and int(version.atom()) > KICAD10_FOOTPRINT_VERSION
    ):
        version.items = [str(KICAD10_FOOTPRINT_VERSION)]
        changed = True
    return dump(fp) + "\n" if changed else text


def _upgraded(fp: Path) -> str:
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "in.pretty"
        src.mkdir()
        shutil.copy(fp, src / fp.name)
        out = Path(td) / "out.pretty"
        _run(["fp", "upgrade", "--force", "-o", str(out), str(src)])
        return bare_footprint_text((out / fp.name).read_text())


def _land_for(repo: Path, name: str, mpn: str | None) -> LandFact | None:
    facts = [f for (m, fp), f in load_lands(repo).items() if fp == name]
    if mpn:
        facts = [f for f in facts if f.mpn == mpn]
    if len({f.pads for f in facts}) > 1:
        raise ForgeError(
            f"land facts for {', '.join(sorted(f.mpn for f in facts))} on {name} "
            "differ; say which with --mpn"
        )
    return facts[0] if facts else None


def fix_footprint(
    fp: Path, *, repo: Path, project: Path, mpn: str | None = None
) -> FootprintReport:
    """Upgrade, re-point the model, apply the land fact; then prove KiCad
    reads the footprint, or put the original back."""
    fp = Path(fp)
    original = fp.read_text()
    upgraded = parse(original).head == "module"
    text = _upgraded(fp) if upgraded else original
    fixed = model_paths(text, repo, project)
    model_fixed = fixed != text
    fact = _land_for(repo, fp.stem, mpn)
    if fact:
        fixed = apply_land(fixed, fact)
    fixed = bare_footprint_text(fixed)
    fp.write_text(fixed)
    try:
        with tempfile.TemporaryDirectory() as td:
            _run(
                [
                    "fp",
                    "export",
                    "svg",
                    "--footprint",
                    fp.stem,
                    "-o",
                    td,
                    str(fp.parent),
                ]
            )
    except Exception:
        fp.write_text(original)
        raise
    return FootprintReport(
        upgraded=upgraded, model_fixed=model_fixed, land=fact.mpn if fact else None
    )


_COURTYARD_SHAPES = ("fp_line", "fp_rect", "fp_poly", "fp_arc", "fp_circle")
COURTYARD_MARGIN_MM = 0.25  # KiCad's usual courtyard clearance round a part


def courtyard_text(text: str, margin: float = COURTYARD_MARGIN_MM) -> str | None:
    """The footprint with its courtyard grown round every pad, or None when
    the courtyard already covers them: each pad wholly inside the outline
    the courtyard draws, not merely inside its bounding box.

    Imported footprints drew the courtyard round the body and left pads
    outside it (KLC F5.3), which neither KiCad's courtyard DRC nor kforge
    board place can see. The courtyard becomes one rectangle round the old
    courtyard and every pad grown by `margin`, snapped outward to a 0.01 mm
    grid. Everything else in the file is kept as written.
    """
    from kforge.model.footprint_lib import (
        _courtyard_box,
        _courtyard_outlines,
        _pad_boxes,
        footprint_node,
        pad_covered,
    )

    root = footprint_node(parse(text))
    box = _courtyard_box(root)
    pads = [b for _, b in _pad_boxes(root)]
    if box is None or not pads:
        return None
    # Each pad against the outline itself, so a notched courtyard whose edge
    # runs through a pad is caught; lines that close no outline leave only
    # the courtyard's bounding box to test against.
    outlines = _courtyard_outlines(root)
    if all(pad_covered(b, box, outlines) for b in pads):
        return None
    x0 = math.floor(min([box[0]] + [b[0] - margin for b in pads]) * 100 + 1e-6) / 100
    y0 = math.floor(min([box[1]] + [b[1] - margin for b in pads]) * 100 + 1e-6) / 100
    x1 = math.ceil(max([box[2]] + [b[2] + margin for b in pads]) * 100 - 1e-6) / 100
    y1 = math.ceil(max([box[3]] + [b[3] + margin for b in pads]) * 100 - 1e-6) / 100
    gone = []
    for head in _COURTYARD_SHAPES:
        for a, b in spans(text, 0, len(text), head):
            layer = parse(text[a:b]).first("layer")
            if (
                layer is not None
                and layer.atoms()
                and layer.atom() in ("F.CrtYd", "B.CrtYd")
            ):
                gone.append((a, b, layer.atom()))
    gone.sort()
    first, layer = gone[0][0], gone[0][2]
    line_start = text.rfind("\n", 0, first) + 1
    indent = text[line_start:first]
    for a, b, _ in reversed(gone):
        # A shape on a line of its own goes with its line; one sharing a
        # line with something else goes alone.
        line = text.rfind("\n", 0, a) + 1
        start = line if text[line:a].strip() == "" else a
        end = b + 1 if text[b : b + 1] == "\n" else b
        text = text[:start] + text[end:]
    rect = (
        f"(fp_rect (start {_fmt(x0)} {_fmt(y0)}) (end {_fmt(x1)} {_fmt(y1)}) "
        f'(stroke (width 0.05) (type solid)) (fill none) (layer "{layer}"))'
    )
    at = min(line_start, len(text))
    return text[:at] + indent + rect + "\n" + text[at:]


def fix_courtyard(fp: Path, margin: float = COURTYARD_MARGIN_MM) -> bool:
    """Grow fp's courtyard round its pads (courtyard_text), then prove KiCad
    reads the footprint, or put the original back. True when it changed."""
    fp = Path(fp)
    original = fp.read_text()
    fixed = courtyard_text(original, margin)
    if fixed is None:
        return False
    fixed = bare_footprint_text(fixed)
    fp.write_text(fixed)
    try:
        with tempfile.TemporaryDirectory() as td:
            _run(
                [
                    "fp",
                    "export",
                    "svg",
                    "--footprint",
                    fp.stem,
                    "-o",
                    td,
                    str(fp.parent),
                ]
            )
    except Exception:
        fp.write_text(original)
        raise
    return True
