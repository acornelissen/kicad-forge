"""kforge source basic-alt: Basic parts that could replace Extended passives.

A board went to quote with a 27 ohm and a 1.8 kohm resistor as Extended
parts where Basic 22 ohm and 2.2 kohm ones would have done.
"""

from __future__ import annotations

import json

import pytest

RES = "Chip Resistor - Surface Mount"
CAP = "Multilayer Ceramic Capacitors MLCC - SMD/SMT"


def _r(code, ohms, lib="base", package="0402", stock=1000):
    return {"componentCode": code, "componentLibraryType": lib, "stockCount": stock,
            "componentTypeEn": RES, "componentSpecificationEn": package,
            "attributes": [{"attribute_name_en": "Resistance",
                            "attribute_value_name": ohms}]}  # fmt: skip


def _c(code, farads, volts, lib="base", package="0402", die="X7R", stock=1000):
    return {"componentCode": code, "componentLibraryType": lib, "stockCount": stock,
            "componentTypeEn": CAP, "componentSpecificationEn": package,
            "attributes": [{"attribute_name_en": "Capacitance", "attribute_value_name": farads},
                           {"attribute_name_en": "Voltage Rating", "attribute_value_name": volts},
                           {"attribute_name_en": "Temperature Coefficient",
                            "attribute_value_name": die}]}  # fmt: skip


BASIC = [_r("C25092", "22Ω"), _r("C25105", "33Ω"), _r("C25879", "2.2kΩ"),
         _r("C25000", "1.5kΩ"), _r("C99", "27Ω", package="0603")]  # fmt: skip


@pytest.mark.parametrize(
    "text, value",
    [("27Ω", 27.0), ("1.8kΩ", 1800.0), ("1MΩ", 1e6), ("100nF", 1e-7),
     ("4.7uF", 4.7e-6), ("10pF", 1e-11), ("50V", 50.0), ("0Ω", 0.0),
     ("", None), (None, None), ("X7R", None)],
)  # fmt: skip
def test_catalogue_values_read_in_base_units(text, value):
    from kforge.source.basic_alt import quantity

    got = quantity(text)
    assert got == pytest.approx(value) if value is not None else got is None


def test_an_extended_resistor_gets_the_nearest_basic_value_either_side():
    from kforge.source.basic_alt import alternatives

    alts = alternatives(_r("C25100", "27Ω", lib="expand"), BASIC)
    assert [a.hit["componentCode"] for a in alts] == ["C25092", "C25105"]
    assert [round(a.change, 3) for a in alts] == [-0.185, 0.222]


def test_a_basic_part_of_the_same_value_is_the_only_alternative():
    from kforge.source.basic_alt import alternatives

    basic = [*BASIC, _r("C1", "27Ω", stock=5), _r("C2", "27Ω", stock=50)]
    (alt,) = alternatives(_r("C25100", "27Ω", lib="expand"), basic)
    assert alt.hit["componentCode"] == "C2"  # most stock of that value
    assert alt.change == 0


def test_another_package_is_never_an_alternative():
    from kforge.source.basic_alt import alternatives

    alts = alternatives(_r("X", "27Ω", lib="expand", package="0603"), BASIC)
    assert [a.hit["componentCode"] for a in alts] == ["C99"]


def test_a_value_beyond_every_basic_one_gets_one_side():
    from kforge.source.basic_alt import alternatives

    alts = alternatives(_r("X", "10kΩ", lib="expand"), BASIC)
    assert [a.hit["componentCode"] for a in alts] == ["C25879"]


def test_a_capacitor_s_alternative_is_rated_for_its_voltage():
    from kforge.source.basic_alt import alternatives, rating

    basic = [_c("C1", "1uF", "10V"), _c("C2", "1uF", "50V", die="X5R"),
             _c("C3", "2.2uF", "6.3V")]  # fmt: skip
    part = _c("X", "1uF", "25V", lib="expand")
    (alt,) = alternatives(part, basic)
    assert alt.hit["componentCode"] == "C2"
    assert rating(part) == " 25V X7R" and rating(alt.hit) == " 50V X5R"
    assert rating(BASIC[0]) == ""


def test_only_an_extended_resistor_or_capacitor_is_looked_at():
    from kforge.source.basic_alt import is_extended_passive

    assert is_extended_passive(_r("X", "27Ω", lib="expand"))
    assert not is_extended_passive(_r("X", "27Ω"))
    ic = {"componentLibraryType": "expand", "componentTypeEn": "DC-DC Converters"}
    assert not is_extended_passive(ic)


def _reply(rows, total=None):
    info = {"list": rows, "total": len(rows) if total is None else total}
    return json.dumps({"code": 200, "data": {"componentPageInfo": info}})


def test_basic_parts_reads_every_page_of_one_package():
    from kforge.source.jlcpcb import basic_parts

    asked = []
    pages = {1: [_r(f"A{i}", "1kΩ") for i in range(100)],
             2: [_r("B1", "1kΩ"), _r("B2", "1kΩ", package="0603")]}  # fmt: skip

    def fetch(url, body):
        b = json.loads(body)
        asked.append((b["keyword"], b["componentLibraryType"], b["currentPage"]))
        return _reply(pages[b["currentPage"]], total=102)

    found = basic_parts("0402", fetch=fetch)
    assert asked == [("0402", "base", 1), ("0402", "base", 2)]
    assert len(found) == 101  # the 0603 the search also matched is left out


def test_the_command_lists_each_extended_passive_with_its_refs(monkeypatch, capsys):
    from types import SimpleNamespace

    from kforge.cli import main
    from kforge.model import Part, from_pcb
    from kforge.source import jlcpcb

    parts = {r: Part(ref=r, lcsc=l) for r, l in
             (("R1", "C25100"), ("R2", "C25100"), ("R3", "C25092"))}  # fmt: skip
    parts["R9"] = Part(ref="R9", lcsc="C25100", dnp=True)
    monkeypatch.setattr(from_pcb, "load_pcb", lambda p: SimpleNamespace(parts=parts))
    catalogue = {"C25100": _r("C25100", "27Ω", lib="expand"), "C25092": BASIC[0]}

    def fetch(url, body):
        b = json.loads(body)
        if b["componentLibraryType"] == "base":
            return _reply(BASIC)
        return _reply([catalogue[b["keyword"]]])

    monkeypatch.setattr(jlcpcb, "_curl_fetch", fetch)
    assert main(["source", "basic-alt", "--pcb", "b.kicad_pcb"]) == 0
    out = capsys.readouterr().out
    assert "R1 R2: C25100 27Ω 0402, Extended" in out
    assert "C25092" in out and "-19%" in out and "C25105" in out and "+22%" in out
    assert "2 LCSC part(s), 1 Extended" in out


def test_a_lookup_that_fails_says_so_and_fails_the_command(monkeypatch, capsys):
    from types import SimpleNamespace

    from kforge.cli import main
    from kforge.model import Part, from_pcb
    from kforge.source import jlcpcb

    parts = {"R1": Part(ref="R1", lcsc="C25100")}
    monkeypatch.setattr(from_pcb, "load_pcb", lambda p: SimpleNamespace(parts=parts))
    monkeypatch.setattr(jlcpcb, "_curl_fetch", lambda u, b: json.dumps({"code": 500}))
    assert main(["source", "basic-alt", "--pcb", "b.kicad_pcb"]) == 1
    assert "could not look up C25100" in capsys.readouterr().err
