"""DigiKey stock for houses that buy by MPN (kforge.source.digikey), and
SRC-LIVE asking more than one distributor.

Replies follow the shapes DigiKey's live API sent on 2026-12-28; no test
reaches the network or holds a credential.
"""

import io
import json
import urllib.error
from email.message import Message

import pytest

from kforge import ForgeError
from kforge.gates.base import Context
from kforge.gates.src_live import (
    DIGIKEY_FETCH_KEY,
    FETCH_KEY,
    MOUSER_FETCH_KEY,
    SrcLive,
    _distributors,
)
from kforge.source import digikey
from kforge.source.jlcpcb import SourceError
from tests.test_mouser import PCB, _catalogue, _part

CID, SECRET, TOKEN = "client-id-value", "client-secret-value", "bearer-token-value"


def _match(mpn, maker, qty=1200, status="Active", dk_pn=None):
    return {
        "ManufacturerProductNumber": mpn,
        "Manufacturer": {"Id": 1, "Name": maker},
        "QuantityAvailable": qty,
        "ProductStatus": {"Id": 0, "Status": status},
        "ProductVariations": [{"DigiKeyProductNumber": dk_pn or f"{mpn}-ND"}],
    }


class _shelf:
    """A digikey Fetch answering a keyword search with each match whose MPN
    was asked for; it keeps what it was asked."""

    def __init__(self, *matches):
        self.matches = matches
        self.asked: list[dict] = []

    def __call__(self, body: bytes) -> str:
        req = json.loads(body)
        self.asked.append(req)
        exact = [
            m for m in self.matches if m["ManufacturerProductNumber"] == req["Keywords"]
        ]
        return json.dumps(
            {"ExactMatches": exact, "Products": exact, "ProductsCount": 1}
        )


def _run(tmp_path, *, mouser=None, dk=None, build=None):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    extra = f"build_qty = {build}\n" if build else ""
    (tmp_path / "kforge.toml").write_text(f'[board]\nfab = "nextpcb"\n{extra}')

    def lcsc(url, body):
        raise AssertionError("an MPN-sourcing house must not query LCSC")

    extras = {FETCH_KEY: lcsc}
    if mouser is not None:
        extras[MOUSER_FETCH_KEY] = mouser
    if dk is not None:
        extras[DIGIKEY_FETCH_KEY] = dk
    return SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras=extras))


def _down(name):
    def fetch(body):
        raise SourceError(f"could not reach {name} after 3 attempts: timed out")

    return fetch


# --- the source module ----------------------------------------------------


def test_search_reads_every_exact_match_one_mpn_at_a_time():
    shelf = _shelf(
        _match("MBR0540", "SMC Diode Solutions", qty=394),
        _match("MBR0540", "onsemi", qty=None, status="Obsolete"),
        _match("TPS63802DLAR", "Texas Instruments"),
    )
    found = digikey.search(["MBR0540", "TPS63802DLAR"], fetch=shelf)
    assert sorted(req["Keywords"] for req in shelf.asked) == ["MBR0540", "TPS63802DLAR"]
    # Limit trims ExactMatches as well as Products: the page is asked whole.
    assert {req["Limit"] for req in shelf.asked} == {digikey.LIMIT}
    onsemi = next(x for x in found if x.manufacturer == "onsemi")
    assert onsemi.distributor == "DigiKey"
    assert onsemi.stock is None and onsemi.obsolete and not onsemi.aging
    smc = next(x for x in found if x.manufacturer == "SMC Diode Solutions")
    assert smc.stock == 394 and smc.distributor_pn == "MBR0540-ND"
    assert not smc.obsolete and not smc.aging


def test_stock_falls_back_to_the_fullest_package_when_the_total_is_null():
    """SWPA3015S470MT on 2026-12-28: QuantityAvailable null, its one
    package 0. MAX17048G+T10 shows cut tape and Digi-Reel holding the same
    20,625 parts, so the packages are not added up."""
    unstocked = _match("SWPA3015S470MT", "Sunlord", qty=None)
    unstocked["ProductVariations"] = [
        {"DigiKeyProductNumber": "X-ND", "QuantityAvailableforPackageType": 0}
    ]
    stocked = _match("MAX17048G+T10", "Analog Devices", qty=None)
    stocked["ProductVariations"] = [
        {"DigiKeyProductNumber": f"{n}-ND", "QuantityAvailableforPackageType": q}
        for n, q in (("TR", 20000), ("CT", 20625), ("DKR", 20625))
    ]
    hits = digikey.search(
        ["SWPA3015S470MT", "MAX17048G+T10"], fetch=_shelf(unstocked, stocked)
    )
    assert {h.mpn: h.stock for h in hits} == {
        "SWPA3015S470MT": 0,
        "MAX17048G+T10": 20625,
    }


def test_not_for_new_designs_is_aging_and_active_is_not():
    shelf = _shelf(_match("GRM188R60J106ME84J", "Murata", status="Not For New Designs"))
    (hit,) = digikey.search(["GRM188R60J106ME84J"], fetch=shelf)
    assert hit.aging and not hit.obsolete


