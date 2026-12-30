"""PCB-PLACE: a capacitor a datasheet asks for stands by the pin it serves."""

from dataclasses import replace
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.facts.parts import read_part_fact
from kforge.gates.base import Context
from kforge.gates.overrides import Override
from kforge.gates.pcb_place import PcbPlace, _share_out
from kforge.model import Design, Land, Net, Part
from kforge.model.vias import pad_gap_mm

HEAD = """manufacturer = "ACME"
mpn = "REG33"
lcsc = "C100001"
source = "ACME REG33 datasheet rev C"
verified_on = "2026-12-08"
"""

# A regulator: a capacitor on its input and one on its output.
REGULATOR = (
    HEAD
    + """
[[require]]
pins = ["IN"]
cap = { min_uf = 1.0, to = "GND" }
why = "input capacitor, p19"

[[require]]
pins = ["OUT"]
cap = { min_uf = 1.0, to = "GND" }
why = "output capacitor for stability, p19"
"""
)

# A processor: each of its two VDD pins wants 100 nF of its own.
PER_PIN = (
    HEAD
    + """
[[require]]
pins = ["VDD"]
cap = { min_uf = 0.1, to = "GND" }
why = "each VDD pin is decoupled with 100 nF, p40"
"""
)

# A radio: one capacitor for the whole supply, at any of its pins.
SUPPLY = (
    HEAD
    + """
[[require]]
pins = ["1"]
cap = { min_uf = 2.7, to = "GND", near = ["3"] }
why = "the supply needs 2.7 uF, not each pin, p150"
"""
)

PAD = 1.0  # every pad here is a 1 mm square


def _pad(number, x, y, net):
    return Land(number, x, y, PAD, PAD, "rect", pad_type="smd", net=net)


def _cap(ref, x, y, net, other="GND", side="F"):
    """A capacitor whose pad 1, on `net`, is at (x, y), pad 2 beside it."""
    return Part(
        ref=ref,
        x_mm=x,
        y_mm=y,
        rotation_deg=0.0,
        side=side,
        lands=(_pad("1", 0, 0, net), _pad("2", 0, 2, other)),
    )


def _run(tmp_path, fact, pins, caps, board, toml="", overrides=()):
    """`pins`: U1's pins as number -> (net, name). `caps`: ref -> (value,
    net of pad 1). `board`: the parts on the board."""
    values = {
        "U1": ("REG33", "C100001"),
        **{r: (v, "C1525") for r, (v, _) in caps.items()},
    }
    symbols = "".join(
        f'(symbol (lib_id "x:y") (property "Reference" "{ref}")'
        f' (property "Value" "{value}") (property "LCSC" "{lcsc}"))'
        for ref, (value, lcsc) in values.items()
    )
    (tmp_path / "b.kicad_sch").write_text(f"(kicad_sch (version 20260306) {symbols})")
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    (tmp_path / "kforge.toml").write_text(toml)
    folder = tmp_path / "kforge.facts" / "parts"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ACME__REG33.toml").write_text(fact)

    nodes: dict[str, list] = {}
    functions: dict[str, list] = {}
    for number, (net, name) in pins.items():
        nodes.setdefault(net, []).append(("U1", number))
        functions.setdefault(net, []).append(("U1", number, name))
    for ref, (_, net) in caps.items():
        nodes.setdefault(net, []).append((ref, "1"))
        nodes.setdefault("GND", []).append((ref, "2"))
    nets = {
        name: Net(
            name=name,
            nodes=tuple(sorted(ns)),
            functions=tuple(sorted(functions.get(name, ()))),
        )
        for name, ns in nodes.items()
    }
    ctx = Context(
        repo=tmp_path,
        sch=tmp_path / "b.kicad_sch",
        pcb=tmp_path / "b.kicad_pcb",
        overrides=list(overrides),
    )
    ctx._netlist = Design(source=Path("x"), kind="netlist", nets=nets)
    ctx._pcb_design = Design(
        source=tmp_path / "b.kicad_pcb", kind="pcb", parts={p.ref: p for p in board}
    )
    return PcbPlace().run(ctx)


REG_PINS = {"1": ("VIN", "IN"), "2": ("GND", "GND"), "4": ("V3V3", "OUT")}


