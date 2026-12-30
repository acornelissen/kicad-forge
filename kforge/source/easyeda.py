"""Fetch a part's real footprint pad geometry from EasyEDA, by LCSC number.

Exists for one purpose: kforge.model.rotation_match needs a ground-truth pad
layout to compare against a board's own KiCad pads, to check a measured
RotationFact is actually right. The same reply carries the part's EasyEDA
symbol, whose pin names say which pad is a polarised part's anode, and each
pad's size; both are read from it, with no second request. derive_cpl_rotations.py (IDEN45 corpus)
proved this endpoint and this parsing against real boards.

Not a published API and carries no stability promise - same risk class as
kforge.source.jlcpcb's scrape. Failure is designed to be loud: a non-200
code, a missing shape key, or a response that isn't even JSON all raise
SourceError rather than returning a plausible-looking empty result.

Stateless - this module queries and returns, it never caches. A caller
checking many parts should cache by LCSC number itself; EasyEDA starts
serving 403 after roughly 15-20 requests in quick succession.
"""

from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from kforge import ForgeError
from kforge.model import lcsc_number
from kforge.source.reply import not_json, printable, shown

API = "https://easyeda.com/api/products/{lcsc}/components"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

_MIL10_TO_MM = 0.254

Fetch = Callable[[str], str]

# How kforge calls curl, for every request it makes. -q must come first: it
# stops ~/.curlrc being read, so nothing on the machine can add a proxy, a
# header or an output file. -g switches off {a,b} and [1-9] expansion of the
# URL. Only https, and a reply larger than any real one is cut off.
MAX_REPLY_BYTES = 20 * 1024 * 1024
CURL = ("curl", "-q", "-g", "--proto", "=https", "--max-filesize", str(MAX_REPLY_BYTES))


class SourceError(ForgeError):
    """A component-geometry query could not be answered: transport failure,
    a non-200 API response, or a response that wasn't the JSON shape
    expected."""


