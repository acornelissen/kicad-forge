"""Exercise the PCB reader on the assembled dyad.ink Rev A and the Rev B trial."""

from pathlib import Path

from kforge.facts import load_lands, load_rotations, same_pads
from kforge.gates.base import Context
from kforge.gates.fab_flex import FabFlex
from kforge.model import Part, library_basename
from kforge.model.from_pcb import load_pcb
from kforge.model.rotation_match import fact_pads


def _pins(part: Part, count: int) -> dict[int, str]:
    pins = {}
    for land in part.lands:
        assert land.net, (part.ref, land.number)
        pins[int(land.number)] = land.net
    assert len(part.lands) == count
    assert pins.keys() == set(range(1, count + 1))
    return pins


def _hinge(repo: Path, contacts: int, anchors: int, lcsc: str) -> dict[int, str]:
    """Read both halves. Only contacts mirror across the hinge, not the anchors."""
    # Use shipped measurements alone. The board overlay could hide a missing fact.
    rotations = load_rotations()
    lands = load_lands()
    halves = []
    for board, ref in (("main", "J6"), ("half-b", "J1")):
        pcb = load_pcb(repo / "hardware" / board / f"{board}.kicad_pcb")
        assert pcb.stackup.copper_layers == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
        assert pcb.stackup.board_thickness_mm == 0.8
        part = pcb.parts[ref]
        assert part.lcsc == lcsc
        assert part.mpn and part.footprint
        name = library_basename(part.footprint)
        assert lands[part.mpn, name].pad_count == contacts + anchors
        fact = rotations.on(lcsc, part.footprint)
        assert fact and library_basename(fact.footprint) == name
        assert fact.rotation == 0 and same_pads(fact.pads, fact_pads(part))
        pins = _pins(part, contacts + anchors)
        for number in range(contacts + 1, contacts + anchors + 1):
            assert pins.pop(number) == "GND"
        halves.append(pins)

    main, half_b = halves
    for number, net in main.items():
        opposite = half_b[contacts + 1 - number]
        if contacts == 30 and number == 26:
            # The unused pair has separate board-local KiCad net names.
            assert net == "unconnected-(J6-Pad26)"
            assert opposite == "unconnected-(J1-Pad5)"
        else:
            assert net == opposite, number
    return main


def test_rev_a_shared_reset(dyadink_a: Path):
    main = _hinge(dyadink_a, contacts=24, anchors=2, lcsc="C324726")
    assert main[14] == "EPD_RST"
    assert {n for n, net in main.items() if net == "VBAT"} == {2, 3, 4}


def test_rev_b_tab_locks_and_independent_reset(dyadink_b: Path):
    main = _hinge(dyadink_b, contacts=30, anchors=4, lcsc="C24118878")
    assert main[18] == "EPD_B_RST"
    assert {n for n, net in main.items() if net == "VBAT"} == {2, 3, 4, 5, 6}


def test_rev_b_trial_flex(dyadink_b: Path):
    path = dyadink_b / "hardware/hinge-flex/hinge-flex-revb-22.6.kicad_pcb"
    ctx = Context(repo=dyadink_b, pcb=path)
    pcb = ctx.load_pcb()
    result = FabFlex().run(ctx)
    assert result.status == "pass", result.findings
    assert {g.ref for g in pcb.graphics if g.layer == "User.3" and g.filled} == {
        "P1",
        "P2",
    }

    # Shared supply rails on the rigid boards must stay separate on the flex.
    p1 = _pins(pcb.parts["P1"], 30)
    p2 = _pins(pcb.parts["P2"], 30)
    assert p1.pop(26).startswith("unconnected-")
    assert p2.pop(5).startswith("unconnected-")
    assert p1 == {31 - number: net for number, net in p2.items()}
    assert len(set(p1.values())) == 29
    assert {track.net for track in pcb.tracks} == set(p1.values())


def test_split_stencil_is_the_same_copper(dyadink_a: Path, dyadink_b: Path):
    """Rev B adds unnumbered F.Paste-only apertures over U2's and U11's
    copper. They are not pads, so both revisions record the same ones."""
    a = load_pcb(dyadink_a / "hardware/main/main.kicad_pcb")
    b = load_pcb(dyadink_b / "hardware/main/main.kicad_pcb")
    for ref in ("U2", "U11"):
        assert same_pads(fact_pads(a.parts[ref]), fact_pads(b.parts[ref])), ref
