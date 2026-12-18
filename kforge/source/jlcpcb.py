"""Query JLCPCB's assembly-parts catalogue from the command line.

Sourcing decisions keep needing the same three facts about a candidate part:
is it in JLCPCB's library at all, how many are on the shelf, and is it Basic
or Extended. Nothing else answers that. LCSC's own search API is behind
Akamai and returns 403 to everything without a browser session, the website
is a single-page app that headless fetches see as an empty shell, and the
EasyEDA component API needs a C-number you already know.

This hits the endpoint JLCPCB's own parts browser calls. It is not a
published API and carries no stability promise, so failure is designed to be
loud: a non-200 code, a missing `data` key, or a response that isn't even
JSON all raise SourceError rather than returning a plausible-looking empty
result.

This module is stateless - it queries and returns, it never caches or stores
anything. Stock is the number that goes stale fastest; see kforge.gates.src_live
for the gate that re-queries live at gate time rather than trusting a figure
written into a document.

Ported from an internal board repo's jlc_parts.py - the transport (URL,
User-Agent, Referer, curl invocation) is copied verbatim; it is proven
against this endpoint's Akamai bot detection.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass

from kforge import ForgeError
from kforge.source.easyeda import CURL
from kforge.source.reply import is_web_page, not_json, printable, shown

API = (
    "https://jlcpcb.com/api/overseas-pcb-order/v1"
    "/shoppingCart/smtGood/selectSmtComponentList"
)

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

Fetch = Callable[[str, str], str]


class SourceError(ForgeError):
    """A sourcing query could not be answered: transport failure, a non-200
    API response, or a response that wasn't the JSON shape expected."""


# A board's parts are looked up in parallel, and one dropped connection
# among them failed a good board about one run in six. A failed transfer is
# tried again after a short wait; an answer that arrives is never retried,
# so a real "not found" or bad response still fails the first time.
_ATTEMPTS = 3
_BACKOFF_S = 1.0
# How long to leave the service alone when it answers with its web page.
_THROTTLED_WAIT_S = 3.0


def _curl_fetch(url: str, body: str) -> str:
    for attempt in range(1, _ATTEMPTS + 1):
        r = _curl_once(url, body)
        if not r.returncode:
            return r.stdout
        if attempt < _ATTEMPTS:
            time.sleep(_BACKOFF_S * attempt)
    raise SourceError(
        f"curl exit {r.returncode} after {_ATTEMPTS} attempts: "
        f"{r.stderr.strip()[-400:] or 'no message'}"
    )


def _curl_once(url: str, body: str) -> subprocess.CompletedProcess:
    # -sS: quiet, but still print why a transfer failed.
    return subprocess.run(
        [
            *CURL,
            "-sS",
            "-m",
            "60",
            "-X",
            "POST",
            url,
            "-H",
            "Content-Type: application/json",
            "-H",
            f"User-Agent: {UA}",
            "-H",
            "Referer: https://jlcpcb.com/parts",
            "-d",
            body,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def search(
    keyword: str,
    page_size: int = 25,
    *,
    fetch: Fetch | None = None,
    library: str | None = None,
    page: int = 1,
) -> list[dict]:
    """Search JLCPCB's assembly-parts catalogue: one page of it, of Basic
    parts only when `library` is "base". Raises SourceError loudly on any
    transport or shape failure rather than returning an empty list that
    could be mistaken for "no results"."""
    return _page(keyword, page_size, fetch, library, page)["list"] or []


def _page(keyword, page_size, fetch, library, page) -> dict:
    fetch = fetch or _curl_fetch
    body = json.dumps(
        {
            "currentPage": page,
            "pageSize": page_size,
            "keyword": keyword,
            "componentLibraryType": library,
            "searchSource": "search",
        }
    )
    try:
        text = fetch(API, body)
        if is_web_page(text):
            # The service limiting requests. It answers a moment later,
            # so ask once more; a second page is the error it reports.
            time.sleep(_THROTTLED_WAIT_S)
            text = fetch(API, body)
    except SourceError:
        raise
    except Exception as e:
        # Any transport failure - including a raw exception from an
        # injected fetch (missing curl, a broken injected implementation,
        # a socket error) - must surface as a SourceError finding, never
        # crash the whole gate run. A network failure has to fail loudly
        # and be attributable to one part, not take down the process.
        raise SourceError(f"fetch failed: {e}") from e
    try:
        d = json.loads(text)
    except json.JSONDecodeError:
        raise SourceError(not_json(text)) from None
    if d.get("code") != 200:
        raise SourceError(
            f"API returned {shown(d.get('code'))}: {shown(d.get('message'))}"
        )
    try:
        # A search that finds nothing answers with a null list.
        info = d["data"]["componentPageInfo"]
        info["list"]
        return info
    except (KeyError, TypeError) as e:
        raise SourceError(f"missing key {e} in reply: {shown(text)}") from None


def basic_parts(package: str, *, fetch: Fetch | None = None) -> list[dict]:
    """Every Basic part JLCPCB lists in one package, such as "0402".
    The package alone is the keyword that finds them all: the catalogue's
    own category names find some and miss others."""
    found: list[dict] = []
    page = 1
    while True:
        info = _page(package, 100, fetch, "base", page)
        rows = info["list"] or []
        found += [c for c in rows if c.get("componentSpecificationEn") == package]
        total = info.get("total") or 0
        if not rows or page * 100 >= total:
            return found
        page += 1


def lookup(lcsc: str, *, fetch: Fetch | None = None) -> dict | None:
    """One part's whole catalogue record by LCSC code, matched exactly;
    None when the catalogue has no such part."""
    for c in search(lcsc, fetch=fetch):
        if c.get("componentCode") == lcsc:
            return c
    return None


@dataclass(frozen=True)
class Stock:
    lcsc: str
    stock: int
    library: str
    description: str
    brand: str = ""  # componentBrandEn: the maker, as LCSC names it
    model: str = ""  # componentModelEn: the maker's part number


def stock(lcsc: str, *, fetch: Fetch | None = None) -> Stock | None:
    """Look up one part's live stock by LCSC code. Returns None when the
    search genuinely finds nothing matching - matching is exact, never
    substring/fuzzy, since componentCode fields can contain a
    similar-but-wrong code."""
    hits = search(lcsc, fetch=fetch)
    for c in hits:
        if c.get("componentCode") == lcsc:
            return Stock(
                lcsc=lcsc,
                stock=c.get("stockCount", 0),
                library=c.get("componentLibraryType") or "?",
                description=c.get("describe", ""),
                brand=c.get("componentBrandEn") or "",
                model=c.get("componentModelEn") or "",
            )
    return None


def row(c: dict) -> str:
    """Format one catalogue hit as a printable row: price at quantity 100,
    and the Basic/Extended library-type mapping."""
    price = ""
    for p in c.get("componentPrices") or []:
        end = p["endNumber"] if p["endNumber"] > 0 else 10**9
        if p["startNumber"] <= 100 <= end:
            price = f"${p['productPrice']:.4f}"
            break
    lib = {"base": "BASIC", "expand": "extended"}.get(
        c.get("componentLibraryType"), c.get("componentLibraryType") or "?"
    )
    # The catalogue's text is the supplier's, and goes to a terminal.
    return printable(
        f"{c['componentCode']:<10} {lib:<8} {c['stockCount']:>8,}  "
        f"{price:>8}  {c.get('componentBrandEn', '')[:18]:<18} "
        f"{c.get('componentModelEn', '')[:26]:<26} {c.get('describe', '')[:60]}"
    )
