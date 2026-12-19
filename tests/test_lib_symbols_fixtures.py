from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.kicad import export_netlist, kicad_cli, kicad_major

FIX = Path(__file__).parent / "fixtures" / "lib_symbols"


@pytest.mark.kicad
def test_kicad_cli_resolves():
    assert Path(kicad_cli()).name.startswith("kicad-cli")


@pytest.mark.kicad
def test_export_netlist_raises_loudly(tmp_path):
    bad = tmp_path / "nonsense.kicad_sch"
    # NOTE: "(kicad_sch (version 1))" alone is accepted by kicad-cli 10.0.3
    # (it treats it as a minimal, valid, empty schematic and exits 0) -
    # confirmed against the real binary while building this fixture. Use
    # genuinely unparsable content so this test actually exercises the
    # ForgeError-on-failure path instead of passing by accident.
    bad.write_text("not even sexpr garbage {{{")
    with pytest.raises(ForgeError):
        export_netlist(bad, tmp_path / "out.net")


def _netlist(sch: Path, tmp_path: Path) -> str:
    out = tmp_path / "out.net"
    export_netlist(sch, out)
    return out.read_text()


@pytest.mark.kicad
def test_good_variant_pins_resolve(tmp_path):
    net = _netlist(FIX / "good.kicad_sch", tmp_path)
    assert '"U99"' in net
    assert "PHANTOM_OUT" in net  # pinfunction proves the pin resolved


@pytest.mark.kicad
def test_prefixed_subunits_fail_to_load(tmp_path):
    with pytest.raises(ForgeError, match="[Ff]ailed"):
        _netlist(FIX / "bad_prefixed_subunits.kicad_sch", tmp_path)


@pytest.mark.kicad
def test_bare_parent_loads_but_pins_vanish(tmp_path):
    """The dangerous row: loads clean, ERC passes, connectivity is gone.

    No KiCad tool reports this. If this test ever fails because pins
    START resolving, KiCad fixed it - update SCH-SUBUNIT's origin note.

    How the loss shows differs by KiCad. KiCad 10 keeps U99 in the netlist,
    on a made-up net of the placeholder it draws ("Net-(U99-Pad??)"), with
    none of its own pins. KiCad 11 (11.0.0-rc1) leaves U99 out of the
    netlist altogether: no component, no node, no net.
    """
    net = _netlist(FIX / "bad_bare_parent.kicad_sch", tmp_path)
    assert "PHANTOM_OUT" not in net  # its pins are gone, on every KiCad
    major = kicad_major()
    assert major is not None
    if major == 10:
        assert '"U99"' in net  # the component is still there...
        assert "Net-(U99-Pad??)" in net  # ...on its placeholder's net
    else:
        assert '"U99"' not in net  # KiCad 11: the part is gone too


@pytest.mark.kicad
def test_ordering_is_irrelevant(tmp_path):
    net = _netlist(FIX / "good_first_position.kicad_sch", tmp_path)
    assert "PHANTOM_OUT" in net