def _regulator(c2_at, **kw):
    """U1 at the origin with IN at (0, 0) and OUT at (10, 0); C1 stands by
    IN, and C2's pad is `c2_at`."""
    u1 = Part(
        ref="U1",
        x_mm=0.0,
        y_mm=0.0,
        rotation_deg=0.0,
        side="F",
        lands=(
            _pad("1", 0, 0, "VIN"),
            _pad("2", 5, 0, "GND"),
            _pad("4", 10, 0, "V3V3"),
        ),
    )
    return {
        "fact": REGULATOR,
        "pins": REG_PINS,
        "caps": {"C1": ("1uF", "VIN"), "C2": ("1uF", "V3V3")},
        "board": [u1, _cap("C1", 0, 1.5, "VIN"), _cap("C2", *c2_at, "V3V3")],
        **kw,
    }


def test_capacitors_by_their_pins_pass(tmp_path):
    result = _run(tmp_path, **_regulator((10, 1.5)))
    assert result.status == "pass"
    assert "2 capacitor request(s)" in result.evidence
    assert (
        "within 3 mm" in result.evidence and "pad edge to pad edge" in result.evidence
    )


def test_a_capacitor_on_the_right_net_and_far_from_its_pin_fails(tmp_path):
    """SCH-DATASHEET passes this board: the capacitor is on the net."""
    result = _run(tmp_path, **_regulator((16, 0)))
    assert result.status == "fail"
    (f,) = result.findings
    assert f.key == "U1:4:cap@5mm"
    assert f.detail.startswith(
        "U1 pin 4 (V3V3) needs a capacitor of its own, at least 1 uF, within "
        "3 mm of pin 4; the nearest, C2, is 5.00 mm away, pad edge to pad edge"
    )
    assert f.detail.endswith(
        "output capacitor for stability, p19 (ACME REG33 datasheet rev C)"
    )
    assert f.at == ((10.0, 0.0),)  # the pin, where someone looks


@pytest.mark.parametrize(
    "centres, status", [(3.9, "pass"), (4.0, "pass"), (4.1, "fail")]
)
def test_the_distance_is_the_copper_between_the_pads_not_their_centres(
    tmp_path, centres, status
):
    # Two 1 mm pads whose centres are 4 mm apart have 3 mm between them.
    assert _run(tmp_path, **_regulator((10 + centres, 0))).status == status


def test_a_capacitor_on_the_back_under_its_pin_is_near(tmp_path):
    spec = _regulator((10, 0.5))
    spec["board"][2] = _cap("C2", 10, 0.5, "V3V3", side="B")
    assert _run(tmp_path, **spec).status == "pass"


def test_a_turned_part_is_measured_where_its_pads_are(tmp_path):
    spec = _regulator((10, 1.5))
    u1 = spec["board"][0]
    spec["board"][0] = Part(
        ref="U1", x_mm=0.0, y_mm=0.0, rotation_deg=180.0, side="F", lands=u1.lands
    )
    result = _run(tmp_path, **spec)
    # OUT is now at (-10, 0): 19 mm across and 0.5 mm up from C2's pad,
    # so just over 19. IN has not moved.
    (f,) = result.findings
    assert f.key == "U1:4:cap@20mm" and "is 19.01 mm away" in f.detail


def test_a_capacitor_too_small_does_not_count_however_near(tmp_path):
    spec = _regulator((10, 1.5))
    spec["caps"] = {
        "C1": ("1uF", "VIN"),
        "C2": ("100nF", "V3V3"),
        "C3": ("1uF", "V3V3"),
    }
    spec["board"].append(_cap("C3", 18, 0, "V3V3"))
    (f,) = _run(tmp_path, **spec).findings
    assert "the nearest, C3, is 7.00 mm away" in f.detail


def test_no_capacitor_large_enough_anywhere_is_sch_datasheets_finding(tmp_path):
    spec = _regulator((10, 1.5))
    spec["caps"]["C2"] = ("100nF", "V3V3")
    assert _run(tmp_path, **spec).status == "pass"


def test_the_reach_is_the_boards_own_when_kforge_toml_gives_one(tmp_path):
    far = _regulator((16, 0))
    assert _run(tmp_path, **far, toml="[board]\ncap_distance_mm = 6\n").status == "pass"
    tight = _run(
        tmp_path, **_regulator((12.5, 0)), toml="[board]\ncap_distance_mm = 1\n"
    )
    assert [f.key for f in tight.findings] == ["U1:4:cap@2mm"]
    assert "within 1 mm" in tight.evidence


@pytest.mark.parametrize("value", ["0", "-2", '"near"', "true"])
def test_a_reach_that_is_not_a_distance_is_refused(tmp_path, value):
    with pytest.raises(ForgeError, match="cap_distance_mm"):
        _run(
            tmp_path,
            **_regulator((10, 1.5)),
            toml=f"[board]\ncap_distance_mm = {value}\n",
        )


