"""PCB-DIFF: a real pixel diff between two board revisions, per layer -
not just the BOM-level text diff kforge.model.diff already does.

Origin: 2026-08-16 community research pass. kicad-cli
has no raster export at all (svg/pdf/dxf only), so this rasterizes its SVG
output with resvg-py - a wheel that bundles a compiled resvg binary, no
system rasterizer (ImageMagick/Inkscape/cairo) required, unlike every
alternative tried first. Verified against real board revisions
(T45 v5->v6, F.Cu): 12.4% of pixels changed, a real bounded signal rather
than "everything differs" noise, even on a major redesign. (12.7% was the
figure first recorded here, measured before export_svg forced
--black-and-white; 12.4% is the reproducible one, since the earlier number
depended on the local KiCad color theme.)

Both revisions are plotted at the same fixed page frame (not board-fitted)
so a size change between revisions doesn't misalign the pixel grid - see
kforge.kicad._SVG_PLOT_FLAGS for that and the rest of the plot settings.
"""

from __future__ import annotations

import io
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import resvg_py
from PIL import Image, ImageChops, ImageFilter

from kforge import ForgeError
from kforge.kicad import export_svgs

_DPI = 150.0
# Staleness comparison runs finer than revision diffing, and the difference is
# measured rather than chosen. A stale fill's signature is often one small
# isolated feature - a via's 0.8mm void is 4.7 pixels across at 150 dpi, mostly
# perimeter, so most of it never flips and the area reads far under the truth.
# Adding one signal via to the ICARUS coupon measures 0.057 mm2 at 150 dpi,
# 0.244 at 300, 0.308 at 600, against a true 0.42 from a pcbnew oracle: 150 dpi
# under-reports it by 7x. 300 dpi is the knee - four times the pixels for four
# times the signal, where 600 buys only 26% more for triple the work again.
_REFILL_DPI = 300.0
# In the refill comparison a changed pixel counts only when another changed
# pixel lies within this many pixels of it. Measured on KiCad 10.0.8 against
# boards filled by an earlier 10.0: a fresh pour of copper that has not moved
# flips up to 7 single pixels per layer (11 boards, 31 zone layers), each tens
# of millimetres from the next, where 10.0.3 flipped none. Seven pixels is the
# whole PCB-ZONEFILL floor. A stale fill is one feature and its pixels lie
# together: a via moved 50, 75 or 100 um on a real 4-layer board (8 vias, 24
# moves) reads the same side of that floor with lone pixels set aside as with
# them counted. At 3 the most that noise left on any layer was 2 pixels; at 1,
# a 75 um move lost up to half its pixels, because the arc it leaves is broken.
_REFILL_COMPANY_PX = 3
_INK_THRESHOLD = 250  # luminance below this counts as "ink", not background
_A_COLOR = (220, 40, 40)  # revision A only ("removed")
# Not green: KiCad's own default copper/soldermask theme IS green, and an
# "added" color that coincidentally matches a real render reads as normal
# board content instead of a diff - confirmed by directly misreading the
# first real output this produced before deliberately picking blue instead.
_B_COLOR = (30, 110, 220)  # revision B only ("added")
_BOTH_COLOR = (30, 30, 30)  # unchanged ink


@dataclass(frozen=True)
class LayerDiff:
    layer: str
    changed_pixels: int
    total_pixels: int
    png_bytes: bytes
    dpi: float = _DPI

    @property
    def changed_fraction(self) -> float:
        return self.changed_pixels / self.total_pixels

    @property
    def changed_mm2(self) -> float:
        """The changed area on the board. Callers that threshold on "how much
        copper differs" want this rather than a pixel count: the same physical
        difference is a different number of pixels at a different _DPI, so a
        pixel threshold silently retunes itself if the plot resolution ever
        changes and an area threshold doesn't."""
        return self.changed_pixels * (25.4 / self.dpi) ** 2


def _rasterize(svg: Path, dpi: float = _DPI) -> Image.Image:
    """resvg_py renders onto a transparent canvas - compositing onto white
    before flattening to grayscale is required, not optional: a naive
    .convert("L") on the raw RGBA turns every transparent pixel into
    black (RGB channels default to 0,0,0 when alpha is 0), which reads as
    "ink" everywhere outside the drawn geometry and silently swamps the
    real signal - caught by cross-checking against a real board diff
    image, not by synthetic tests (which built grayscale images directly
    and never exercised this path).

    Handed the path rather than the text: resvg decodes the file as UTF-8
    itself, whereas reading it here would decode with the ambient locale
    encoding and choke on non-ASCII silkscreen text (uF as a real micro
    sign, ohm, plus-minus) on a machine that isn't set to UTF-8."""
    png_bytes = resvg_py.svg_to_bytes(svg_path=str(svg), dpi=dpi)
    rgba = Image.open(io.BytesIO(bytes(png_bytes))).convert("RGBA")
    flattened = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba)
    return flattened.convert("L")


def _ink_mask(img: Image.Image) -> Image.Image:
    return img.point(lambda p: 255 if p < _INK_THRESHOLD else 0)


