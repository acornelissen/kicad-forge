"""DigiKey stock by manufacturer part number, from DigiKey's Product
Information API (v4).

Like kforge.source.mouser, this answers SRC-LIVE for houses that buy a
board's parts by MPN from global distributors.

The credentials are the user's own DigiKey API application, read from
DIGIKEY_CLIENT_ID and DIGIKEY_CLIENT_SECRET and nowhere else. They are
traded for a bearer token (OAuth 2 client credentials), which is kept in
this process's memory only, for as long as DigiKey says it lasts. The
requests are made in this process (urllib) rather than through curl, whose
arguments any user on the machine can read in a process list. No
credential or token appears in an error, a finding or anything printed: a
reply that quotes one has it written out.

Stateless apart from the token, and loud: a transport failure, an HTTP
error or a reply that is not the shape DigiKey sends raises SourceError,
never an empty answer that would read as "not listed".

Shapes are from DigiKey's live API (read 2026-12-28): POST
/v1/oauth2/token with the form fields client_id, client_secret and
grant_type=client_credentials answers {"access_token", "expires_in",
"token_type": "Bearer"}; POST /products/v4/search/keyword with
{"Keywords": MPN, "Limit": n} answers {"ExactMatches": [...], "Products":
[...]}. ExactMatches holds every maker's part under that MPN, but no more
than Limit of them, so the page is asked at its largest. Each match carries
ManufacturerProductNumber, Manufacturer.Name, QuantityAvailable (null for
a part DigiKey does not stock, whose packages then each read 0 in
ProductVariations[].QuantityAvailableforPackageType), ProductStatus.Status
("Active", "Obsolete", "Not For New Designs", ...) and
ProductVariations[].DigiKeyProductNumber. The productdetails endpoint is
not used: it answers 404 for an MPN two makers share.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from kforge import ForgeError
from kforge.source.jlcpcb import SourceError
from kforge.source.listing import Listing
from kforge.source.reply import not_json, shown

NAME = "DigiKey"
ID_ENV = "DIGIKEY_CLIENT_ID"
SECRET_ENV = "DIGIKEY_CLIENT_SECRET"
TOKEN_URL = "https://api.digikey.com/v1/oauth2/token"
SEARCH_URL = "https://api.digikey.com/products/v4/search/keyword"
LIMIT = 50  # the largest page DigiKey answers with
MAX_LEN = 250  # kforge's own bound on a keyword; MPNs run far shorter
_TIMEOUT_S = 30
_MAX_REPLY = 8 * 1024 * 1024  # a page of 50 products runs to a few hundred kB
_ATTEMPTS = 3
_BACKOFF_S = 1.0
_WORKERS = 4  # one request per MPN; DigiKey also limits requests per minute
_EARLY_S = 60  # a token is renewed this long before DigiKey says it ends

# Takes a keyword search's request body, returns the reply text. The
# default sends it to DigiKey with a token; tests pass their own and never
# see a credential.
Fetch = Callable[[bytes], str]


def credentials() -> tuple[str, str] | None:
    """The user's DigiKey client id and secret, or None when neither is set.
    One without the other is a setup mistake, said as one."""
    cid = os.environ.get(ID_ENV, "").strip()
    secret = os.environ.get(SECRET_ENV, "").strip()
    if not cid and not secret:
        return None
    if not cid or not secret:
        missing = ID_ENV if not cid else SECRET_ENV
        raise ForgeError(
            f"{missing} is not set, though "
            f"{SECRET_ENV if not cid else ID_ENV} is: DigiKey needs both"
        )
    return cid, secret


def searchable(mpn: str) -> bool:
    """Whether DigiKey can be asked for `mpn`."""
    return 0 < len(mpn.strip()) <= MAX_LEN


def _scrub(text: str, secrets: tuple[str, ...]) -> str:
    """TEXT with each secret written out, as typed and as a URL carries it.
    Done before shown() cuts text short, so no part of one survives a cut."""
    for secret in secrets:
        if not secret:
            continue
        for form in {
            secret,
            urllib.parse.quote(secret, safe=""),
            urllib.parse.quote_plus(secret),
        }:
            text = text.replace(form, "***")
    return text


def _problem(data: bytes, secrets: tuple[str, ...]) -> str:
    """What an error reply says, from its detail or title, scrubbed."""
    try:
        said = json.loads(data.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return ""
    if not isinstance(said, dict):
        return ""
    text = str(said.get("detail") or said.get("title") or "")
    return shown(_scrub(text, secrets), 160) if text else ""


def _post(
    url: str, body: bytes, headers: dict[str, str], secrets: tuple[str, ...]
) -> bytes:
    """POST with retries for a dropped transfer; an HTTP answer is not
    retried. HTTPError passes up for the caller to word."""
    last = ""
    for attempt in range(1, _ATTEMPTS + 1):
        request = urllib.request.Request(url, data=body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as reply:
                data = reply.read(_MAX_REPLY + 1)
            if len(data) > _MAX_REPLY:
                raise SourceError(f"DigiKey's reply is over {_MAX_REPLY} bytes")
            return data
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            last = shown(_scrub(str(reason), secrets))
        if attempt < _ATTEMPTS:
            time.sleep(_BACKOFF_S * attempt)
    raise SourceError(f"could not reach DigiKey after {_ATTEMPTS} attempts: {last}")


def _http_error(e: urllib.error.HTTPError, what: str, secrets) -> SourceError:
    said = _problem(e.read(), secrets)
    hint = {
        401: "the credentials were refused",
        403: "the application may not have Product Information V4 enabled",
        429: "over DigiKey's request limit; wait and run this again",
    }.get(e.code, "")
    words = "; ".join(x for x in (hint, said) if x)
    return SourceError(
        f"DigiKey answered HTTP {e.code} to {what}" + (f": {words}" if words else "")
    )


class _Token:
    """The bearer token, and when to stop using it (time.monotonic())."""

    token: str = ""
    until: float = 0.0


def http_fetch(client_id: str, secret: str) -> Fetch:
    """A Fetch that searches DigiKey, with a token got and renewed as needed.
    Safe to call from several threads at once."""
    lock = threading.Lock()
    held = _Token()

    def secrets() -> tuple[str, ...]:
        return (client_id, secret, held.token)

    def token(renew: bool = False) -> str:
        with lock:
            if renew or not held.token or time.monotonic() >= held.until:
                body = urllib.parse.urlencode(
                    {
                        "client_id": client_id,
                        "client_secret": secret,
                        "grant_type": "client_credentials",
                    }
                ).encode()
                try:
                    data = _post(
                        TOKEN_URL,
                        body,
                        {
                            "Content-Type": "application/x-www-form-urlencoded",
                            "Accept": "application/json",
                        },
                        secrets(),
                    )
                except urllib.error.HTTPError as e:
                    raise _http_error(e, "the token request", secrets()) from None
                try:
                    said = json.loads(data.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    raise SourceError(
                        f"DigiKey's token reply: {not_json(_scrub(data.decode('utf-8', errors='replace'), secrets()))}"
                    ) from None
                access = said.get("access_token") if isinstance(said, dict) else None
                life = said.get("expires_in") if isinstance(said, dict) else None
                if not isinstance(access, str) or not access:
                    raise SourceError("DigiKey's token reply has no access_token")
                if isinstance(life, bool) or not isinstance(life, int | float):
                    life = 0
                held.token = access
                held.until = time.monotonic() + max(0.0, float(life) - _EARLY_S)
            return held.token

    def fetch(body: bytes) -> str:
        for renew in (False, True):
            headers = {
                "Authorization": f"Bearer {token(renew)}",
                "X-DIGIKEY-Client-Id": client_id,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            try:
                data = _post(SEARCH_URL, body, headers, secrets())
            except urllib.error.HTTPError as e:
                if e.code == 401 and not renew:
                    continue  # the token ran out early: get a new one, once
                raise _http_error(e, "a search", secrets()) from None
            return data.decode("utf-8", errors="replace")
        raise AssertionError("unreachable")

    return fetch


def _matches(text: str, secrets: tuple[str, ...]) -> list[dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise SourceError(f"DigiKey: {not_json(_scrub(text, secrets))}") from None
    if not isinstance(data, dict):
        raise SourceError("DigiKey: the reply is not a JSON object")
    exact = data.get("ExactMatches") or []
    if not isinstance(exact, list):
        raise SourceError("DigiKey: ExactMatches is not a list")
    if len(exact) >= LIMIT:
        raise SourceError(
            f"DigiKey: {len(exact)} exact matches fill a page, so some may be missing"
        )
    return [m for m in exact if isinstance(m, dict)]


def _count(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _stock(m: dict, variations: list) -> int | None:
    """QuantityAvailable, or, where DigiKey leaves it null (a part it does
    not stock), the fullest package's QuantityAvailableforPackageType. The
    packages are not added up: cut tape and Digi-Reel are cut from the same
    reels, so each shows the same parts."""
    total = _count(m.get("QuantityAvailable"))
    if total is not None:
        return total
    each = [
        q
        for v in variations
        if isinstance(v, dict)
        and (q := _count(v.get("QuantityAvailableforPackageType"))) is not None
    ]
    return max(each) if each else None


def _listing(m: dict) -> Listing | None:
    mpn = m.get("ManufacturerProductNumber")
    if not isinstance(mpn, str) or not mpn:
        return None
    maker = m.get("Manufacturer")
    status = m.get("ProductStatus")
    variations = m.get("ProductVariations") or []
    if not isinstance(variations, list):
        variations = []
    first = variations[0] if variations else {}
    return Listing(
        distributor=NAME,
        mpn=mpn,
        manufacturer=str(maker.get("Name") or "") if isinstance(maker, dict) else "",
        stock=_stock(m, variations),
        distributor_pn=str(first.get("DigiKeyProductNumber") or "")
        if isinstance(first, dict)
        else "",
        lifecycle=str(status.get("Status") or "") if isinstance(status, dict) else "",
    )


def search(
    mpns: list[str], *, fetch: Fetch, secrets: tuple[str, ...] = ()
) -> list[Listing]:
    """Every part DigiKey lists under any of `mpns` exactly, one search per
    MPN. Each MPN must be searchable(). `secrets` are only used to keep them
    out of error text."""
    for mpn in mpns:
        if not searchable(mpn):
            raise ValueError(f"not a part number DigiKey can search: {mpn!r}")

    def one(mpn: str) -> list[Listing]:
        body = json.dumps({"Keywords": mpn, "Limit": LIMIT}).encode()
        found = [_listing(m) for m in _matches(fetch(body), secrets)]
        return [x for x in found if x is not None]

    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        return [hit for hits in pool.map(one, mpns) for hit in hits]
