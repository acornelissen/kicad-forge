import pytest

from kforge import ForgeError
from kforge.facts.identity import PartKey
from kforge.facts.mating import load_mating_facts, read_mating_fact
from kforge.gates.base import Context
from kforge.gates.pcb_mating import PcbMating

# A 20 x 20 mm board.
_EDGE = '  (gr_rect (start 0 0) (end 20 20) (layer "Edge.Cuts"))\n'


def _keepout(x0, y0, x1, y1, *, footprints="not_allowed", layer='"F.Cu"'):
    return (
        f'  (zone (layers {layer}) (name "card path")\n'
        f"    (keepout (tracks allowed) (vias allowed) (pads allowed)"
        f" (copperpour allowed) (footprints {footprints}))\n"
        f"    (polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))\n"
    )


def _socket(x, y, *, lcsc="C585350", footprint="lib:SD_Socket", inside="", dnp=False):
    """A socket with a 4 x 3 courtyard centred on (x, y)."""
    return (
        f'  (footprint "{footprint}" (layer "F.Cu") (at {x} {y})\n'
        '    (property "Reference" "J2")\n'
        f'    (property "LCSC" "{lcsc}")\n'
        + ("    (attr dnp)\n" if dnp else "")
        + '    (fp_rect (start -2 -1.5) (end 2 1.5) (layer "F.CrtYd"))\n'
        '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))\n'
        + inside
        + "  )\n"
    )


def _run(tmp_path, *items):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229)\n  (layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n'
        + _EDGE
        + "".join(items)
        + ")\n"
    )
    return PcbMating().run(Context(repo=tmp_path, pcb=pcb))


def test_a_socket_with_nothing_keeping_its_path_clear_fails(tmp_path):
    """dyad.ink main had C35 in front of its microSD socket's opening, and
    every check passed (review caught it before the order): nothing said
    where the card goes."""
    r = _run(tmp_path, _socket(10, 10))
    assert r.status == "fail"
    (f,) = r.findings
    assert f.key == "J2" and "a microSD card" in f.detail


def test_an_mpn_in_other_punctuation_is_no_doubt(tmp_path):
    """dyad.ink's J2 says 104031-0811, as Molex prints it; the fact for its
    LCSC number says 1040310811, as LCSC lists it. One part, no doubt."""
    fields = (
        '    (property "Manufacturer" "Molex")\n    (property "MPN" "104031-0811")\n'
    )
    r = _run(tmp_path, _socket(10, 10, inside=fields))
    assert [f.key for f in r.findings] == ["J2"]


def test_a_card_path_drawn_in_the_footprint_passes(tmp_path):
    inside = _keepout(12, 8.5, 16, 11.5).replace("  (zone", "    (zone")
    assert _run(tmp_path, _socket(10, 10, inside=inside)).status == "pass"


def test_a_board_keepout_touching_the_courtyard_passes(tmp_path):
    assert _run(tmp_path, _socket(10, 10), _keepout(12, 8.5, 16, 11.5)).status == "pass"


def test_a_keepout_narrower_than_the_courtyard_in_front_of_it_passes(tmp_path):
    """dyad.ink's FH34SRJ cable paths start 0.02 mm in front of the
    connector's courtyard and are narrower than it, so no courtyard corner
    is within reach of the area: the gap between their edges is what counts."""
    keepout = _keepout(8.6, 11.52, 11.4, 14)
    assert _run(tmp_path, _socket(10, 10), keepout).status == "pass"


@pytest.mark.parametrize(
    "keepout",
    [
        _keepout(14, 8.5, 18, 11.5),  # 2 mm away: another part's
        _keepout(8.6, 12.1, 11.4, 14),  # 0.6 mm in front: not touching
        _keepout(12, 8.5, 16, 11.5, footprints="allowed"),  # keeps only copper out
        _keepout(12, 8.5, 16, 11.5, layer='"B.Cu"'),  # the other side's
    ],
)
def test_a_keepout_that_is_not_this_part_s_does_not_count(tmp_path, keepout):
    assert _run(tmp_path, _socket(10, 10), keepout).status == "fail"


def test_a_part_across_the_board_edge_passes(tmp_path):
    """MRBP's USB-C overhangs the edge: the plug goes in from outside the
    board, and there is no path on it to keep clear."""
    r = _run(tmp_path, _socket(19.5, 10))
    assert r.status == "pass" and "1 of them across the board edge" in r.evidence


