"""Self-contained interactive HTML BOM + placement viewer.

Origin: 2026-08-16 community research pass -
openscopeproject/InteractiveHtmlBom (4,514 GitHub stars) is the single
strongest popularity signal that research turned up. This is kforge's own
minimal version: a read-only report, not a board mutation - front/back
SVG placement views plus a BOM table, hover/click-linked, in one HTML
file with no external assets so it opens straight from a filesystem path
or an email attachment, on a machine with no network access.

Coordinates are used exactly as kforge.model stores them (mm, X right, Y
down, rotation via kforge.model.vias' validated convention) - SVG's
default coordinate system already matches KiCad's, so no axis flips are
needed for the front view; the back view mirrors X only.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from kforge.model import Design, Land, Part

_ELLIPSE_SHAPES = {"circle", "oval"}
_MARGIN_MM = 5.0


@dataclass(frozen=True)
class BomGroup:
    value: str
    footprint: str
    lcsc: str
    side: str
    refs: tuple[str, ...]


def _natural_key(ref: str):
    m = re.match(r"^([A-Za-z_]*)(\d+)?(.*)$", ref)
    if m is None:  # a reference with a line break in it
        return (ref, -1, "")
    prefix, num, rest = m.groups()
    return (prefix, int(num) if num else -1, rest)


def bom_groups(design: Design) -> list[BomGroup]:
    buckets: dict[tuple[str, str, str, str], list[str]] = {}
    for ref, part in design.parts.items():
        if not part.in_bom:
            continue
        key = (part.value or "", part.footprint or "", part.lcsc or "", part.side or "")
        buckets.setdefault(key, []).append(ref)
    groups = [
        BomGroup(
            value=v,
            footprint=fp,
            lcsc=lcsc,
            side=side,
            refs=tuple(sorted(refs, key=_natural_key)),
        )
        for (v, fp, lcsc, side), refs in buckets.items()
    ]
    return sorted(groups, key=lambda g: (g.value, g.footprint, g.side))


def _viewbox(design: Design) -> tuple[float, float, float, float]:
    o = design.outline
    if o is not None:
        return (
            o.min_x_mm - _MARGIN_MM,
            o.min_y_mm - _MARGIN_MM,
            (o.max_x_mm - o.min_x_mm) + 2 * _MARGIN_MM,
            (o.max_y_mm - o.min_y_mm) + 2 * _MARGIN_MM,
        )
    xs = [p.x_mm for p in design.parts.values()] or [0.0]
    ys = [p.y_mm for p in design.parts.values()] or [0.0]
    min_x, max_x = min(xs) - _MARGIN_MM, max(xs) + _MARGIN_MM
    min_y, max_y = min(ys) - _MARGIN_MM, max(ys) + _MARGIN_MM
    return min_x, min_y, max_x - min_x, max_y - min_y


def _pad_svg(land: Land) -> str:
    w, h = land.size_x_mm, land.size_y_mm
    if land.shape in _ELLIPSE_SHAPES:
        return f'<ellipse cx="{land.x_mm:.3f}" cy="{land.y_mm:.3f}" rx="{w / 2:.3f}" ry="{h / 2:.3f}"/>'
    return f'<rect x="{land.x_mm - w / 2:.3f}" y="{land.y_mm - h / 2:.3f}" width="{w:.3f}" height="{h:.3f}"/>'


def _part_svg(part: Part) -> str:
    ref = html.escape(part.ref)
    rot = part.rotation_deg or 0.0
    pads = "".join(_pad_svg(land) for land in part.lands)
    label_size = 1.0
    return (
        f'<g class="fp{"" if part.in_bom else " not-in-bom"}" data-ref="{ref}" '
        f'transform="translate({part.x_mm:.3f} {part.y_mm:.3f}) rotate({rot:.2f})">'
        f"<title>{ref}</title>"
        f"{pads}"
        f'<g transform="rotate({-rot:.2f})">'
        f'<text x="0" y="0" font-size="{label_size}" class="ref-label">{ref}</text>'
        f"</g>"
        f"</g>"
    )


def _side_svg(design: Design, side: str, min_x, min_y, w, h) -> str:
    parts = [p for p in design.parts.values() if (p.side or "F") == side]
    body = "".join(_part_svg(p) for p in parts)
    if side == "B":
        # Mirror left-right around the viewBox's own centre, like flipping
        # a physical board over its vertical axis - top edge stays on top.
        cx = min_x + w / 2
        body = f'<g transform="translate({2 * cx:.3f} 0) scale(-1 1)">{body}</g>'
    outline = ""
    if design.outline is not None:
        o = design.outline
        outline = (
            f'<rect class="board-outline" x="{o.min_x_mm:.3f}" y="{o.min_y_mm:.3f}" '
            f'width="{o.max_x_mm - o.min_x_mm:.3f}" height="{o.max_y_mm - o.min_y_mm:.3f}"/>'
        )
    # One image with a name: its footprints answer a mouse, and the table's
    # buttons do the same job from the keyboard.
    name = "Top" if side == "F" else "Bottom"
    count = f"{len(parts)} part" + ("" if len(parts) == 1 else "s")
    return (
        f'<svg class="board side-{side.lower()}" role="img" '
        f'aria-label="{name} side of the board: {count}" '
        f'viewBox="{min_x:.3f} {min_y:.3f} {w:.3f} {h:.3f}" '
        f'preserveAspectRatio="xMidYMid meet">{outline}{body}</svg>'
    )


def _bom_row(i: int, g: BomGroup) -> str:
    refs_attr = ",".join(html.escape(r) for r in g.refs)
    refs_text = html.escape(", ".join(g.refs))
    lcsc = html.escape(g.lcsc) if g.lcsc else ""
    return (
        f'<tr data-refs="{refs_attr}" data-search="{html.escape((g.value + " " + g.footprint + " " + refs_text).lower())}">'
        f'<td class="col-check"><label><input type="checkbox" aria-label="mark {refs_text} placed"></label></td>'
        f"<td>{len(g.refs)}</td>"
        f"<td>{html.escape(g.value)}</td>"
        f"<td>{html.escape(g.footprint)}</td>"
        f"<td>{lcsc}</td>"
        f'<td><button type="button" class="locate" aria-pressed="false" '
        f'aria-label="{refs_text}: show on the board">{refs_text}</button></td>'
        f"</tr>"
    )


_STYLE = """
* { box-sizing: border-box; }
body { font: 14px/1.4 -apple-system, Segoe UI, sans-serif; margin: 0; padding: 16px;
       color: #1a1a1a; background: #fff; }
h1 { font-size: 18px; margin: 0 0 12px; }
:focus-visible { outline: 3px solid #0b57d0; outline-offset: 2px; }
.boards { display: flex; gap: 16px; margin-bottom: 16px; flex-wrap: wrap; }
.board-panel { flex: 1 1 320px; border: 1px solid #ddd; border-radius: 6px; padding: 8px; }
.board-panel h2 { font-size: 13px; margin: 0 0 6px; color: #555; text-transform: uppercase; }
svg.board { width: 100%; height: 320px; background: #0b3d1f; border-radius: 4px; }
.board-outline { fill: none; stroke: #ffd54a; stroke-width: 0.3; }
.fp rect, .fp ellipse { fill: #c9a227; stroke: #8a6d1a; stroke-width: 0.05; }
.fp.not-in-bom rect, .fp.not-in-bom ellipse { fill: #666; stroke: #444; }
.fp .ref-label { fill: #fff; text-anchor: middle; dominant-baseline: middle;
                  pointer-events: none; font-family: sans-serif; }
.fp.highlight rect, .fp.highlight ellipse { fill: #ff5252; stroke: #fff; stroke-width: 0.15; stroke-dasharray: 0.3 0.2; }
.fp.selected rect, .fp.selected ellipse { fill: #40c4ff; stroke: #fff; stroke-width: 0.3; stroke-dasharray: none; }
.filter { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px; }
.filter label { font-weight: 600; }
#search { flex: 0 1 320px; padding: 6px 8px; border: 1px solid #767676; border-radius: 4px;
          font-size: 14px; }
#shown { color: #555; }
table { border-collapse: collapse; width: 100%; }
caption { text-align: left; font-weight: 600; padding: 0 0 6px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #eee; font-size: 13px; }
th { position: sticky; top: 0; background: #fafafa; }
tr.placed td { color: #595959; text-decoration: line-through; }
tbody tr:hover, tr.row-selected { background: #fff3cd; }
tr.row-selected td { font-weight: 600; }
tr.row-selected td:first-child { box-shadow: inset 4px 0 0 #0b57d0; }
.col-check { width: 40px; }
.col-check label { display: inline-flex; align-items: center; justify-content: center;
                   min-width: 24px; min-height: 24px; }
input[type=checkbox] { width: 20px; height: 20px; margin: 0; }
button.locate { font: inherit; color: inherit; text-align: left; white-space: normal; cursor: pointer;
                min-height: 24px; padding: 2px 6px; background: #fff; border: 1px solid #767676;
                border-radius: 4px; }
button.locate[aria-pressed=true] { background: #0b57d0; border-color: #0b57d0; color: #fff; }
button, input { scroll-margin-top: 48px; }
"""

_SCRIPT = """
document.addEventListener('DOMContentLoaded', function () {
  var rows = Array.prototype.slice.call(document.querySelectorAll('tbody tr'));
  var fps = document.querySelectorAll('.fp');

  function refsOf(row) { return row.dataset.refs.split(',').filter(Boolean); }

  function mark(refs, cls, on) {
    refs.forEach(function (ref) {
      document.querySelectorAll('[data-ref="' + CSS.escape(ref) + '"]').forEach(function (el) {
        el.classList.toggle(cls, on);
      });
    });
  }

  // One row at a time is shown on the board; choosing it again lets it go.
  function select(row) {
    var on = !row.classList.contains('row-selected');
    rows.forEach(function (r) {
      r.classList.remove('row-selected');
      r.querySelector('button.locate').setAttribute('aria-pressed', 'false');
      mark(refsOf(r), 'selected', false);
    });
    if (on) {
      row.classList.add('row-selected');
      row.querySelector('button.locate').setAttribute('aria-pressed', 'true');
      mark(refsOf(row), 'selected', true);
    }
  }

  rows.forEach(function (row) {
    var refs = refsOf(row);
    var button = row.querySelector('button.locate');
    function hint(on) { return function () { mark(refs, 'highlight', on); }; }
    row.addEventListener('mouseenter', hint(true));
    row.addEventListener('mouseleave', hint(false));
    button.addEventListener('focus', hint(true));
    button.addEventListener('blur', hint(false));
    row.addEventListener('click', function (e) {
      if (e.target.closest('input, label')) return;
      select(row);
    });
    var checkbox = row.querySelector('input[type=checkbox]');
    checkbox.addEventListener('change', function () {
      row.classList.toggle('placed', checkbox.checked);
    });
  });

  fps.forEach(function (fp) {
    fp.addEventListener('click', function () {
      var ref = fp.dataset.ref;
      var row = rows.find(function (r) { return refsOf(r).indexOf(ref) !== -1; });
      if (row) { row.scrollIntoView({block: 'center'}); select(row); }
    });
  });

  var search = document.getElementById('search');
  var shown = document.getElementById('shown');
  search.addEventListener('input', function () {
    var q = search.value.toLowerCase();
    var left = 0;
    rows.forEach(function (row) {
      var hit = row.dataset.search.indexOf(q) !== -1;
      row.hidden = !hit;
      if (hit) left += 1;
    });
    shown.textContent = q ? left + ' of ' + rows.length + ' rows shown' : '';
  });
});
"""


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def render_bom_html(design: Design) -> str:
    min_x, min_y, w, h = _viewbox(design)
    groups = bom_groups(design)
    rows = "".join(_bom_row(i, g) for i, g in enumerate(groups))
    part_count = sum(len(g.refs) for g in groups)
    title = html.escape(str(design.source))

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>BOM - {title}</title>
<style>{_STYLE}</style>
</head>
<body>
<h1>Interactive BOM - {title}</h1>
<div class="boards">
  <div class="board-panel">
    <h2>Top (F)</h2>
    {_side_svg(design, "F", min_x, min_y, w, h)}
  </div>
  <div class="board-panel">
    <h2>Bottom (B)</h2>
    {_side_svg(design, "B", min_x, min_y, w, h)}
  </div>
</div>
<div class="filter">
  <label for="search">Filter parts</label>
  <input id="search" type="search" placeholder="Reference, value or footprint">
  <span id="shown" role="status" aria-live="polite"></span>
</div>
<table>
  <caption>Parts to place. Choose a row's references to show them on the board.</caption>
  <thead><tr>
    <th scope="col">Placed</th><th scope="col">Qty</th><th scope="col">Value</th>
    <th scope="col">Footprint</th><th scope="col">LCSC</th><th scope="col">References</th>
  </tr></thead>
  <tbody>{rows}</tbody>
</table>
<p>{_count(part_count, "part")} in {_count(len(groups), "row")}.</p>
<script>{_SCRIPT}</script>
</body>
</html>
"""
