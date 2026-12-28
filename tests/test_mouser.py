"""Mouser stock for houses that buy by MPN (kforge.source.mouser, SRC-LIVE).

Replies follow the shapes in Mouser's Swagger document; no test reaches
the network or holds a key.
"""

import json
import urllib.error
from email.message import Message

import pytest

from kforge.facts.identity import load_makers, same_maker
from kforge.gates.base import Context
from kforge.gates.src_live import FETCH_KEY, MOUSER_FETCH_KEY, SrcLive
from kforge.source import mouser
from kforge.source.jlcpcb import SourceError

PCB = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))
  (footprint "J" (layer "F.Cu") (at 0 0)
    (property "Reference" "J1") (property "MPN" "SM03B-SRSS-TB(LF)(SN)")
    (property "Manufacturer" "JST")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "U" (layer "F.Cu") (at 5 0)
    (property "Reference" "U1") (property "MPN" "TPS63802DLAR")
    (property "Manufacturer" "TI")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "U" (layer "F.Cu") (at 9 0)
    (property "Reference" "U2") (property "MPN" "TPS63802DLAR")
    (property "Manufacturer" "Texas Instruments")
    (pad "1" smd rect (at 0 0) (size 1 1))))
"""


def _reply(*parts, errors=()):
    return json.dumps(
        {
            "Errors": list(errors),
            "SearchResults": {"NumberOfResult": len(parts), "Parts": list(parts)},
        }
    )


def _part(mpn, maker, in_stock="1200", availability=None, lifecycle=None):
    return {
        "ManufacturerPartNumber": mpn,
        "Manufacturer": maker,
        "AvailabilityInStock": in_stock,
        "Availability": availability or (f"{in_stock} In Stock" if in_stock else ""),
        "MouserPartNumber": f"999-{mpn}",
        "LifecycleStatus": lifecycle,
    }


class _catalogue:
    """A Fetch answering with each listed part whose MPN was asked for; it
    keeps what it was asked."""

    def __init__(self, *parts):
        self.parts = parts
        self.asked: list[list[str]] = []

    def __call__(self, body: bytes) -> str:
        req = json.loads(body)["SearchByPartRequest"]
        assert req["partSearchOptions"] == "Exact"
        wanted = req["mouserPartNumber"].split("|")
        self.asked.append(wanted)
        return _reply(*[p for p in self.parts if p["ManufacturerPartNumber"] in wanted])


def _run(tmp_path, fetch, fab="nextpcb", build=None):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    extra = f"build_qty = {build}\n" if build else ""
    (tmp_path / "kforge.toml").write_text(f'[board]\nfab = "{fab}"\n{extra}')

    def lcsc(url, body):
        raise AssertionError("an MPN-sourcing house must not query LCSC")

    return SrcLive().run(
        Context(
            repo=tmp_path, pcb=pcb, extras={FETCH_KEY: lcsc, MOUSER_FETCH_KEY: fetch}
        )
    )


# --- the source module ----------------------------------------------------


def test_search_asks_ten_part_numbers_at_a_time():
    fetch = _catalogue()
    mouser.search([f"PART{i:03d}" for i in range(23)], fetch=fetch)
    assert [len(a) for a in fetch.asked] == [10, 10, 3]


def test_search_reads_stock_from_either_field():
    fetch = _catalogue(
        _part("AAA1", "X", in_stock="1,234"),  # not digits: falls to Availability
        _part("BBB2", "X", in_stock=None, availability="56 In Stock"),
        _part("CCC3", "X", in_stock="0", availability="On Order"),
        _part("DDD4", "X", in_stock=None, availability="Non-Stocked"),
    )
    got = {
        p.mpn: p.stock
        for p in mouser.search(["AAA1", "BBB2", "CCC3", "DDD4"], fetch=fetch)
    }
    assert got == {"AAA1": 1234, "BBB2": 56, "CCC3": 0, "DDD4": None}


def test_an_errors_entry_is_an_error_and_never_shows_the_key():
    key = "0f1e2d3c-aaaa-bbbb-cccc-0123456789ab"

    def fetch(body):
        return _reply(
            errors=[{"Code": "Invalid", "Message": f"key {key} is not valid"}]
        )

    with pytest.raises(SourceError) as e:
        mouser.search(["TPS63802DLAR"], fetch=fetch, key=key)
    assert "Invalid" in str(e.value) and key not in str(e.value)


@pytest.mark.parametrize(
    "text",
    [
        "<!DOCTYPE html><html>busy</html>",
        "",
        "[]",
        '{"Errors": [], "SearchResults": null}',
    ],
)
def test_a_reply_that_is_not_mousers_shape_is_an_error(text):
    with pytest.raises(SourceError):
        mouser.search(["TPS63802DLAR"], fetch=lambda body: text)


def test_a_part_number_mouser_cannot_take_is_refused_before_asking():
    for bad in ["AB", "X" * 41, "A|B|C"]:
        assert not mouser.searchable(bad)
        with pytest.raises(ValueError):
            mouser.search([bad], fetch=lambda body: pytest.fail("asked"))


def test_the_key_comes_only_from_the_environment(monkeypatch):
    monkeypatch.delenv(mouser.KEY_ENV, raising=False)
    assert mouser.api_key() is None
    monkeypatch.setenv(mouser.KEY_ENV, "  ")
    assert mouser.api_key() is None
    monkeypatch.setenv(mouser.KEY_ENV, "abc")
    assert mouser.api_key() == "abc"


def test_an_http_error_names_the_status_not_the_url(monkeypatch):
    key = "secret-key-value"

    def urlopen(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 403, "Forbidden", Message(), None
        )

    monkeypatch.setattr(mouser.urllib.request, "urlopen", urlopen)
    with pytest.raises(SourceError) as e:
        mouser.http_fetch(key)(b"{}")
    assert "403" in str(e.value) and key not in str(e.value)


def test_a_dropped_transfer_is_retried_and_its_error_never_shows_the_key(monkeypatch):
    key = "secret-key-value"
    calls = []

    def urlopen(request, timeout):
        calls.append(request.full_url)
        raise urllib.error.URLError(f"failed for {request.full_url}")

    monkeypatch.setattr(mouser.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(mouser.time, "sleep", lambda s: None)
    with pytest.raises(SourceError) as e:
        mouser.http_fetch(key)(b"{}")
    assert len(calls) == mouser._ATTEMPTS
    assert key not in str(e.value)


def test_makers_compare_by_token_and_by_name():
    makers = load_makers()
    assert same_maker("TI", "Texas Instruments", makers)
    assert not same_maker("TI", "Analog Devices", makers)
    assert same_maker("Acme Widgets Inc.", "ACME WIDGETS", makers)


# --- SRC-LIVE with a key ---------------------------------------------------


def test_every_mpn_listed_with_stock_passes(tmp_path):
    fetch = _catalogue(
        _part("SM03B-SRSS-TB(LF)(SN)", "JST"),
        _part("TPS63802DLAR", "Texas Instruments"),
    )
    r = _run(tmp_path, fetch)
    assert r.status == "pass", r.findings
    assert "2 MPN(s) checked at Mouser" in r.evidence
    assert fetch.asked == [["SM03B-SRSS-TB(LF)(SN)", "TPS63802DLAR"]]  # one ask per MPN


def test_an_mpn_mouser_does_not_list_fails(tmp_path):
    r = _run(tmp_path, _catalogue(_part("TPS63802DLAR", "Texas Instruments")))
    assert [f.key for f in r.findings] == ["SM03B-SRSS-TB(LF)(SN)"]
    assert "does not list" in r.findings[0].detail


def test_an_mpn_listed_only_under_another_maker_fails_and_says_whose(tmp_path):
    r = _run(
        tmp_path,
        _catalogue(
            _part("SM03B-SRSS-TB(LF)(SN)", "JST"),
            _part("TPS63802DLAR", "Analog Devices"),
        ),
    )
    # U1 says "TI" and U2 "Texas Instruments": one maker, so one finding.
    assert [f.key for f in r.findings] == ["TPS63802DLAR"]
    assert "U1, U2" in r.findings[0].detail and "Analog Devices" in r.findings[0].detail


def test_none_on_mousers_shelf_is_named_but_does_not_fail(tmp_path):
    """Maintainer's decision, 2026-12-27: a house buying by MPN shops at many
    distributors, so one empty shelf is shown, not failed."""
    r = _run(
        tmp_path,
        _catalogue(
            _part(
                "SM03B-SRSS-TB(LF)(SN)", "JST", in_stock="0", availability="On Order"
            ),
            _part("TPS63802DLAR", "Texas Instruments"),
        ),
    )
    assert r.status == "pass"
    assert (
        "none on the shelf at Mouser, not failed: SM03B-SRSS-TB(LF)(SN)" in r.evidence
    )


def test_an_obsolete_part_fails_and_end_of_life_is_named(tmp_path):
    """Maintainer's decision, 2026-12-27: Obsolete fails; End of Life can
    still be bought, so it is shown, not failed. Mouser's obsolete listings
    carry no stock figure at all (MBR0540 in the live reply)."""
    r = _run(
        tmp_path,
        _catalogue(
            _part("SM03B-SRSS-TB(LF)(SN)", "JST", in_stock=None, lifecycle="Obsolete"),
            _part("TPS63802DLAR", "Texas Instruments", lifecycle="End of Life"),
        ),
    )
    assert [f.key for f in r.findings] == ["obsolete:SM03B-SRSS-TB(LF)(SN)"]
    assert "J1" in r.findings[0].detail and "Obsolete" in r.findings[0].detail
    assert "lifecycle, not failed: TPS63802DLAR (Mouser: End of Life)" in r.evidence
    assert "unreadable" not in r.evidence


def test_a_part_obsolete_from_one_listing_but_live_in_another_passes(tmp_path):
    r = _run(
        tmp_path,
        _catalogue(
            _part("SM03B-SRSS-TB(LF)(SN)", "JST", in_stock=None, lifecycle="Obsolete"),
            _part("SM03B-SRSS-TB(LF)(SN)", "JST"),
            _part("TPS63802DLAR", "Texas Instruments", lifecycle="New Product"),
        ),
    )
    assert r.status == "pass", r.findings
    assert "lifecycle" not in r.evidence


def test_mouser_unreachable_makes_each_mpn_unchecked(tmp_path):
    def fetch(body):
        raise SourceError("could not reach Mouser after 3 attempts: timed out")

    r = _run(tmp_path, fetch)
    assert sorted(f.key for f in r.findings) == [
        "unchecked:SM03B-SRSS-TB(LF)(SN)",
        "unchecked:TPS63802DLAR",
    ]
    assert r.status == "fail"


def test_without_a_key_stock_is_not_checked(tmp_path, monkeypatch):
    monkeypatch.delenv(mouser.KEY_ENV, raising=False)
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "pcbway"\n')
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "pass" and "not checked" in r.evidence
    assert mouser.KEY_ENV in r.evidence


def test_a_key_cut_short_in_a_long_error_is_still_hidden():
    key = "k" * 30 + "+/=end"  # needs URL quoting
    said = "x" * 185 + key  # shown() keeps 200 characters: the cut falls in the key

    for message in [said, said.replace(key, mouser.urllib.parse.quote(key, safe=""))]:
        with pytest.raises(SourceError) as e:
            mouser.search(
                ["TPS63802DLAR"],
                fetch=lambda body, m=message: _reply(
                    errors=[{"Code": "E", "Message": m}]
                ),
                key=key,
            )
        assert "kkkkk" not in str(e.value)


def test_an_oversized_reply_is_refused(monkeypatch):
    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return b"x" * n

    monkeypatch.setattr(
        mouser.urllib.request, "urlopen", lambda request, timeout: Reply()
    )
    with pytest.raises(SourceError, match="over"):
        mouser.http_fetch("k")(b"{}")


def test_a_mouser_shelf_short_of_the_build_is_named_but_does_not_fail(tmp_path):
    """Maintainer's decision, 2026-12-28: as an empty Mouser shelf, a short
    one is shown, not failed. U1 and U2 share TPS63802DLAR: 20 boards need 40."""
    r = _run(
        tmp_path,
        _catalogue(
            _part("SM03B-SRSS-TB(LF)(SN)", "JST", in_stock="500"),
            _part("TPS63802DLAR", "Texas Instruments", in_stock="39"),
        ),
        build=20,
    )
    assert r.status == "pass", r.findings
    assert "short of a build of 20 at Mouser, not failed: TPS63802DLAR (39 of 40)" in (
        r.evidence
    )
