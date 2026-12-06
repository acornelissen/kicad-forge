"""kforge lib pins: an imported symbol's pin types and names, set from a
datasheet table kept beside the library."""

from __future__ import annotations

import pytest

from kforge import ForgeError

LIB = """(kicad_symbol_lib (version 20231120) (generator "easyeda2kicad")
  (symbol "GAUGE"
    (property "Reference" "U" (at 0 0 0))
    (symbol "GAUGE_0_1"
      (rectangle (start -5 5) (end 5 -5))
    )
    (symbol "GAUGE_1_1"
      (pin unspecified line
        (at -7.62 2.54 0)
        (length 2.54)
        (name "1" (effects (font (size 1.27 1.27))))
        (number "1" (effects (font (size 1.27 1.27))))
      )
      (pin unspecified line
        (at -7.62 0 0)
        (length 2.54)
        (name "~{ALRT}" (effects (font (size 1.27 1.27))))
        (number "2" (effects (font (size 1.27 1.27))))
      )
    )
  )
  (symbol "OTHER"
    (symbol "OTHER_1_1"
      (pin unspecified line
        (at 0 0 0)
        (length 2.54)
        (name "X" (effects (font (size 1.27 1.27))))
        (number "1" (effects (font (size 1.27 1.27))))
      )
    )
  )
)
"""

SPEC = """symbol = "GAUGE"
source = "Example gauge datasheet rev 7, Table 1 Pin Description"

[pins]
1 = { type = "power_in", name = "VDD" }
2 = { type = "open_collector", name = "ALRT" }
"""


def _spec(tmp_path, text=SPEC):
    from kforge.sch.pins import load_pin_spec

    f = tmp_path / "GAUGE.toml"
    f.write_text(text)
    return load_pin_spec(f)


def test_pins_take_their_type_and_name_from_the_spec(tmp_path):
    """easyeda2kicad types every pin unspecified, so ERC checks nothing,
    and names are often wrong (a USBLC6-2SC6 named its pins 1 to 6)."""
    from kforge.sch.pins import apply_pins
    from kforge.sexpr import parse

    out = apply_pins(LIB, _spec(tmp_path))
    gauge = parse(out).all("symbol")[0]
    pins = {
        p.first("number").atom(): (p.atom(), p.first("name").atom())
        for unit in gauge.all("symbol")
        for p in unit.all("pin")
    }
    assert pins == {"1": ("power_in", "VDD"), "2": ("open_collector", "ALRT")}


def test_only_the_named_symbol_s_pins_change(tmp_path):
    from kforge.sch.pins import apply_pins

    out = apply_pins(LIB, _spec(tmp_path))
    assert out[out.index('(symbol "OTHER"') :] == LIB[LIB.index('(symbol "OTHER"') :]
    assert len(out.splitlines()) == len(LIB.splitlines())


def test_every_pin_must_be_in_the_spec(tmp_path):
    """A pass from the datasheet covers every pin, or it is not a pass."""
    from kforge.sch.pins import apply_pins

    spec = _spec(
        tmp_path, SPEC.replace('2 = { type = "open_collector", name = "ALRT" }\n', "")
    )
    with pytest.raises(ForgeError, match=r"pin 2 .*not in the spec"):
        apply_pins(LIB, spec)


def test_a_spec_pin_the_symbol_lacks_is_refused(tmp_path):
    from kforge.sch.pins import apply_pins

    spec = _spec(tmp_path, SPEC + '3 = { type = "input" }\n')
    with pytest.raises(ForgeError, match="pin 3"):
        apply_pins(LIB, spec)


@pytest.mark.parametrize("bad", ['type = "unspecified"', 'type = "inputt"'])
def test_a_spec_must_name_a_real_type(tmp_path, bad):
    with pytest.raises(ForgeError, match="type"):
        _spec(tmp_path, SPEC.replace('type = "power_in"', bad))


def test_a_spec_must_cite_its_datasheet(tmp_path):
    with pytest.raises(ForgeError, match="source"):
        _spec(tmp_path, SPEC.replace("source =", "# source ="))


def test_sym_klc_refuses_unspecified_pins(tmp_path):
    from kforge.gates.base import Context
    from kforge.gates.sym_klc import SymKlc

    (tmp_path / "lib.kicad_sym").write_text(LIB)
    r = SymKlc().run(Context(repo=tmp_path))
    unspecified = [f for f in r.findings if f.key.endswith(":unspecified")]
    assert {f.key for f in unspecified} == {
        "lib.kicad_sym:GAUGE:unspecified",
        "lib.kicad_sym:OTHER:unspecified",
    }
    assert "kforge lib pins" in unspecified[0].detail
