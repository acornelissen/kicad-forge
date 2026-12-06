"""Golden-netlist comparison: does the board match the netlist the design
document promised? Pure logic, no KiCad - every design here is built by hand.
"""

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.golden import check_board, load_golden
from kforge.model import Design, Net


def design(**nets) -> Design:
    """design(GND=[("R1", "1"), ("U1", "4")]) or, to give a pin a name,
    design(GND=[("U1", "4", "VSS")])."""
    built = {}
    for name, nodes in nets.items():
        name = name.replace("__", "/")
        built[name] = Net(
            name=name,
            nodes=tuple(sorted((n[0], n[1]) for n in nodes)),
            functions=tuple(sorted(n for n in nodes if len(n) == 3)),
        )
    return Design(source=Path("x.net"), kind="netlist", nets=built)


def board(nets, no_connect=()):
    from kforge.golden import GoldenBoard

    return GoldenBoard(name="main", nets=nets, no_connect=list(no_connect))


def kinds(issues):
    return sorted(i.kind for i in issues)


# --- member matching -------------------------------------------------------


def test_member_matches_a_pin_number():
    issues = check_board(board({"GND": ["R1:1"]}), design(GND=[("R1", "1")]))
    assert issues == []


def test_member_matches_a_pin_name():
    """The golden file is written from the datasheet, so it says U1:IO9, not
    U1:10. The netlist carries both."""
    issues = check_board(
        board({"SPI_SCLK": ["U1:IO9"]}), design(SPI_SCLK=[("U1", "10", "IO9")])
    )
    assert issues == []


def test_a_member_matching_two_pins_of_one_part_is_ambiguous_not_a_guess():
    """A part with a pin numbered 2 and a different pin named "2" must not
    silently resolve to whichever the parser happened to see first."""
    issues = check_board(
        board({"N": ["U1:2"]}),
        design(N=[("U1", "2"), ("U1", "7", "2")]),
    )
    assert kinds(issues) == ["ambiguous"]


# --- completeness ----------------------------------------------------------


def test_a_net_with_some_of_its_members_is_partial_not_missing():
    """Nearly every net in a real golden file spans sheets, so a half-captured
    board must be able to report progress rather than a wall of failures."""
    issues = check_board(
        board({"SPI_SCLK": ["U1:IO9", "J3:13", "J5:SCLK"]}),
        design(SPI_SCLK=[("U1", "10", "IO9"), ("J3", "13")]),
    )
    assert kinds(issues) == ["partial"]
    assert "J5:SCLK" in issues[0].detail


def test_a_net_absent_from_the_board_is_missing():
    issues = check_board(board({"NOPE": ["U1:1"]}), design(GND=[("R1", "1")]))
    assert kinds(issues) == ["missing"]


# --- shorts ----------------------------------------------------------------


def test_a_member_sitting_on_another_golden_net_is_a_short():
    """R24:2 belongs on SPI_SCLK. Finding it on 3V3 is the mis-wire this
    whole file exists to catch, and it must fail during capture, not at fab."""
    issues = check_board(
        board({"SPI_SCLK": ["R24:2"], "3V3": ["U3:VOUT"]}),
        design(
            SPI_SCLK=[("J3", "13")],
            **{"3V3": [("U3", "1", "VOUT"), ("R24", "2")]},
        ),
    )
    assert "short" in kinds(issues)
    assert any("3V3" in i.detail and "R24:2" in i.detail for i in issues)


def test_two_golden_nets_resolving_to_one_board_net_is_a_short():
    issues = check_board(
        board({"SPI_SCLK": ["R24:2"], "SPI_MOSI": ["R25:2"]}),
        design(SPI_SCLK=[("R24", "2"), ("R25", "2")], SPI_MOSI=[]),
    )
    assert "short" in kinds(issues)


# --- no-connects -----------------------------------------------------------


def test_a_pin_declared_no_connect_that_is_wired_is_reported():
    issues = check_board(
        board({}, no_connect=["J3:19"]), design(VPP=[("J3", "19"), ("U1", "1")])
    )
    assert kinds(issues) == ["no-connect"]


def test_a_pin_declared_no_connect_on_kicads_synthetic_net_is_fine():
    """KiCad names a deliberately unconnected pin's net
    "unconnected-(J3-VPP-Pad19)". That is the declaration, not a violation."""
    issues = check_board(
        board({}, no_connect=["J3:19"]),
        design(**{"unconnected-(J3-VPP-Pad19)": [("J3", "19")]}),
    )
    assert issues == []


# --- hierarchical sheet names ----------------------------------------------


def test_a_sheet_local_net_matches_on_its_leaf_name():
    """epd_panel.kicad_sch is shared by two boards, so its local nets cannot
    carry an A/B name. The netlist shows them as "/Panel A/PREVGH"."""
    issues = check_board(
        board({"PREVGH": ["D3:K"]}),
        design(**{"Panel A__PREVGH": [("D3", "2", "K")]}),
    )
    assert issues == []


def test_an_ambiguous_leaf_name_is_reported_rather_than_picked():
    issues = check_board(
        board({"PREVGH": ["D3:K"]}),
        design(
            **{
                "Panel A__PREVGH": [("D3", "2", "K")],
                "Panel B__PREVGH": [("D9", "2", "K")],
            }
        ),
    )
    assert kinds(issues) == ["ambiguous"]


def test_an_exact_name_wins_over_a_leaf_match():
    issues = check_board(
        board({"PREVGH": ["D3:K"]}),
        design(**{"PREVGH": [("D3", "2", "K")], "Panel A__PREVGH": [("D9", "2")]}),
    )
    assert issues == []


# --- loading ---------------------------------------------------------------


def test_load_golden_reads_boards_nets_and_no_connects(tmp_path):
    f = tmp_path / "golden.yaml"
    f.write_text(
        "version: 1\n"
        "boards:\n"
        "  main:\n"
        "    nets:\n"
        "      GND: [R1:1, U1:VSS]\n"
        "  hinge-flex:\n"
        "    straight_through: 24\n"
        "no_connect:\n"
        "  main: [J3:19]\n"
    )
    g = load_golden(f)
    assert g.boards["main"].nets == {"GND": ["R1:1", "U1:VSS"]}
    assert g.boards["main"].no_connect == ["J3:19"]
    assert g.boards["hinge-flex"].nets == {}


def test_load_golden_rejects_a_member_without_a_pin(tmp_path):
    f = tmp_path / "golden.yaml"
    f.write_text("version: 1\nboards:\n  main:\n    nets:\n      GND: [R1]\n")
    with pytest.raises(ForgeError):
        load_golden(f)


def test_load_golden_rejects_an_unknown_version(tmp_path):
    f = tmp_path / "golden.yaml"
    f.write_text("version: 99\nboards: {}\n")
    with pytest.raises(ForgeError):
        load_golden(f)
