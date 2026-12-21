import json

import pytest

from kforge.source.jlcpcb import API, SourceError, row, search, stock


def _ok_response(items):
    return json.dumps({"code": 200, "data": {"componentPageInfo": {"list": items}}})


def test_search_parses(monkeypatch):
    calls = {}

    def fetch(url, body):
        calls["url"], calls["body"] = url, json.loads(body)
        return _ok_response(
            [
                {
                    "componentCode": "C25804",
                    "stockCount": 5000,
                    "componentLibraryType": "base",
                }
            ]
        )

    hits = search("10k 0603", fetch=fetch)
    assert calls["url"] == API
    assert calls["body"]["keyword"] == "10k 0603"
    assert hits[0]["componentCode"] == "C25804"


def test_search_loud_on_bad_code():
    with pytest.raises(SourceError):
        search("x", fetch=lambda u, b: json.dumps({"code": 403}))


def test_search_loud_on_non_json():
    with pytest.raises(SourceError):
        search("x", fetch=lambda u, b: "<html>akamai says no</html>")


# A reply is somebody else's text. On 2026-12-08 JLCPCB answered a run of
# stock lookups with its web page, and every part's finding carried 300
# bytes of that page across four lines of the gate's output.
PAGE = (
    '<!DOCTYPE html>\n<html lang="en">\n<head><script>(function(w,i,g)'
    "{w[g]=w[g]||[]})(window,'GTM-0000000','tags');</script>\n<title>x</title>"
)


def test_a_web_page_in_place_of_data_is_said_in_one_line():
    with pytest.raises(SourceError) as e:
        search("x", fetch=lambda u, b: PAGE)
    said = str(e.value)
    assert "\n" not in said
    assert "<" not in said
    assert "web page" in said
    assert "again" in said


def _replies(monkeypatch, *replies):
    """A fetch that answers with each of REPLIES in turn, and the waits the
    client made between them."""
    from kforge.source import jlcpcb

    waits, left = [], list(replies)
    monkeypatch.setattr(jlcpcb.time, "sleep", waits.append)
    return (lambda url, body: left.pop(0)), waits, left


def test_a_web_page_is_asked_again_once(monkeypatch):
    """The page is the service limiting requests, and a moment later it
    answers. Eleven boards gated in a row failed on it part after part."""
    good = _ok_response([{"componentCode": "C1", "stockCount": 5}])
    fetch, waits, left = _replies(monkeypatch, PAGE, good)
    assert search("C1", fetch=fetch)[0]["componentCode"] == "C1"
    assert len(waits) == 1 and waits[0] > 0 and left == []


def test_a_web_page_twice_is_the_error(monkeypatch):
    fetch, waits, left = _replies(monkeypatch, PAGE, PAGE, PAGE)
    with pytest.raises(SourceError, match="web page"):
        search("C1", fetch=fetch)
    assert len(waits) == 1 and len(left) == 1  # asked twice, not three times


def test_any_other_bad_reply_is_not_asked_again(monkeypatch):
    fetch, waits, left = _replies(monkeypatch, "garbage", "never read")
    with pytest.raises(SourceError):
        search("C1", fetch=fetch)
    assert waits == [] and left == ["never read"]


def test_a_reply_is_never_printed_as_it_arrived():
    """A terminal acts on an escape sequence, wherever it came from."""
    with pytest.raises(SourceError) as e:
        search("x", fetch=lambda u, b: "\x1b]0;owned\x07 not\r\njson " + "A" * 900)
    said = str(e.value)
    assert said.isprintable()
    assert len(said) < 200


def test_a_refusal_that_names_its_reason_keeps_it_printable():
    reply = json.dumps({"code": 403, "message": "no\x1b[2J\nsecond line"})
    with pytest.raises(SourceError) as e:
        search("x", fetch=lambda u, b: reply)
    assert str(e.value).isprintable()


