import json

import pytest

from kforge.source.jlcpcb import API, SourceError, search, stock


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
    assert s.stock == 73000 and s.library == "base"


def test_stock_not_found_is_none():
    assert stock("C1", fetch=lambda u, b: _ok_response([])) is None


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