def test_a_full_page_of_exact_matches_is_an_error_not_a_short_answer():
    many = [_match("X123", f"Maker {i}") for i in range(digikey.LIMIT)]
    with pytest.raises(SourceError, match="fill a page"):
        digikey.search(["X123"], fetch=_shelf(*many))


@pytest.mark.parametrize(
    "text", ["<!doctype html><p>busy", "[]", '{"ExactMatches": 3}']
)
def test_a_reply_that_is_not_digikeys_shape_is_an_error(text):
    with pytest.raises(SourceError):
        digikey.search(["TPS63802DLAR"], fetch=lambda body: text)


def test_the_credentials_come_only_from_the_environment(monkeypatch):
    assert digikey.credentials() is None
    monkeypatch.setenv(digikey.ID_ENV, " id ")
    monkeypatch.setenv(digikey.SECRET_ENV, "secret")
    assert digikey.credentials() == ("id", "secret")


def test_one_credential_without_the_other_names_the_missing_one(monkeypatch):
    monkeypatch.setenv(digikey.ID_ENV, CID)
    with pytest.raises(ForgeError) as e:
        digikey.credentials()
    assert digikey.SECRET_ENV in str(e.value) and CID not in str(e.value)


class _Reply:
    def __init__(self, data: bytes):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        return self.data[:n]


class _DigiKey:
    """urlopen standing in for DigiKey: a token for the right credentials,
    and searches that need the token. `refuse` lists HTTP codes to answer
    the next searches with, one each."""

    def __init__(self, refuse=()):
        self.tokens = 0
        self.searches: list[dict] = []
        self.refuse = list(refuse)

    def __call__(self, request, timeout):
        if request.full_url == digikey.TOKEN_URL:
            assert CID in request.data.decode() and SECRET in request.data.decode()
            self.tokens += 1
            return _Reply(
                json.dumps(
                    {"access_token": f"{TOKEN}{self.tokens}", "expires_in": 599}
                ).encode()
            )
        assert request.full_url == digikey.SEARCH_URL
        headers = {k.lower(): v for k, v in request.header_items()}
        assert headers["authorization"].startswith(f"Bearer {TOKEN}")
        assert headers["x-digikey-client-id"] == CID
        self.searches.append(headers)
        if self.refuse:
            code = self.refuse.pop(0)
            body = json.dumps(
                {
                    "title": "Unauthorized",
                    "detail": f"bad token {headers['authorization']}",
                }
            ).encode()
            raise urllib.error.HTTPError(
                request.full_url, code, "no", Message(), io.BytesIO(body)
            )
        return _Reply(b'{"ExactMatches": []}')


def test_a_token_is_got_once_and_used_for_every_search(monkeypatch):
    api = _DigiKey()
    monkeypatch.setattr(digikey.urllib.request, "urlopen", api)
    fetch = digikey.http_fetch(CID, SECRET)
    for _ in range(3):
        fetch(b"{}")
    assert api.tokens == 1 and len(api.searches) == 3


def test_a_refused_token_is_renewed_once(monkeypatch):
    api = _DigiKey(refuse=[401])
    monkeypatch.setattr(digikey.urllib.request, "urlopen", api)
    digikey.http_fetch(CID, SECRET)(b"{}")
    assert api.tokens == 2
    assert api.searches[-1]["authorization"] == f"Bearer {TOKEN}2"


def test_an_http_error_never_shows_a_credential_or_the_token(monkeypatch):
    api = _DigiKey(refuse=[401, 401])
    monkeypatch.setattr(digikey.urllib.request, "urlopen", api)
    with pytest.raises(SourceError) as e:
        digikey.http_fetch(CID, SECRET)(b"{}")
    said = str(e.value)
    assert "401" in said and "refused" in said
    for secret in (CID, SECRET, TOKEN):
        assert secret not in said


def test_over_the_request_limit_says_so(monkeypatch):
    monkeypatch.setattr(digikey.urllib.request, "urlopen", _DigiKey(refuse=[429]))
    with pytest.raises(SourceError, match="request limit"):
        digikey.http_fetch(CID, SECRET)(b"{}")