def test_an_accept_is_for_the_pin_and_how_far_off_it_is(tmp_path):
    accept = Override(
        gate="PCB-PLACE",
        key="U1:4:cap@5mm",
        because="tall inductor in the way",
        date="2026-12-08",
    )
    result = _run(tmp_path, **_regulator((16, 0)), overrides=[accept])
    assert result.status == "pass"
    # The same pin with its capacitor far worse placed is a new finding.
    result = _run(tmp_path, **_regulator((30, 0)), overrides=[accept])
    assert result.status == "fail"
    assert [f.key for f in result.findings] == ["U1:4:cap@19mm"]


# --- each request needs a capacitor of its own


def _processor(caps_at):
    """U1 with VDD pins 1 at (0, 0) and 3 at (10, 0); capacitors on VDD."""
    u1 = Part(
        ref="U1",
        x_mm=0.0,
        y_mm=0.0,
        rotation_deg=0.0,
        side="F",
        lands=(_pad("1", 0, 0, "VDD"), _pad("2", 5, 0, "GND"), _pad("3", 10, 0, "VDD")),
    )
    refs = [f"C{i + 1}" for i in range(len(caps_at))]
    return {
        "pins": {"1": ("VDD", "VDD"), "2": ("GND", "GND"), "3": ("VDD", "VDD")},
        "caps": {r: ("100nF", "VDD") for r in refs},
        "board": [u1] + [_cap(r, *at, "VDD") for r, at in zip(refs, caps_at)],
    }


def test_one_capacitor_cannot_serve_two_pins(tmp_path):
    # C1 is by pin 1; C2 is 6 mm past pin 3. Pin 3 has nothing of its own.
    result = _run(tmp_path, fact=PER_PIN, **_processor([(0, 1.5), (17, 0)]))
    assert [f.key for f in result.findings] == ["U1:3:cap@6mm"]
    assert "the nearest, C2, is 6.00 mm away" in result.findings[0].detail


def test_a_capacitor_in_reach_of_two_pins_is_one_pins(tmp_path):
    # C1 sits between the pins, in reach of both; C2 is far from both.
    spec = _processor([(5, 3), (30, 0)])
    spec["board"][0] = Part(
        ref="U1", x_mm=0.0, y_mm=0.0, rotation_deg=0.0, side="F",
        lands=(_pad("1", 3, 0, "VDD"), _pad("2", 5, -9, "GND"), _pad("3", 7, 0, "VDD")),
    )  # fmt: skip
    (f,) = _run(tmp_path, fact=PER_PIN, **spec).findings
    assert f.key == "U1:3:cap@22mm"
    assert (
        "C1 is in reach but serves another pin, and the nearest one left, C2, "
        "is 22.00 mm away" in f.detail
    )


def test_pins_are_served_whenever_some_sharing_out_serves_them(tmp_path):
    """Pin 1 reaches only C1. Pin 3 reaches C1 and C2, and C1 is its
    nearer. Giving pin 3 its nearest would leave pin 1 with nothing."""
    spec = _processor([(4.5, 0), (9, 0)])
    spec["board"][0] = Part(
        ref="U1", x_mm=0.0, y_mm=0.0, rotation_deg=0.0, side="F",
        lands=(_pad("1", 1, 0, "VDD"), _pad("2", 5, -9, "GND"), _pad("3", 5.6, 0, "VDD")),
    )  # fmt: skip
    assert _run(tmp_path, fact=PER_PIN, **spec).status == "pass"


def test_sharing_out_gives_way_so_that_all_are_served():
    # Request 0 prefers capacitor 0 and can take 1; request 1 has only 0.
    assert _share_out([[0, 1], [0]], 2) == [1, 0]
    assert _share_out([[0], [0]], 1) == [0, None]
    assert _share_out([[], [0]], 1) == [None, 0]


# --- one capacitor for a supply may stand by any of its pins


def test_a_supplys_capacitor_may_stand_by_any_pin_the_rule_lists(tmp_path):
    """The radio's fact named one of four supply pins for a minimum the
    datasheet states for the supply. Its capacitor stood 1.4 mm from
    another of them, and measuring to the named pin called that 4 mm."""
    spec = _processor([(10, 1.5)])
    spec["caps"] = {"C1": ("4.7uF", "VDD")}
    assert _run(tmp_path, fact=SUPPLY, **spec).status == "pass"
    # Without `near`, the same board is 8 mm from the pin the rule names.
    alone = SUPPLY.replace(', near = ["3"]', "")
    (f,) = _run(tmp_path, fact=alone, **spec).findings
    assert f.key == "U1:1:cap@10mm" and "is 9.01 mm away" in f.detail