def _curl_fetch(url: str) -> str:
    r = subprocess.run(
        [
            *CURL,
            "-s",
            "-m",
            "30",
            url,
            "-H",
            f"User-Agent: {UA}",
            "-H",
            "Referer: https://easyeda.com/",
            "-H",
            "Accept: application/json, text/plain, */*",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode:
        raise SourceError(f"curl failed: {r.stderr[-400:]}")
    return r.stdout


# EasyEDA's layers that carry a part's own polarity dot: top and bottom
# silkscreen, and the document layer. Not 101, which holds a tiny marker at
# pin 1's corner on every part, whichever end its body marks: on MRBP's L1
# it sits by pad 1 while the silk and document dots sit by pad 2.
_DOT_LAYERS = ("3", "4", "12")
_MAX_DOT_RADIUS_MM = 0.5


@dataclass(frozen=True)
class Footprint:
    """A part's EasyEDA footprint, in the frame component_pads describes."""

    pads: tuple[tuple[str, float, float], ...]
    dots: tuple[tuple[float, float], ...]  # silk and document dots
    # (pad number, width, height) in mm, as the pad's extent on the
    # footprint's own axes, for each pad whose size the reply gives.
    sizes: tuple[tuple[str, float, float], ...] = ()
    # (pin number, pin name) from the part's EasyEDA symbol, in the same
    # reply: what says which pad is the anode. Empty when it names none.
    pin_names: tuple[tuple[str, str], ...] = ()
    # The centres of its unplated holes: a connector's pegs, a switch's post.
    holes: tuple[tuple[float, float], ...] = ()


def component_pads(
    lcsc: str, *, fetch: Fetch | None = None
) -> tuple[tuple[str, float, float], ...]:
    """(pad_number, x_mm, y_mm) for lcsc's EasyEDA footprint, relative to
    the footprint's origin, Y-up mm - the same frame kforge.model.Land
    reports for KiCad pads, so the two are directly comparable. Raises
    SourceError on any transport or shape failure, or if lcsc isn't a
    known EasyEDA component."""
    return component_footprint(lcsc, fetch=fetch).pads


def component_footprint(lcsc: str, *, fetch: Fetch | None = None) -> Footprint:
    """lcsc's EasyEDA pads, as component_pads gives them, and the centres
    of the small dots on its silkscreen and document layers, from one
    request."""
    # It becomes part of the URL.
    if lcsc_number(lcsc, "EasyEDA lookup") is None:
        raise SourceError("an EasyEDA lookup needs an LCSC part number")
    fetch = fetch or _curl_fetch
    try:
        text = fetch(API.format(lcsc=lcsc))
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"fetch failed: {e}") from e
    try:
        d = json.loads(text)
    except json.JSONDecodeError:
        raise SourceError(not_json(text)) from None
    if not d.get("success"):
        raise SourceError(
            f"{lcsc}: EasyEDA returned {shown(d.get('code'))}: "
            f"{shown(d.get('message'))}"
        )
    try:
        shape = d["result"]["packageDetail"]["dataStr"]["shape"]
    except KeyError as e:
        raise SourceError(f"missing key {e} in reply: {shown(text)}") from None

    # The footprint's origin: JLCPCB places this point at the CPL
    # coordinate. Absent in trimmed fixtures, where the canvas origin stands.
    head = d["result"]["packageDetail"]["dataStr"].get("head") or {}
    ox, oy = float(head.get("x", 0)), float(head.get("y", 0))
    pads = []
    dots = []
    sizes = []
    holes = []
    for line in shape:
        fields = line.split("~")
        if fields[0] == "PAD":
            pads.append(
                (
                    fields[8],
                    (float(fields[2]) - ox) * _MIL10_TO_MM,
                    -(float(fields[3]) - oy) * _MIL10_TO_MM,
                )
            )
            size = _pad_size(fields)
            if size is not None:
                sizes.append((fields[8], *size))
        elif fields[0] == "HOLE" and len(fields) > 2:
            x, y = _number(fields[1]), _number(fields[2])
            if x is not None and y is not None:
                holes.append(((x - ox) * _MIL10_TO_MM, -(y - oy) * _MIL10_TO_MM))
        elif fields[0] == "CIRCLE" and len(fields) > 5 and fields[5] in _DOT_LAYERS:
            try:
                x, y, r = (float(f) for f in fields[1:4])
            except ValueError:
                continue
            if r * _MIL10_TO_MM <= _MAX_DOT_RADIUS_MM:
                dots.append(((x - ox) * _MIL10_TO_MM, -(y - oy) * _MIL10_TO_MM))
    return Footprint(
        tuple(pads), tuple(dots), tuple(sizes), _pin_names(d), tuple(holes)
    )


# More pins than any symbol has, and longer names than any pin has: a reply
# past either is not a part's symbol, and is not read as one.
_MAX_PINS = 4096
_MAX_NAME = 40


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _pad_size(fields: list[str]) -> tuple[float, float] | None:
    """A PAD line's extent on the footprint's axes in mm, or None when the
    line does not give it. The outline's points (field 10) give it for any
    shape and turn; failing those, width and height (fields 4 and 5) turned
    by the pad's rotation (field 11)."""
    points = fields[10].split() if len(fields) > 10 else []
    values = [_number(v) for v in points]
    if len(values) >= 6 and len(values) % 2 == 0 and None not in values:
        xs = [v for v in values[0::2] if v is not None]
        ys = [v for v in values[1::2] if v is not None]
        return ((max(xs) - min(xs)) * _MIL10_TO_MM, (max(ys) - min(ys)) * _MIL10_TO_MM)
    if len(fields) < 6:
        return None
    w, h = _number(fields[4]), _number(fields[5])
    if w is None or h is None or w <= 0 or h <= 0:
        return None
    turn = _number(fields[11]) if len(fields) > 11 and fields[11] else 0.0
    t = math.radians(turn or 0.0)
    c, s = abs(math.cos(t)), abs(math.sin(t))
    return ((c * w + s * h) * _MIL10_TO_MM, (s * w + c * h) * _MIL10_TO_MM)


def _pin_names(d: dict) -> tuple[tuple[str, str], ...]:
    """(pin number, pin name) for each pin of the reply's symbol
    (result.dataStr.shape), or () when it has none to read. A pin is a "P~"
    line of "^^"-joined parts: the first holds the pin's number at field 3,
    the fourth the name and the fifth the number again at field 4. Names
    are the reply's text: cut short and made printable before they are
    kept, so a message quoting one cannot carry anything a terminal acts
    on."""
    result = d.get("result")
    data = result.get("dataStr") if isinstance(result, dict) else None
    shape = data.get("shape") if isinstance(data, dict) else None
    if not isinstance(shape, list):
        return ()
    names = []
    for line in shape:
        if not isinstance(line, str) or not line.startswith("P~"):
            continue
        parts = line.split("^^")
        head = parts[0].split("~")
        name = parts[3].split("~") if len(parts) > 3 else []
        number = parts[4].split("~") if len(parts) > 4 else []
        pin = (number[4] if len(number) > 4 else "") or (
            head[3] if len(head) > 3 else ""
        )
        label = name[4] if len(name) > 4 else ""
        pin, label = pin.strip(), label.strip()
        if not pin or not label or len(pin) > _MAX_NAME or len(label) > _MAX_NAME:
            continue
        names.append((printable(pin), printable(label)))
        if len(names) > _MAX_PINS:
            return ()
    return tuple(names)