def test_a_dropped_transfer_is_retried_and_its_error_never_shows_a_secret(
    monkeypatch,
):
    calls = []

    def urlopen(request, timeout):
        calls.append(request.full_url)
        raise urllib.error.URLError(f"failed for {SECRET}")

    monkeypatch.setattr(digikey.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(digikey.time, "sleep", lambda s: None)
    with pytest.raises(SourceError) as e:
        digikey.http_fetch(CID, SECRET)(b"{}")
    assert len(calls) == digikey._ATTEMPTS
    assert SECRET not in str(e.value)


# --- SRC-LIVE asking both --------------------------------------------------


def test_a_part_mouser_does_not_list_passes_when_digikey_does(tmp_path):
    """Maintainer's decision, 2026-12-28: a house buying by MPN buys from
    whoever has the part. MAX17048G+T10 was such a part: not at Mouser,
    20,000 at DigiKey."""
    r = _run(
        tmp_path,
        mouser=_catalogue(_part("TPS63802DLAR", "Texas Instruments")),
        dk=_shelf(_match("SM03B-SRSS-TB(LF)(SN)", "JST")),
    )
    assert r.status == "pass", r.findings
    assert "2 MPN(s) checked at Mouser and DigiKey" in r.evidence


def test_a_part_no_distributor_lists_fails_and_names_them(tmp_path):
    r = _run(
        tmp_path,
        mouser=_catalogue(_part("TPS63802DLAR", "Texas Instruments")),
        dk=_shelf(),
    )
    assert [f.key for f in r.findings] == ["SM03B-SRSS-TB(LF)(SN)"]
    assert "neither DigiKey nor Mouser lists it" in r.findings[0].detail


def test_a_part_listed_elsewhere_under_another_maker_says_where(tmp_path):
    r = _run(
        tmp_path,
        mouser=_catalogue(_part("SM03B-SRSS-TB(LF)(SN)", "JST")),
        dk=_shelf(_match("TPS63802DLAR", "Analog Devices")),
    )
    assert [f.key for f in r.findings] == ["TPS63802DLAR"]
    assert "Analog Devices at DigiKey" in r.findings[0].detail


def test_obsolete_at_one_distributor_and_sold_at_another_is_named_not_failed(
    tmp_path,
):
    """Maintainer's decision, 2026-12-28: obsolete fails only when every
    distributor listing the part says so. CL21A226MAQNNNE read Obsolete at
    DigiKey and End of Life at Mouser on that day."""
    r = _run(
        tmp_path,
        mouser=_catalogue(
            _part("SM03B-SRSS-TB(LF)(SN)", "JST"),
            _part("TPS63802DLAR", "Texas Instruments", lifecycle="End of Life"),
        ),
        dk=_shelf(_match("TPS63802DLAR", "Texas Instruments", None, "Obsolete")),
    )
    assert r.status == "pass", r.findings
    assert (
        "lifecycle, not failed: TPS63802DLAR (DigiKey: Obsolete, Mouser: End of Life)"
        in r.evidence
    )


def test_obsolete_at_every_distributor_fails(tmp_path):
    r = _run(
        tmp_path,
        mouser=_catalogue(
            _part("SM03B-SRSS-TB(LF)(SN)", "JST"),
            _part("TPS63802DLAR", "TI", in_stock=None, lifecycle="Obsolete"),
        ),
        dk=_shelf(_match("TPS63802DLAR", "Texas Instruments", None, "Obsolete")),
    )
    assert [f.key for f in r.findings] == ["obsolete:TPS63802DLAR"]
    assert "DigiKey, Mouser" in r.findings[0].detail


def test_a_build_is_judged_on_the_fullest_shelf(tmp_path):
    """U1 and U2 share TPS63802DLAR: 20 boards need 40."""
    r = _run(
        tmp_path,
        mouser=_catalogue(
            _part("SM03B-SRSS-TB(LF)(SN)", "JST"),
            _part("TPS63802DLAR", "Texas Instruments", in_stock="39"),
        ),
        dk=_shelf(_match("TPS63802DLAR", "Texas Instruments", qty=40)),
        build=20,
    )
    assert r.status == "pass" and "short" not in r.evidence


def test_one_distributor_down_still_passes_what_the_other_lists(tmp_path):
    r = _run(
        tmp_path,
        mouser=_down("Mouser"),
        dk=_shelf(_match("TPS63802DLAR", "Texas Instruments")),
    )
    # TPS63802DLAR is listed at DigiKey; the JST part may be at Mouser.
    assert [f.key for f in r.findings] == ["unchecked:SM03B-SRSS-TB(LF)(SN)"]
    assert "Mouser could not be asked" in r.findings[0].detail
    assert "checked at DigiKey" in r.evidence
    assert "Mouser could not be asked" in r.evidence


def test_every_distributor_down_leaves_each_part_unchecked(tmp_path):
    r = _run(tmp_path, mouser=_down("Mouser"), dk=_down("DigiKey"))
    assert sorted(f.key for f in r.findings) == [
        "unchecked:SM03B-SRSS-TB(LF)(SN)",
        "unchecked:TPS63802DLAR",
    ]
    assert r.status == "fail"


def test_each_distributor_with_credentials_is_asked(tmp_path, monkeypatch):
    ctx = Context(repo=tmp_path)
    assert _distributors(ctx) == []
    monkeypatch.setenv(digikey.ID_ENV, CID)
    monkeypatch.setenv(digikey.SECRET_ENV, SECRET)
    assert [d.name for d in _distributors(ctx)] == ["DigiKey"]
    monkeypatch.setenv("MOUSER_API_KEY", "k")
    assert [d.name for d in _distributors(ctx)] == ["Mouser", "DigiKey"]


def test_without_credentials_the_evidence_names_digikeys(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "pcbway"\n')
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "pass" and "not checked" in r.evidence
    assert digikey.ID_ENV in r.evidence and digikey.SECRET_ENV in r.evidence
