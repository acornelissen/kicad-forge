from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.model.from_netlist import load_netlist, parse_netlist

FIX = Path(__file__).parent / "fixtures" / "netlists" / "small.net"


def test_parse_netlist_raises_forge_error_on_nameless_net():
    text = '(export (nets (net (node (ref "R1") (pin "1")))))'
    with pytest.raises(ForgeError):
        parse_netlist(text)


def test_parse_nets_and_nodes():
    nets = parse_netlist(FIX.read_text())
    assert set(nets) == {"GND", "VCC", "FLOATING"}  # leading / stripped
    assert nets["GND"].nodes == (("R1", "1"), ("U1", "4"))
    assert len(nets["FLOATING"].nodes) == 1


def test_load_netlist_kind():
    d = load_netlist(FIX)
    assert d.kind == "netlist" and len(d.nets) == 3


@pytest.mark.corpus
@pytest.mark.kicad
def test_characterise_against_iden45_netcheck(t45, tmp_path):
    """kforge's parser must agree with IDEN45's netcheck.py on the corpus.

    netcheck.py is the proven tool; its regex is the behaviour being
    characterised before SCH-NETCHECK replaces it. We compare net names
    and node sets, not formatting.
    """
    import importlib.util

    from kforge.kicad import export_netlist
    from tests.conftest import CORPUS

    out = tmp_path / "t45.net"
    export_netlist(t45 / "EnlargerTimerv6.0.kicad_sch", out)

    spec = importlib.util.spec_from_file_location(
        "netcheck", CORPUS / "scripts/kicad/netcheck.py"
    )
    assert spec is not None and spec.loader is not None
    netcheck = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(netcheck)

    theirs = {k: sorted(v) for k, v in netcheck.parse(str(out)).items()}
    ours = {k: sorted(n.nodes) for k, n in parse_netlist(out.read_text()).items()}
    assert ours == {k: [tuple(x) for x in v] for k, v in theirs.items()}


def test_parse_netlist_records_pin_names_without_kicads_number_suffix():
    """KiCad writes pinfunction as "<name>_<pin number>" - CC1_A5, 3V3_2,
    IO9_10. A golden netlist is written against the datasheet pin NAME, so
    the suffix has to come off here, once, rather than in every consumer."""
    text = (
        '(export (nets (net (name "VBUS")'
        '  (node (ref "J1") (pin "A4") (pinfunction "VBUS_A4"))'
        '  (node (ref "R15") (pin "2") (pintype "passive")))))'
    )
    nets = parse_netlist(text)
    assert nets["VBUS"].functions == (("J1", "A4", "VBUS"),)


def test_parse_netlist_keeps_a_pin_name_that_ends_in_a_different_number():
    """Only the node's own pin number comes off. CC1_7 on pin 7 is "CC1",
    but a pin literally named "2A" on pin 5 stays "2A"."""
    text = (
        '(export (nets (net (name "N")'
        '  (node (ref "IC1") (pin "5") (pinfunction "2A_5")))))'
    )
    assert parse_netlist(text)["N"].functions == (("IC1", "5", "2A"),)
