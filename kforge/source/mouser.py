"""Mouser stock by manufacturer part number, from Mouser's Search API.

NextPCB and PCBWay buy a board's parts by MPN from global distributors, so
LCSC's stock says nothing about whether they can build it. Mouser publishes
a search API that answers by MPN; this module asks it, for SRC-LIVE.

The key is the user's own, read from MOUSER_API_KEY and nowhere else.
Mouser takes it as a query parameter, so the request is made in this
process (urllib) rather than through curl, whose arguments any user on the
machine can read in a process list. The key never appears in an error, a
finding or anything printed: a reply that quotes it has it written out.

Like kforge.source.jlcpcb, this module is stateless and loud: a transport
failure, an HTTP error, an Errors entry or a reply that is not the shape
Mouser documents all raise SourceError, never an empty answer that would
read as "not stocked".

Shapes are from Mouser's Swagger document (api.mouser.com/api/docs/v1,
read 2026-12-27): POST /api/v1/search/partnumber with
{"SearchByPartRequest": {"mouserPartNumber": "A|B", "partSearchOptions":
"Exact"}}, at most 10 part numbers of 3 to 40 characters each, answered
with {"Errors": [...], "SearchResults": {"Parts": [...]}}. The document
does not say which of AvailabilityInStock and Availability is the number
on the shelf, so both are read, and a part whose stock reads as neither is
reported as unknown, never as 0.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from kforge.source.jlcpcb import SourceError
from kforge.source.reply import not_json, shown

KEY_ENV = "MOUSER_API_KEY"
API = "https://api.mouser.com/api/v1/search/partnumber"
BATCH = 10  # part numbers Mouser takes in one search
MIN_LEN, MAX_LEN = 3, 40  # the length Mouser allows a part number
_TIMEOUT_S = 30
_MAX_REPLY = 4 * 1024 * 1024  # 50 parts answer in tens of kB
_ATTEMPTS = 3
_BACKOFF_S = 1.0

# Takes the request body, returns the reply text. The default sends it to
# Mouser with the key; tests pass their own and never see a key.
Fetch = Callable[[bytes], str]


@dataclass(frozen=True)
class MouserPart:
    mpn: str  # ManufacturerPartNumber
    manufacturer: str
    stock: int | None  # None: Mouser's reply gave no number we could read
    mouser_pn: str = ""
    lifecycle: str = ""


def api_key() -> str | None:
    """The user's Mouser key, or None when MOUSER_API_KEY is unset or blank."""
    key = os.environ.get(KEY_ENV, "").strip()
    return key or None


def searchable(mpn: str) -> bool:
    """Whether Mouser can be asked for `mpn`: 3 to 40 characters, and no "|",
    which separates part numbers in a search."""
    return MIN_LEN <= len(mpn) <= MAX_LEN and "|" not in mpn


def _scrub(text: str, key: str) -> str:
    """TEXT with the key written out, as typed and as a URL carries it. Done
    before shown() cuts text short, so no part of the key survives a cut."""
    if not key:
        return text
    for form in {key, urllib.parse.quote(key, safe=""), urllib.parse.quote_plus(key)}:
        text = text.replace(form, "***")
    return text


def http_fetch(key: str) -> Fetch:
    """A Fetch that posts to Mouser with `key`."""
    url = f"{API}?{urllib.parse.urlencode({'apiKey': key})}"

    def fetch(body: bytes) -> str:
        last = ""
        for attempt in range(1, _ATTEMPTS + 1):
            request = urllib.request.Request(
                url,
                data=body,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as reply:
                    data = reply.read(_MAX_REPLY + 1)
                if len(data) > _MAX_REPLY:
                    raise SourceError(f"Mouser's reply is over {_MAX_REPLY} bytes")
                return data.decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                # An answer, not a dropped transfer: not retried. The URL,
                # which carries the key, is never part of the message.
                raise SourceError(f"Mouser answered HTTP {e.code}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                reason = getattr(e, "reason", e)
                last = shown(_scrub(str(reason), key))
            if attempt < _ATTEMPTS:
                time.sleep(_BACKOFF_S * attempt)
        raise SourceError(f"could not reach Mouser after {_ATTEMPTS} attempts: {last}")

    return fetch


_IN_STOCK = re.compile(r"^\s*([\d,]+)\s+in\s+stock", re.IGNORECASE)


def _stock(part: dict) -> int | None:
    raw = part.get("AvailabilityInStock")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    m = _IN_STOCK.match(str(part.get("Availability") or ""))
    return int(m.group(1).replace(",", "")) if m else None


def _parts(text: str, key: str) -> list[dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise SourceError(f"Mouser: {not_json(_scrub(text, key))}") from None
    if not isinstance(data, dict):
        raise SourceError("Mouser: the reply is not a JSON object")
    errors = data.get("Errors") or []
    if not isinstance(errors, list):
        raise SourceError("Mouser: Errors is not a list")
    if errors:
        said = "; ".join(
            f"{e.get('Code', '?')}: {e.get('Message', '')}"
            if isinstance(e, dict)
            else str(e)
            for e in errors
        )
        raise SourceError(f"Mouser: {shown(_scrub(said, key), 200)}")
    results = data.get("SearchResults")
    if not isinstance(results, dict) or not isinstance(
        results.get("Parts") or [], list
    ):
        raise SourceError("Mouser: the reply has no SearchResults.Parts")
    return [p for p in results.get("Parts") or [] if isinstance(p, dict)]


def search(mpns: list[str], *, fetch: Fetch, key: str = "") -> list[MouserPart]:
    """Every part Mouser lists under any of `mpns`, matched exactly, asked
    BATCH at a time. Each MPN must be searchable(). `key` is only used to
    keep it out of error text."""
    for mpn in mpns:
        if not searchable(mpn):
            raise ValueError(f"not a part number Mouser can search: {mpn!r}")
    found: list[MouserPart] = []
    for i in range(0, len(mpns), BATCH):
        body = json.dumps(
            {
                "SearchByPartRequest": {
                    "mouserPartNumber": "|".join(mpns[i : i + BATCH]),
                    "partSearchOptions": "Exact",
                }
            }
        ).encode()
        for p in _parts(fetch(body), key):
            mpn = p.get("ManufacturerPartNumber")
            if not isinstance(mpn, str) or not mpn:
                continue
            found.append(
                MouserPart(
                    mpn=mpn,
                    manufacturer=str(p.get("Manufacturer") or ""),
                    stock=_stock(p),
                    mouser_pn=str(p.get("MouserPartNumber") or ""),
                    lifecycle=str(p.get("LifecycleStatus") or ""),
                )
            )
    return found