def test_a_reply_of_the_wrong_shape_is_shown_on_one_line():
    reply = json.dumps({"code": 200, "data": {"note": "x\ny" * 200}})
    with pytest.raises(SourceError) as e:
        search("x", fetch=lambda u, b: reply)
    said = str(e.value)
    assert said.isprintable()
    assert len(said) < 200


def test_stock_exact_match_only():
    def fetch(u, b):
        return _ok_response(
            [
                {
                    "componentCode": "C258040",
                    "stockCount": 1,
                    "componentLibraryType": "expand",
                    "describe": "wrong part",
                },
                {
                    "componentCode": "C25804",
                    "stockCount": 73000,
                    "componentLibraryType": "base",
                    "describe": "10k 0603",
                },
            ]
        )

    s = stock("C25804", fetch=fetch)
    assert s is not None
    assert s.stock == 73000 and s.library == "base"


def test_stock_not_found_is_none():
    assert stock("C1", fetch=lambda u, b: _ok_response([])) is None


def test_a_part_the_catalogue_has_no_list_for_is_not_found():
    """JLCPCB answers a search that finds nothing with a null list, not an
    empty one: Seiko CPH3225A, C6048128, which JLCPCB's parts library pages
    list, crashed SRC-LIVE on dyad.ink Rev B main (2026-12-13)."""
    reply = json.dumps({"code": 200, "data": {"componentPageInfo": {"list": None}}})
    assert search("C6048128", fetch=lambda u, b: reply) == []
    assert stock("C6048128", fetch=lambda u, b: reply) is None


def test_search_normalizes_raw_exception_from_fetch():
    def fetch(u, b):
        raise ConnectionError("curl not found")

    with pytest.raises(SourceError):
        search("x", fetch=fetch)


class _Curl:
    """Stands in for subprocess.run: fails the first `failures` calls the
    way curl does on a dropped connection, then answers."""

    def __init__(
        self, failures, stderr="curl: (56) Recv failure: Connection reset by peer"
    ):
        self.failures, self.stderr, self.calls = failures, stderr, []

    def __call__(self, args, **kw):
        import subprocess

        self.calls.append(args)
        if len(self.calls) <= self.failures:
            return subprocess.CompletedProcess(args, 56, "", self.stderr)
        return subprocess.CompletedProcess(args, 0, '{"ok": 1}', "")


def test_curl_retries_a_dropped_connection(monkeypatch):
    """One run in six failed a good board on one part's lookup: a network
    blip blocked shipping. A failed transfer is tried again first."""
    from kforge.source import jlcpcb

    curl = _Curl(failures=2)
    monkeypatch.setattr(jlcpcb.subprocess, "run", curl)
    monkeypatch.setattr(jlcpcb.time, "sleep", lambda s: None)
    assert jlcpcb._curl_fetch("https://x", "{}") == '{"ok": 1}'
    assert len(curl.calls) == 3


def test_curl_names_why_it_failed(monkeypatch):
    """The finding read 'curl failed:' and nothing else: curl ran with -s,
    which also silences its own error message."""
    from kforge.source import jlcpcb

    curl = _Curl(failures=99)
    monkeypatch.setattr(jlcpcb.subprocess, "run", curl)
    monkeypatch.setattr(jlcpcb.time, "sleep", lambda s: None)
    with pytest.raises(
        SourceError, match=r"exit 56 after 3 attempts.*Connection reset"
    ):
        jlcpcb._curl_fetch("https://x", "{}")
    assert "-sS" in curl.calls[0]


def test_a_catalogue_row_is_printable_whatever_the_supplier_wrote():
    hit = {
        "componentCode": "C1",
        "stockCount": 5,
        "componentLibraryType": "base",
        "componentBrandEn": "ACME\x1b[2J",
        "componentModelEn": "X1",
        "describe": "10k\r\n\x1b]0;title\x07 resistor",
    }
    line = row(hit)
    assert line.isprintable()
    assert line.startswith("C1 ") and "resistor" in line