def test_a_kicad_connector_library_part_needs_no_fact(tmp_path):
    socket = _socket(10, 10, lcsc="C1", footprint="Connector_USB:USB_C_Receptacle")
    r = _run(tmp_path, socket)
    assert r.status == "fail" and "a USB plug" in r.findings[0].detail


def test_na_when_nothing_mates_or_the_socket_is_not_fitted(tmp_path):
    assert _run(tmp_path, _socket(10, 10, lcsc="C1")).status == "na"
    assert _run(tmp_path, _socket(10, 10, dnp=True)).status == "na"


def test_the_shipped_microsd_socket_fact_names_its_drawing():
    fact = load_mating_facts()[PartKey("Molex", "1040310811")]
    assert fact.ident.lcsc == "C585350"
    assert fact.what == "a microSD card"
    assert "SD-104031-001" in fact.source


_ME = 'manufacturer = "ACME"\nmpn = "X"\nlcsc = "C9"\n'


@pytest.mark.parametrize(
    ("body", "says"),
    [
        (
            _ME + 'source = "s p1"\nverified_on = "2026-12-17"\n',
            "needs what",
        ),
        (
            _ME + 'what = "a card"\nverified_on = "2026-12-17"\n',
            "needs source",
        ),
        (
            _ME.replace('"X"', '"Y"') + 'what = "a"\nsource = "s"\nverified_on = "d"\n',
            "name it ACME__Y.toml",
        ),
        (
            _ME + 'what = "a"\nsource = "s"\nverified_on = "d"\nside = 1\n',
            "unknown",
        ),
        (
            'lcsc = "C9"\nmpn = "X"\nwhat = "a"\nsource = "s"\nverified_on = "d"\n',
            "needs manufacturer",
        ),
    ],
)
def test_a_mating_fact_without_its_source_or_shape_is_refused(tmp_path, body, says):
    path = tmp_path / "ACME__X.toml"
    path.write_text(body)
    with pytest.raises(ForgeError, match=says):
        read_mating_fact(path)


def test_a_repo_s_mating_fact_extends_the_shipped_ones(tmp_path):
    folder = tmp_path / "kforge.facts" / "mating"
    folder.mkdir(parents=True)
    (folder / "Hirose__FH34SRJ-24S-0.5SH.toml").write_text(
        'manufacturer = "Hirose"\nmpn = "FH34SRJ-24S-0.5SH"\nwhat = "a flat cable"\n'
        'source = "Hirose FH34SRJ catalogue p2"\nverified_on = "2026-12-17"\n'
    )
    facts = load_mating_facts(tmp_path)
    assert facts[PartKey("Hirose", "FH34SRJ-24S-0.5SH")].what == "a flat cable"
    assert PartKey("Molex", "1040310811") in facts


def test_a_repo_mating_fact_filed_by_lcsc_number_is_still_read(tmp_path):
    folder = tmp_path / "kforge.facts" / "mating"
    folder.mkdir(parents=True)
    (folder / "C324726.toml").write_text(
        'lcsc = "C324726"\nmpn = "FH34SRJ-24S-0.5SH(50)"\nwhat = "a flat cable"\n'
        'source = "Hirose FH34SRJ catalogue p2"\nverified_on = "2026-12-17"\n'
    )
    facts = load_mating_facts(tmp_path)
    # It stands in for the shipped fact carrying its LCSC number, under
    # that fact's maker and MPN.
    (fact,) = [f for f in facts.values() if f.ident.lcsc == "C324726"]
    assert fact.ident.legacy and fact.what == "a flat cable"
    assert fact.ident.key == PartKey("Hirose", "FH34SRJ-24S-0.5SH(50)")


def test_a_socket_found_by_its_maker_and_mpn_needs_its_keep_out(tmp_path):
    """No LCSC number on the board: the Manufacturer and MPN find the fact."""
    socket = _socket(10, 10, lcsc="").replace(
        '(property "LCSC" "")',
        '(property "Manufacturer" "MOLEX") (property "MPN" "1040310811")',
    )
    r = _run(tmp_path, socket)
    assert r.status == "fail" and [f.key for f in r.findings] == ["J2"]


def test_a_socket_whose_fields_name_two_facts_is_refused(tmp_path):
    socket = _socket(10, 10).replace(
        '(property "LCSC" "C585350")',
        '(property "LCSC" "C585350") (property "Manufacturer" "Hirose")'
        ' (property "MPN" "FH34SRJ-6S-0.5SH(50)")',
    )
    r = _run(tmp_path, socket)
    assert [f.key for f in r.findings] == ["unchecked:J2"]
