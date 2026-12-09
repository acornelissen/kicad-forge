"""Fetch a part's real footprint pad geometry from EasyEDA, by LCSC number.

Exists for one purpose: kforge.model.rotation_match needs a ground-truth pad
layout to compare against a board's own KiCad pads, to check a measured
RotationFact is actually right. derive_cpl_rotations.py (IDEN45 corpus)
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
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from kforge import ForgeError
from kforge.model import lcsc_number
from kforge.source.reply import not_json, shown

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
        elif fields[0] == "CIRCLE" and len(fields) > 5 and fields[5] in _DOT_LAYERS:
            try:
                x, y, r = (float(f) for f in fields[1:4])
            except ValueError:
                continue
            if r * _MIL10_TO_MM <= _MAX_DOT_RADIUS_MM:
                dots.append(((x - ox) * _MIL10_TO_MM, -(y - oy) * _MIL10_TO_MM))
    return Footprint(tuple(pads), tuple(dots))
