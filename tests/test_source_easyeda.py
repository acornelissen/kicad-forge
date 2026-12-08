import json

import pytest

from kforge.source.easyeda import SourceError, component_pads


def _fetch_returning(body: str):
    def fetch(url: str) -> str:
        return body

    return fetch


def _fixture(pads):
    """A trimmed but real-shaped easyeda.com/api/products/{lcsc}/components
    response: pad geometry lives in packageDetail.dataStr.shape as
    '~'-delimited PAD~ lines - field 2 = x, field 3 = y, field 8 = number,
    EasyEDA's own 10-mil units, Y-down."""
    shape = [
        f"PAD~ELLIPSE~{x}~{y}~ignored~ignored~ignored~ignored~{n}~ignored"
        for n, x, y in pads
    ] + ["TRACK~ignored~this-is-not-a-pad-line"]
    return json.dumps(
        {
            "success": True,
            "result": {"packageDetail": {"dataStr": {"shape": shape}}},
        }
    )


def test_component_pads_parses_real_shaped_response():
    body = _fixture([("1", "1", "10"), ("2", "-1", "-10")])
    pads = component_pads("C2286", fetch=_fetch_returning(body))
    # EasyEDA stores 10-mil units (1 unit = 0.254mm) and Y-down;
    # component_pads reports mm, Y-up, to match kforge's own Land frame.
    assert pads == (("1", 0.254, -2.54), ("2", -0.254, 2.54))


def test_component_pads_not_found_raises():
    body = json.dumps({"success": False, "code": 404, "message": "Component not found"})
    with pytest.raises(SourceError, match="C1"):
        component_pads("C1", fetch=_fetch_returning(body))


def test_component_pads_missing_shape_key_raises():
    body = json.dumps({"success": True, "result": {"packageDetail": {}}})
    with pytest.raises(SourceError):
        component_pads("C2286", fetch=_fetch_returning(body))


def test_component_pads_not_json_raises():
    with pytest.raises(SourceError, match="not JSON"):
        component_pads("C2286", fetch=_fetch_returning("<html>not json</html>"))


def test_component_pads_never_prints_a_reply_as_it_arrived():
    page = "<!DOCTYPE html>\n<html>\n<head>\x1b[2J" + "x" * 900
    with pytest.raises(SourceError) as e:
        component_pads("C2286", fetch=_fetch_returning(page))
    said = str(e.value)
    assert said.isprintable()
    assert "<" not in said
    assert len(said) < 200


def test_component_pads_keeps_a_refusal_printable():
    body = json.dumps({"success": False, "code": 500, "message": "a\x1b[2J\nb"})
    with pytest.raises(SourceError) as e:
        component_pads("C1", fetch=_fetch_returning(body))
    assert str(e.value).isprintable()


def test_component_pads_transport_failure_raises_source_error():
    def broken_fetch(url: str) -> str:
        raise ConnectionError("no route to host")

    with pytest.raises(SourceError, match="fetch failed"):
        component_pads("C2286", fetch=broken_fetch)


def test_component_pads_are_relative_to_the_footprint_origin():
    """EasyEDA draws on a canvas and records the footprint's origin in its
    head (4000, 3000 on C83435). JLCPCB places that origin at the CPL
    coordinate, so pads are reported relative to it."""
    body = json.loads(_fixture([("1", "4005", "3000"), ("2", "3995", "3010")]))
    body["result"]["packageDetail"]["dataStr"]["head"] = {"x": 4000, "y": 3000}
    pads = component_pads("C83435", fetch=_fetch_returning(json.dumps(body)))
    assert pads == (
        ("1", pytest.approx(1.27), 0.0),
        ("2", pytest.approx(-1.27), pytest.approx(-2.54)),
    )