def test_the_finding_names_every_pin_the_capacitor_may_stand_by(tmp_path):
    spec = _processor([(30, 0)])
    spec["caps"] = {"C1": ("4.7uF", "VDD")}
    (f,) = _run(tmp_path, fact=SUPPLY, **spec).findings
    assert "within 3 mm of one of pins 1 or 3; the nearest, C1, is 19.00 mm" in f.detail


@pytest.mark.parametrize(
    "cap, says",
    [
        ('{ min_uf = 1.0, to = "GND", near = [] }', "near is a list of pins"),
        ('{ min_uf = 1.0, to = "GND", near = "3" }', "near is a list of pins"),
        ('{ min_uf = 1.0, to = "GND", by = ["3"] }', "write cap ="),
    ],
)
def test_a_near_that_cannot_be_read_is_refused(tmp_path, cap, says):
    path = tmp_path / "ACME__REG33.toml"
    path.write_text(HEAD + f'\n[[require]]\npins = ["1"]\ncap = {cap}\nwhy = "p1"\n')
    with pytest.raises(ForgeError, match=says):
        read_part_fact(path)


def test_near_goes_with_one_pin(tmp_path):
    path = tmp_path / "ACME__REG33.toml"
    path.write_text(
        HEAD + '\n[[require]]\npins = ["1", "2"]\n'
        'cap = { min_uf = 1.0, to = "GND", near = ["3"] }\nwhy = "p1"\n'
    )
    with pytest.raises(ForgeError, match="names one pin"):
        read_part_fact(path)


# --- when it does not apply, or cannot look


def test_na_without_a_board_or_a_schematic(tmp_path):
    assert PcbPlace().run(Context(repo=tmp_path)).status == "na"
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    result = PcbPlace().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert result.status == "na" and "no schematic" in result.evidence


def test_na_when_no_fact_asks_for_a_capacitor(tmp_path):
    fact = HEAD + 'nothing_required = "a plain buffer, p1"\n'
    result = _run(tmp_path, **{**_regulator((10, 1.5)), "fact": fact})
    assert result.status == "na"
    assert "no part fact on this board asks for a capacitor" in result.evidence


def test_a_netlist_that_cannot_be_exported_is_a_refusal_not_a_pass(
    tmp_path, monkeypatch
):
    def broken(self):
        raise ForgeError("kicad-cli is not installed")

    monkeypatch.setattr(Context, "netlist", broken)
    result = _run(tmp_path, **_regulator((10, 1.5)))
    assert result.status == "fail"
    assert [f.key for f in result.findings] == ["unchecked"]


def test_a_part_the_board_does_not_have_is_left_to_pcb_parity(tmp_path):
    spec = _regulator((10, 1.5))
    spec["board"] = spec["board"][1:]  # no U1
    result = _run(tmp_path, **spec)
    assert result.status == "pass"
    assert "2 on a part the board does not have (PCB-PARITY)" in result.evidence


def test_the_gate_runs_at_layout_and_fab_and_says_what_it_checks():
    from kforge import gates

    gate = next(g for g in gates.all_gates() if g.id == "PCB-PLACE")
    assert gate.stages == {"layout", "fab"}
    assert "within reach of the pin it serves" in gate.what
    assert "exposed pad and pour island has a via" in gate.what


# --- the measure itself


def test_pad_gap_is_edge_to_edge_and_zero_when_pads_touch():
    a = Part(ref="A", x_mm=0, y_mm=0, rotation_deg=0.0, lands=(_pad("1", 0, 0, "N"),))
    for at, gap in [
        ((4, 0), 3.0),
        ((0, -4), 3.0),
        ((4, 5), 5.0),
        ((1, 0), 0.0),
        ((0.5, 0.5), 0.0),
    ]:
        b = Part(
            ref="B",
            x_mm=at[0],
            y_mm=at[1],
            rotation_deg=0.0,
            lands=(_pad("1", 0, 0, "N"),),
        )
        assert pad_gap_mm(a, a.lands[0], b, b.lands[0]) == pytest.approx(gap), at


def test_pad_gap_uses_a_long_pad_the_way_it_lies():
    long = Land("1", 0, 0, 4.0, 1.0, "rect", pad_type="smd", net="N", rotation_deg=90.0)
    a = Part(ref="A", x_mm=0, y_mm=0, rotation_deg=90.0, lands=(long,))
    b = Part(ref="B", x_mm=0, y_mm=6, rotation_deg=0.0, lands=(_pad("1", 0, 0, "N"),))
    # Turned a quarter, the pad reaches 2 mm up the board, not 0.5.
    assert pad_gap_mm(a, a.lands[0], b, b.lands[0]) == pytest.approx(3.5)