def _with_company(changed: Image.Image, within: int) -> Image.Image:
    """The changed pixels that have another changed pixel within `within`
    pixels, as a mask. The second-highest value in a pixel's window is 255
    exactly when two or more pixels of the window are set, so for a set pixel
    that is "it and at least one other"."""
    size = 2 * within + 1
    two_or_more = changed.filter(ImageFilter.RankFilter(size, size * size - 2))
    return ImageChops.multiply(changed, two_or_more)


def diff_images(
    img_a: Image.Image,
    img_b: Image.Image,
    layer: str,
    dpi: float = _DPI,
    company_px: int = 0,
) -> LayerDiff:
    """What differs between two plots of one layer. With `company_px` set, a
    pixel that changed with no other changed pixel within that distance is
    drawn but not counted: see _REFILL_COMPANY_PX."""
    if img_a.size != img_b.size:
        raise ForgeError(
            f"{layer}: size mismatch {img_a.size} vs {img_b.size} - both "
            "revisions must be plotted at the same fixed page frame"
        )

    ink_a = _ink_mask(img_a)
    ink_b = _ink_mask(img_b)

    # Whole-image band arithmetic, not a per-pixel Python loop: a 150-DPI A4
    # plot is ~2.2M pixels and the default run covers five layers. The masks
    # only hold 0 or 255, so multiply is "ink in both" and subtract is "ink in
    # this one only" - each exact, no clipping surprises.
    both = ImageChops.multiply(ink_a, ink_b)
    a_only = ImageChops.subtract(ink_a, ink_b)
    b_only = ImageChops.subtract(ink_b, ink_a)

    out = Image.new("RGB", img_a.size, "white")
    out.paste(_BOTH_COLOR, mask=both)
    out.paste(_A_COLOR, mask=a_only)
    out.paste(_B_COLOR, mask=b_only)

    if company_px:
        differs = _with_company(ImageChops.add(a_only, b_only), company_px)
        changed = differs.histogram()[255]
    else:
        changed = a_only.histogram()[255] + b_only.histogram()[255]
    w, h = img_a.size

    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return LayerDiff(
        layer=layer,
        changed_pixels=changed,
        total_pixels=w * h,
        png_bytes=buf.getvalue(),
        dpi=dpi,
    )


def diff_layers(pcb_a: Path, pcb_b: Path, layers: Sequence[str]) -> list[LayerDiff]:
    """One diff per layer, two kicad-cli runs total - the exports dominate the
    wall clock, so they go out as one batch per revision rather than one per
    layer. See kforge.kicad.export_svgs."""
    layers = list(layers)
    with tempfile.TemporaryDirectory() as td:
        svgs_a = export_svgs(pcb_a, layers, Path(td) / "a")
        svgs_b = export_svgs(pcb_b, layers, Path(td) / "b")
        return [
            diff_images(_rasterize(svg_a), _rasterize(svg_b), layer)
            for layer, svg_a, svg_b in zip(layers, svgs_a, svgs_b, strict=True)
        ]


def diff_layer(pcb_a: Path, pcb_b: Path, layer: str) -> LayerDiff:
    return diff_layers(pcb_a, pcb_b, [layer])[0]


def diff_refill(pcb: Path, layers: Sequence[str]) -> list[LayerDiff]:
    """One board against itself: the fill stored in the file versus a fresh
    pour of the same zones (kicad-cli's --check-zones).

    A gerber or SVG export plots the stored fill, so a board edited after its
    last pour ships a picture of copper that no longer matches the design.
    KiCad's own staleness flag (ZONE::m_needRefill) is in-memory only and
    never written to the .kicad_pcb, so a text parser cannot read it - but
    kicad-cli will re-pour on request, and the difference between the two
    plots is the same question answered from the outside. --check-zones does
    not modify the input file (verified against 10.0.3).

    Compared as pixels, deliberately: a fresh pour emits differently
    tessellated polygons for identical copper, so the SVG text differs on a
    board that is perfectly current (measured: 570,300 vs 562,985 bytes on
    T45 v6, rasterizing to a 0-pixel difference on 10.0.3). Only the raster
    tells you whether the copper itself moved.

    A pour by one KiCad and a fresh pour by a later one can disagree by a few
    scattered single pixels on copper that has not moved, so a pixel that
    changed alone is not counted: see _REFILL_COMPANY_PX.
    """
    layers = list(layers)
    with tempfile.TemporaryDirectory() as td:
        stored = export_svgs(pcb, layers, Path(td) / "stored")
        refilled = export_svgs(pcb, layers, Path(td) / "refilled", check_zones=True)
        return [
            diff_images(
                _rasterize(svg_stored, _REFILL_DPI),
                _rasterize(svg_refilled, _REFILL_DPI),
                layer,
                _REFILL_DPI,
                _REFILL_COMPANY_PX,
            )
            for layer, svg_stored, svg_refilled in zip(
                layers, stored, refilled, strict=True
            )
        ]