def test_facts_show_parts_lists_what_each_pin_asks_for(tmp_path, capsys):
    """Placing a part starts from which of its pins need a capacitor."""
    from kforge.cli import main

    folder = tmp_path / "kforge.facts" / "parts"
    folder.mkdir(parents=True)
    (folder / "ACME__REG33.toml").write_text(SUPPLY)
    assert main(["facts", "show", "parts", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "ACME REG33  [LCSC C100001]\n  ACME REG33 datasheet rev C\n" in out
    assert (
        "  pin 1: a capacitor, at least 2.7 uF, to pin GND; it may stand by "
        "pin 3 instead" in out
    )
    # The shipped facts are listed too: a repo's own are an overlay.
    assert "Nordic Semiconductor nRF52833-QDAA-R  [LCSC C2895249]" in out


# --- a minimum the capacitors meet together


ADDED_UP = (
    HEAD
    + """
[[require]]
pins = ["1"]
cap = { min_uf = 2.7, to = "GND", together = true, near = ["3"] }
why = "the supply needs 2.7 uF from its capacitors, p150"
"""
)


def _supply(caps):
    """U1's supply on pins 1 (0, 0) and 3 (10, 0); `caps`: value and place."""
    spec = _processor([at for _, at in caps])
    spec["caps"] = {f"C{i + 1}": (value, "VDD") for i, (value, _) in enumerate(caps)}
    return spec


def test_capacitors_in_reach_are_added_up(tmp_path):
    # 1 uF by pin 1 and 2.2 uF by pin 3: neither is 2.7, together they are.
    spec = _supply([("1uF", (0, 1.5)), ("2.2uF", (10, 1.5))])
    assert _run(tmp_path, fact=ADDED_UP, **spec).status == "pass"


def test_a_capacitor_out_of_reach_does_not_count_towards_the_sum(tmp_path):
    spec = _supply([("1uF", (0, 1.5)), ("2.2uF", (30, 0))])
    (f,) = _run(tmp_path, fact=ADDED_UP, **spec).findings
    assert f.key == "U1:1:cap-together"
    assert "needs at least 2.7 uF within 3 mm of one of pins 1 or 3" in f.detail
    assert "those in reach add up to 1 uF (C1 1 uF)" in f.detail
    assert "the nearest beyond it, C2 (2.2 uF), is 19.00 mm away" in f.detail


def test_too_little_on_the_whole_board_is_sch_datasheets_finding(tmp_path):
    spec = _supply([("1uF", (0, 1.5)), ("100nF", (30, 0))])
    assert _run(tmp_path, fact=ADDED_UP, **spec).status == "pass"


def test_a_sum_takes_no_capacitor_from_a_pin_that_needs_its_own(tmp_path):
    """The supply's 2.7 uF and a pin's own 100 nF are two rules on one net.
    The capacitor by the pin counts towards the sum and is still the pin's."""
    both = (
        ADDED_UP
        + """
[[require]]
pins = ["3"]
cap = { min_uf = 0.1, to = "GND" }
why = "100 nF at this pin, p40"
"""
    )
    spec = _supply([("2.2uF", (0, 1.5)), ("1uF", (10, 1.5))])
    assert _run(tmp_path, fact=both, **spec).status == "pass"


# --- an exposed pad with no via, and a pour island with no via


def _poured(parts=(), vias=(), islands=(), layers=("F.Cu", "B.Cu")):
    """A board of these parts and vias, with `islands` as (net, layer,
    x0, y0, x1, y1) rectangles of fill."""
    from kforge.model import FilledZone, Stackup

    zones = tuple(
        FilledZone(
            net=net, layer=layer,
            points=((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
            min_x_mm=x0, min_y_mm=y0, max_x_mm=x1, max_y_mm=y1,
        )
        for net, layer, x0, y0, x1, y1 in islands
    )  # fmt: skip
    return Design(
        source=Path("b.kicad_pcb"),
        kind="pcb",
        parts={p.ref: p for p in parts},
        vias=tuple(vias),
        zones=zones,
        stackup=Stackup(copper_layers=tuple(layers)),
    )


def _board_only(tmp_path, design, overrides=()):
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    ctx = Context(
        repo=tmp_path, pcb=tmp_path / "b.kicad_pcb", overrides=list(overrides)
    )
    ctx._pcb_design = design
    return PcbPlace().run(ctx)


def _qfn(ep_net="GND", holes=()):
    """U1 at (10, 10): pin 1 beside a 3 x 3 mm exposed pad, 41."""
    ep = Land("41", 0, 0, 3.0, 3.0, "rect", pad_type="smd", net=ep_net, heatsink=True)
    own = tuple(
        Land(
            "41",
            x,
            y,
            0.5,
            0.5,
            "circle",
            pad_type="thru_hole",
            drill_mm=0.3,
            net=ep_net,
        )
        for x, y in holes
    )
    return Part(
        ref="U1", x_mm=10.0, y_mm=10.0, rotation_deg=0.0, side="F",
        lands=(_pad("1", -3, 0, "SIG"), ep, *own),
    )  # fmt: skip


def _via(x, y, net="GND"):
    from kforge.model import Via

    return Via(x_mm=x, y_mm=y, drill_mm=0.3, net=net)


GROUND = ("GND", "F.Cu", 0, 0, 20, 20)


def test_an_exposed_pad_with_no_via_in_it_is_refused(tmp_path):
    """A radio's ground pad that reached its plane through two 0.10 mm
    tracks: netlist right, DRC clean."""
    result = _board_only(tmp_path, _poured([_qfn()], [_via(18, 18)], [GROUND]))
    (f,) = result.findings
    assert f.key == "U1:41:no-via"
    assert "U1 pad 41 (GND), its exposed pad, 3 x 3 mm, has no via in it" in f.detail
    assert f.at == ((10.0, 10.0),)
    assert "1 exposed pad(s), each to have a via in it" in result.evidence


def test_a_via_in_the_exposed_pad_meets_it(tmp_path):
    design = _poured([_qfn()], [_via(10.5, 9.5)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def test_a_via_of_another_net_in_the_pad_does_not(tmp_path):
    design = _poured([_qfn()], [_via(10.5, 9.5, net="V3V3"), _via(18, 18)], [GROUND])
    assert [f.key for f in _board_only(tmp_path, design).findings] == ["U1:41:no-via"]


def test_a_footprints_own_thermal_vias_count(tmp_path):
    # KiCad's _ThermalVias footprints carry their holes as pads of their own.
    design = _poured([_qfn(holes=[(0.75, 0.75)])], [_via(18, 18)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def test_an_exposed_pad_on_a_net_with_no_pour_has_nothing_to_reach(tmp_path):
    design = _poured([_qfn(ep_net="SW")], [_via(18, 18)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def test_a_turned_part_is_looked_at_where_its_pad_lies(tmp_path):
    part = _qfn()
    turned = Part(
        ref="U1", x_mm=10.0, y_mm=10.0, rotation_deg=90.0, side="F",
        lands=tuple(
            Land(l.number, l.x_mm, l.y_mm, 1.0 if l.heatsink else l.size_x_mm,
                 4.0 if l.heatsink else l.size_y_mm, l.shape, pad_type=l.pad_type,
                 net=l.net, heatsink=l.heatsink, rotation_deg=90.0)
            for l in part.lands
        ),
    )  # fmt: skip
    # A 1 x 4 mm pad turned a quarter lies 4 mm along x: (11.8, 10) is in it.
    inside = _poured([turned], [_via(11.8, 10.0)], [GROUND])
    assert _board_only(tmp_path, inside).status == "pass"
    outside = _poured([turned], [_via(10.0, 11.8)], [GROUND])
    assert [f.key for f in _board_only(tmp_path, outside).findings] == ["U1:41:no-via"]


def test_a_pour_island_with_no_via_is_refused(tmp_path):
    """The cell's negative terminal on 9 mm2 of ground with no via."""
    design = _poured(
        vias=[_via(5, 5)],
        islands=[("GND", "F.Cu", 0, 0, 10, 10), ("GND", "F.Cu", 30, 30, 33, 33)],
    )
    result = _board_only(tmp_path, design)
    (f,) = result.findings
    assert f.key == "island:GND:F.Cu@32,32"
    assert "an island of GND on F.Cu, 9.0 mm2, has no via or plated hole" in f.detail
    assert f.detail.endswith("kforge board stitch --net GND gives it one")
    assert f.at == ((31.5, 31.5),)
    assert "2 pour island(s) on the outer layers, each to have a via" in result.evidence


def test_a_through_hole_pad_ties_an_island_as_a_via_does(tmp_path):
    j1 = Part(
        ref="J1", x_mm=31.0, y_mm=31.0, rotation_deg=0.0, side="F",
        lands=(Land("1", 0, 0, 1.7, 1.7, "circle", pad_type="thru_hole",
                    drill_mm=1.0, net="GND"),),
    )  # fmt: skip
    design = _poured([j1], islands=[("GND", "F.Cu", 30, 30, 33, 33)])
    assert _board_only(tmp_path, design).status == "pass"


def test_a_via_whose_ring_reaches_into_an_island_ties_it(tmp_path):
    """T45 6.2: the fill round U5 pin 16 ends 0.01 mm short of the centre of
    the via in that pad, and the via's 0.6 mm ring overlaps it."""
    island = ("GND", "F.Cu", 30, 30, 33, 33)
    joined = replace(_via(33.01, 31), size_mm=0.6)
    assert _board_only(tmp_path, _poured(vias=[joined], islands=[island])).status == "pass"  # fmt: skip
    for apart in (
        replace(_via(33.5, 31), size_mm=0.6),
        replace(joined, net="+3V3"),
    ):
        design = _poured(vias=[apart], islands=[island])
        assert _board_only(tmp_path, design).status == "fail"


def test_a_scrap_of_fill_between_pads_is_not_an_island(tmp_path):
    design = _poured(vias=[_via(5, 5)], islands=[
        ("GND", "F.Cu", 0, 0, 10, 10), ("GND", "F.Cu", 30, 30, 30.9, 30.9)])  # fmt: skip
    result = _board_only(tmp_path, design)
    assert result.status == "pass"
    assert "1 pour island(s)" in result.evidence


def test_islands_on_inner_layers_and_of_rule_areas_are_not_checked(tmp_path):
    design = _poured(
        vias=[_via(5, 5)],
        islands=[
            ("GND", "F.Cu", 0, 0, 10, 10),
            ("GND", "In1.Cu", 30, 30, 40, 40),
            (None, "F.Cu", 50, 50, 60, 60),
        ],
        layers=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"),
    )
    assert _board_only(tmp_path, design).status == "pass"


def test_a_board_with_one_copper_layer_has_nothing_to_stitch_to(tmp_path):
    design = _poured(islands=[("GND", "F.Cu", 0, 0, 10, 10)], layers=("F.Cu",))
    assert _board_only(tmp_path, design).status == "na"


def test_an_island_can_be_accepted_where_it_is(tmp_path):
    design = _poured(islands=[("GND", "B.Cu", 30, 30, 33, 33)])
    kept = Override(gate="PCB-PLACE", key="island:GND:B.Cu@32,32",
                    because="a guard ring, floating by design", date="2026-12-09")  # fmt: skip
    assert _board_only(tmp_path, design, [kept]).status == "pass"


def test_the_board_only_checks_run_without_a_schematic(tmp_path):
    result = _board_only(tmp_path, _poured([_qfn()], [_via(18, 18)], [GROUND]))
    assert result.status == "fail"
    assert "no schematic, so no capacitor was checked" in result.evidence


def test_a_board_file_marks_its_exposed_pad(tmp_path):
    from kforge.model.from_pcb import load_pcb

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))'
        ' (footprint "QFN" (layer "F.Cu") (at 5 5) (property "Reference" "U1")'
        ' (pad "1" smd rect (at -3 0) (size 0.3 0.8) (net "A"))'
        ' (pad "41" smd rect (at 0 0) (size 3 3) (property pad_prop_heatsink)'
        ' (net "GND"))))'
    )
    lands = {l.number: l.heatsink for l in load_pcb(pcb).parts["U1"].lands}
    assert lands == {"1": False, "41": True}


def _unmarked(big_at=(0, 0), big=(3.0, 3.0), pins=8):
    """A part whose footprint marks no heatsink pad: `pins` small pads in
    two rows, and one large pad at `big_at`."""
    small = tuple(
        Land(str(i + 1), -2 + (i % 4) * 1.3, -3 if i < 4 else 3, 0.3, 0.8, "rect",
             pad_type="smd", net="SIG")
        for i in range(pins)
    )  # fmt: skip
    large = Land("EP", *big_at, *big, "rect", pad_type="smd", net="GND")
    return Part(ref="U1", x_mm=10.0, y_mm=10.0, rotation_deg=0.0, side="F",
                lands=(*small, large))  # fmt: skip


def test_an_unmarked_pad_is_taken_as_exposed_when_large_and_central(tmp_path):
    """Imported footprints rarely carry KiCad's heatsink mark: the radio
    whose ground pad the review found had none."""
    result = _board_only(tmp_path, _poured([_unmarked()], [_via(18, 18)], [GROUND]))
    assert [f.key for f in result.findings] == ["U1:EP:no-via"]


def test_a_large_pad_at_the_edge_is_a_mounting_pad_not_an_exposed_one(tmp_path):
    design = _poured([_unmarked(big_at=(4.5, 0))], [_via(18, 18)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def test_a_pad_too_small_to_hold_the_boards_via_is_not_asked_for_one(tmp_path):
    from kforge.model import Via

    wide = Via(x_mm=18, y_mm=18, drill_mm=0.3, size_mm=0.6, net="GND")
    design = _poured([_unmarked(big=(0.5, 3.0))], [wide], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def test_a_part_of_a_few_pads_has_no_exposed_pad_to_guess_at(tmp_path):
    # A SOT-223: three leads and a tab. Nothing marks the tab, and four
    # pads are too few to call one of them the exposed pad.
    design = _poured([_unmarked(pins=3)], [_via(18, 18)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def _module(gnd_numbers=("41",) * 9):
    """A WROOM-style module at (10, 10): 40 edge pads and, under it, its
    exposed pad drawn as a 3 x 3 grid of 0.9 mm pads at 1.4 mm pitch that
    share one number (Espressif ESP32-S3-WROOM-1U datasheet v1.8, p46)."""
    edge = tuple(
        Land(str(i + 1), -8.75 if i < 20 else 8.75, -9.0 + (i % 20) * 0.9,
             1.5, 0.9, "rect", pad_type="smd", net="GND" if i == 0 else f"S{i}")
        for i in range(40)
    )  # fmt: skip
    grid = tuple(
        Land(n, -1.4 + 1.4 * (k % 3), -1.4 + 1.4 * (k // 3), 0.9, 0.9, "rect",
             pad_type="smd", net="GND")
        for k, n in enumerate(gnd_numbers)
    )  # fmt: skip
    return Part(ref="U1", x_mm=10.0, y_mm=10.0, rotation_deg=0.0, side="F",
                lands=(*edge, *grid))  # fmt: skip


def test_an_exposed_pad_split_into_sub_pads_is_one_exposed_pad(tmp_path):
    """dyad.ink Rev B main: the module's ground pad, nine pads numbered 41,
    had its nearest ground via 7.5 mm away and the gate did not see it."""
    result = _board_only(tmp_path, _poured([_module()], [_via(18, 18)], [GROUND]))
    assert [f.key for f in result.findings] == ["U1:41:no-via"]
    assert "1 exposed pad(s), each to have a via in it" in result.evidence


def test_a_via_between_the_sub_pads_meets_it(tmp_path):
    # Espressif puts the vias in the gaps between the sub-pads.
    design = _poured([_module()], [_via(10.7, 10.7)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def test_pads_that_share_a_number_but_lie_apart_are_not_an_exposed_pad(tmp_path):
    part = _module(gnd_numbers=())
    apart = Part(ref="U1", x_mm=10.0, y_mm=10.0, rotation_deg=0.0, side="F",
                 lands=(*part.lands,
                        Land("41", -8.75, 9.0, 1.5, 0.9, "rect", pad_type="smd", net="GND"),
                        Land("41", 8.75, 9.0, 1.5, 0.9, "rect", pad_type="smd", net="GND")))  # fmt: skip
    design = _poured([apart], [_via(18, 18)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def test_a_connectors_two_mounting_pads_are_not_an_exposed_pad(tmp_path):
    """An FPC connector's MP pads share a number and ground, and their box
    is central and half full; they stand 4.5 mm apart, not packed."""
    pins = tuple(
        Land(str(i + 1), -2.25 + 0.5 * i, -1.5, 0.3, 1.0, "rect", pad_type="smd",
             net=f"S{i}")
        for i in range(10)
    )  # fmt: skip
    mp = tuple(
        Land("MP", x, 0.5, 2.3, 3.1, "rect", pad_type="smd", net="GND")
        for x in (-3.42, 3.42)
    )
    part = Part(ref="J2", x_mm=10.0, y_mm=10.0, rotation_deg=0.0, side="F",
                lands=(*pins, *mp))  # fmt: skip
    design = _poured([part], [_via(18, 18)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"


def test_paste_windows_that_share_a_number_are_not_pads(tmp_path):
    part = _module(gnd_numbers=())
    paste = tuple(
        Land("", -1.4 + 1.4 * (k % 3), -1.4 + 1.4 * (k // 3), 0.9, 0.9, "rect",
             pad_type="smd", layers=("F.Paste",))
        for k in range(9)
    )  # fmt: skip
    windows = Part(ref="U1", x_mm=10.0, y_mm=10.0, rotation_deg=0.0, side="F",
                   lands=(*part.lands, *paste))  # fmt: skip
    design = _poured([windows], [_via(18, 18)], [GROUND])
    assert _board_only(tmp_path, design).status == "pass"
