"""kforge board stackup: the one text edit kforge makes to a board file,
because pcbnew's SWIG API cannot reach the stackup."""

from __future__ import annotations

from pathlib import Path

import pytest

from kforge import ForgeError

FIX = Path(__file__).parent / "fixtures"

BARE = """(kicad_pcb
\t(version 20260206)
\t(generator "pcbnew")
\t(general
\t\t(thickness 0.11)
\t)
\t(layers
\t\t(0 "F.Cu" signal)
\t\t(2 "B.Cu" signal)
\t)
\t(setup
\t\t(pad_to_mask_clearance 0)
\t)
\t(gr_text "a (setup) in text \\" (stackup" (at 0 0) (layer "F.SilkS"))
)
"""


def _bare(tmp_path, text=BARE):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(text)
    return pcb


def test_a_two_layer_board_without_a_stackup_gets_one(tmp_path):
    """The hinge flex had no stackup at all, so FAB-STACKUP saw no finish
    and FAB-DFM no copper weight, and both needed overrides."""
    from kforge.board.stackup import stackup_text
    from kforge.model.from_pcb import load_pcb

    pcb = _bare(tmp_path)
    pcb.write_text(stackup_text(BARE, finish="ENIG", copper_oz=1.0))
    s = load_pcb(pcb).stackup
    assert s.copper_finish == "ENIG"
    assert s.copper_thickness_mm == {"F.Cu": 0.035, "B.Cu": 0.035}
    assert s.board_thickness_mm == pytest.approx(0.11)


def test_everything_outside_the_stackup_is_left_byte_for_byte(tmp_path):
    from kforge.board.stackup import stackup_text

    out = stackup_text(BARE, finish="ENIG", copper_oz=1.0)
    start = out.index("\t\t(stackup")
    end = out.index("\t\t(pad_to_mask_clearance")
    assert out[:start] + out[end:] == BARE


def test_an_existing_stackup_keeps_its_inner_layers(tmp_path):
    """Outer copper is the weight a fab order names; inner layers stay as
    the board's designer set them."""
    from kforge.board.stackup import stackup_text
    from kforge.model.from_pcb import load_pcb

    first = stackup_text(BARE, finish="HASL", copper_oz=1.0)
    four = first.replace(
        '\t\t\t(layer "B.Cu"',
        '\t\t\t(layer "In1.Cu"\n\t\t\t\t(type "copper")\n\t\t\t\t(thickness 0.0175)\n'
        '\t\t\t)\n\t\t\t(layer "B.Cu"',
    )
    pcb = _bare(tmp_path, stackup_text(four, finish="ENIG", copper_oz=2.0))
    s = load_pcb(pcb).stackup
    assert s.copper_finish == "ENIG"
    assert s.copper_thickness_mm["F.Cu"] == pytest.approx(0.07)
    assert s.copper_thickness_mm["In1.Cu"] == pytest.approx(0.0175)
    # Thicker outer copper makes a thicker board; KiCad's Board Setup says
    # so in (general (thickness)), and so does kforge: masks, core, copper.
    assert s.board_thickness_mm == pytest.approx(0.02 + 0.02 + 2 * 0.07 + 0.0175)


def test_a_multilayer_board_without_a_stackup_is_refused():
    """How its thickness splits into cores and prepregs is a fab decision
    kforge will not guess."""
    from kforge.board.stackup import stackup_text

    four = BARE.replace(
        '\t\t(2 "B.Cu" signal)', '\t\t(4 "In1.Cu" signal)\n\t\t(2 "B.Cu" signal)'
    )
    with pytest.raises(ForgeError, match="4-layer|2 copper layers"):
        stackup_text(four.replace("(2 \"B.Cu", "(6 \"In2.Cu\" signal)\n\t\t(2 \"B.Cu"),
                     finish="ENIG", copper_oz=1.0)  # fmt: skip


def test_a_multilayer_board_gets_a_stackup_when_every_dielectric_is_named():
    """The split into cores and prepregs is the caller's, never kforge's: with
    every dielectric and the inner copper named, a 4-layer board with no
    stackup gets one - prepreg against each outer foil, a core between - and
    its (general (thickness ...)) becomes the sum."""
    from kforge.board.stackup import stackup_text

    four = BARE.replace(
        '\t\t(2 "B.Cu" signal)',
        '\t\t(4 "In1.Cu" signal)\n\t\t(6 "In2.Cu" signal)\n\t\t(2 "B.Cu" signal)',
    )
    out = stackup_text(four, finish="ENIG", copper_oz=1.0, inner_copper_oz=0.5,
                       dielectric_mm={1: 0.08, 2: 0.515, 3: 0.08})  # fmt: skip
    block = out[out.index("(stackup") : out.index("(dielectric_constraints")]
    names = [ln.split('"')[1] for ln in block.splitlines() if '(layer "' in ln]
    assert names == ["F.SilkS", "F.Paste", "F.Mask", "F.Cu", "dielectric 1", "In1.Cu",
                     "dielectric 2", "In2.Cu", "dielectric 3", "B.Cu", "B.Mask",
                     "B.Paste", "B.SilkS"]  # fmt: skip
    kinds = [ln.split('"')[1] for ln in block.splitlines() if "(type " in ln]
    assert kinds[kinds.index("copper") + 1 : kinds.index("copper") + 2] == ["prepreg"]
    assert kinds.count("core") == 1 and kinds.count("prepreg") == 2
    assert '(copper_finish "ENIG")' in out
    # 2 masks 0.01, outer 0.035 x 2, inner 0.0175 x 2, 0.08 + 0.515 + 0.08
    assert "(thickness 0.8)" in out[out.index("(general") : out.index("(layers")]


def test_a_multilayer_stackup_needs_every_dielectric_named():
    from kforge.board.stackup import stackup_text

    four = BARE.replace(
        '\t\t(2 "B.Cu" signal)',
        '\t\t(4 "In1.Cu" signal)\n\t\t(6 "In2.Cu" signal)\n\t\t(2 "B.Cu" signal)',
    )
    with pytest.raises(ForgeError, match="dielectric"):
        stackup_text(four, finish="ENIG", copper_oz=1.0, inner_copper_oz=0.5,
                     dielectric_mm={1: 0.08, 2: 0.53})  # fmt: skip


def test_copper_thicker_than_the_board_is_refused():
    from kforge.board.stackup import stackup_text

    with pytest.raises(ForgeError, match="thicker than the board"):
        stackup_text(BARE, finish="ENIG", copper_oz=2.0)


def _four_layer_stackup(dielectric_2: str = "") -> str:
    """A 4-layer stackup as KiCad's Board Setup leaves it: 1 oz everywhere
    and three equal dielectrics making up 0.8 mm."""

    def layer(name, kind, mm=None, extra=""):
        th = f"\t\t\t\t(thickness {mm})\n" if mm is not None else ""
        return f'\t\t\t(layer "{name}"\n\t\t\t\t(type "{kind}")\n{th}{extra}\t\t\t)\n'

    fr4 = '\t\t\t\t(material "FR4")\n\t\t\t\t(epsilon_r 4.5)\n\t\t\t\t(loss_tangent 0.02)\n'
    return (
        "\t\t(stackup\n"
        + layer("F.SilkS", "Top Silk Screen")
        + layer("F.Paste", "Top Solder Paste")
        + layer("F.Mask", "Top Solder Mask", 0.01)
        + layer("F.Cu", "copper", 0.035)
        + layer("dielectric 1", "core", 0.213333, fr4)
        + layer("In1.Cu", "copper", 0.035)
        + layer("dielectric 2", "prepreg", 0.213333, fr4 + dielectric_2)
        + layer("In2.Cu", "copper", 0.035)
        + layer("dielectric 3", "core", 0.213333, fr4)
        + layer("B.Cu", "copper", 0.035)
        + layer("B.Mask", "Bottom Solder Mask", 0.01)
        + layer("B.Paste", "Bottom Solder Paste")
        + layer("B.SilkS", "Bottom Silk Screen")
        + '\t\t\t(copper_finish "ENIG")\n'
        + "\t\t\t(dielectric_constraints no)\n"
        + "\t\t)\n"
    )


def _four_layer(dielectric_2: str = "") -> str:
    return (
        BARE.replace("(thickness 0.11)", "(thickness 0.8)")
        .replace(
            '\t\t(2 "B.Cu" signal)',
            '\t\t(4 "In1.Cu" signal)\n\t\t(6 "In2.Cu" signal)\n\t\t(2 "B.Cu" signal)',
        )
        .replace("\t(setup\n", "\t(setup\n" + _four_layer_stackup(dielectric_2))
    )


def test_inner_copper_and_named_dielectrics_are_set(tmp_path):
    """A 4-layer board was ordered with 0.5 oz inner copper while its file
    still said 1 oz: Board Setup was the only way to change it."""
    from kforge.board.stackup import stackup_text
    from kforge.model.from_pcb import load_pcb

    out = stackup_text(
        _four_layer(),
        finish=None,
        copper_oz=None,
        inner_copper_oz=0.5,
        dielectric_mm={1: 0.1, 2: 0.475, 3: 0.1},
    )
    s = load_pcb(_bare(tmp_path, out)).stackup
    assert s.copper_thickness_mm == pytest.approx(
        {"F.Cu": 0.035, "In1.Cu": 0.0175, "In2.Cu": 0.0175, "B.Cu": 0.035}
    )
    assert s.copper_finish == "ENIG"
    assert s.board_thickness_mm == pytest.approx(0.8)
    assert "(thickness 0.475)" in out and '(type "prepreg")' in out


def test_inner_copper_alone_makes_the_board_thinner(tmp_path):
    """kforge splits no thickness into cores and prepregs: it reports the new
    total, as KiCad's Board Setup does, and the designer names dielectrics."""
    from kforge.board.stackup import stackup_text
    from kforge.model.from_pcb import load_pcb

    out = stackup_text(_four_layer(), finish=None, copper_oz=None, inner_copper_oz=0.5)
    s = load_pcb(_bare(tmp_path, out)).stackup
    assert s.board_thickness_mm == pytest.approx(0.8 - 2 * 0.0175, abs=1e-5)


def test_a_dielectric_the_stackup_does_not_have_is_refused():
    from kforge.board.stackup import stackup_text

    with pytest.raises(ForgeError, match="dielectric 4"):
        stackup_text(_four_layer(), finish=None, copper_oz=None, dielectric_mm={4: 0.1})


# A second sublayer as KiCad writes it: a bare `addsublayer` word, then the
# sublayer's own values as further children of the same layer. Checked by
# giving kicad-cli 10.0.3 both this and a parenthesised (addsublayer ...): it
# reads this as two sublayers and ignores the other.
SUBLAYER = (
    "\t\t\t\taddsublayer\n\t\t\t\t(thickness 0.1)\n"
    '\t\t\t\t(material "FR4")\n\t\t\t\t(epsilon_r 4.5)\n'
    "\t\t\t\t(loss_tangent 0.02)\n"
)


def test_the_board_thickness_counts_every_sublayer():
    """Only a layer's first thickness was summed, so a dielectric made of two
    sublayers counted once and the board came out too thin. Here the three
    dielectrics, one with a 0.1 mm second sublayer, four coppers and two
    masks make 0.9 mm at 1 oz; at 2 oz outer copper, 0.97."""
    from kforge.board.stackup import _stackup_sum, stackup_text

    assert _stackup_sum(_four_layer_stackup(SUBLAYER)) == pytest.approx(0.9, abs=1e-4)
    out = stackup_text(_four_layer(SUBLAYER), finish=None, copper_oz=2.0)
    general = out.split("(setup")[0]
    written = float(general.split("(thickness ")[1].split(")")[0])
    assert written == pytest.approx(0.97, abs=1e-4)


def test_setting_copper_leaves_a_dielectrics_sublayers_alone():
    from kforge.board.stackup import stackup_text

    out = stackup_text(_four_layer(SUBLAYER), finish="ENIG", copper_oz=2.0)
    assert out.count("addsublayer") == 1
    assert "(thickness 0.213333)" in out and "(thickness 0.1)" in out


def test_a_dielectric_with_sublayers_is_refused():
    """One thickness cannot say how it splits across KiCad's sublayers."""
    from kforge.board.stackup import stackup_text

    with pytest.raises(ForgeError, match="sublayer"):
        stackup_text(
            _four_layer(SUBLAYER), finish=None, copper_oz=None, dielectric_mm={2: 0.475}
        )


def test_inner_copper_on_a_two_layer_board_is_refused():
    from kforge.board.stackup import stackup_text

    two = stackup_text(BARE, finish="ENIG", copper_oz=1.0)
    with pytest.raises(ForgeError, match="no inner copper"):
        stackup_text(two, finish=None, copper_oz=None, inner_copper_oz=0.5)


def test_inner_copper_or_dielectrics_need_an_existing_stackup():
    from kforge.board.stackup import stackup_text

    with pytest.raises(ForgeError, match="no stackup"):
        stackup_text(BARE, finish="ENIG", copper_oz=1.0, dielectric_mm={1: 0.05})


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_kicad_reads_back_inner_copper_and_dielectrics(tmp_path):
    from kforge.board import sync
    from kforge.board.stackup import set_stackup

    pcb = tmp_path / "four.kicad_pcb"
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         copper_layers=4, thickness_mm=0.8)  # fmt: skip
    # sync gives a multilayer board no stackup; Board Setup would.
    text = pcb.read_text()
    assert "(stackup" not in text
    pcb.write_text(text.replace("\t(setup\n", "\t(setup\n" + _four_layer_stackup(), 1))
    report = set_stackup(
        pcb, inner_copper_oz=0.5, dielectric_mm={1: 0.1, 2: 0.475, 3: 0.1}
    )
    assert report.copper_mm["In1.Cu"] == pytest.approx(0.0175)
    assert report.thickness_mm == pytest.approx(0.8)


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_kicad_reads_back_what_forge_wrote(tmp_path):
    from kforge.board import sync
    from kforge.board.stackup import set_stackup

    pcb = tmp_path / "small.kicad_pcb"
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         copper_layers=2, thickness_mm=1.6)  # fmt: skip
    report = set_stackup(pcb, finish="ENIG", copper_oz=1.0)
    assert report.finish == "ENIG" and report.thickness_mm == pytest.approx(1.6)


# --- Er per dielectric


def test_each_dielectric_takes_its_own_er():
    """MRBP v3: JLC04161H-7628 quotes 4.4 for its prepreg and 4.6 for its
    core; kforge wrote 4.5 for both, which moves a USB pair's impedance."""
    from kforge.board.stackup import stackup_text

    out = stackup_text(
        _four_layer(), finish=None, copper_oz=None, dielectric_er={1: 4.6, 2: 4.4}
    )
    layers = out.split('(layer "')
    er = {
        name.split('"')[0]: name.split("(epsilon_r ")[1].split(")")[0]
        for name in layers
        if name.startswith("dielectric")
    }
    assert er == {"dielectric 1": "4.6", "dielectric 2": "4.4", "dielectric 3": "4.5"}
    # Er alone changes no thickness.
    assert out.split("(setup")[0] == _four_layer().split("(setup")[0]


def test_an_er_is_added_where_the_stackup_has_none():
    from kforge.board.stackup import stackup_text

    bare = _four_layer().replace("\t\t\t\t(epsilon_r 4.5)\n", "", 1)
    out = stackup_text(bare, finish=None, copper_oz=None, dielectric_er={1: 4.6})
    d1 = out.split('(layer "dielectric 1"')[1].split('(layer "')[0]
    assert "\t\t\t\t(thickness 0.213333)\n\t\t\t\t(epsilon_r 4.6)\n" in d1


def test_a_new_two_layer_stackup_takes_an_er():
    from kforge.board.stackup import stackup_text

    out = stackup_text(BARE, finish="ENIG", copper_oz=1.0, dielectric_er={1: 4.3})
    assert "(epsilon_r 4.3)" in out and "(epsilon_r 4.5)" not in out


@pytest.mark.parametrize(
    "er, message",
    [({4: 4.4}, "dielectric 4"), ({2: 0.9}, "vacuum"), ({2: 4.4}, "sublayer")],
)
def test_an_er_kforge_cannot_set_is_refused(er, message):
    from kforge.board.stackup import stackup_text

    with pytest.raises(ForgeError, match=message):
        stackup_text(
            _four_layer(SUBLAYER), finish=None, copper_oz=None, dielectric_er=er
        )


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_kicad_reads_back_each_er(tmp_path):
    from kforge.board import sync
    from kforge.board.stackup import set_stackup

    pcb = tmp_path / "four.kicad_pcb"
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         copper_layers=4, thickness_mm=0.8)  # fmt: skip
    text = pcb.read_text()
    pcb.write_text(text.replace("\t(setup\n", "\t(setup\n" + _four_layer_stackup(), 1))
    set_stackup(pcb, dielectric_er={1: 4.6, 2: 4.4, 3: 4.6})
    assert pcb.read_text().count("(epsilon_r 4.6)") == 2


# --- core or prepreg per dielectric


def _types(text: str) -> dict[str, str]:
    return {
        part.split('"')[0]: part.split('(type "')[1].split('"')[0]
        for part in text.split('(layer "')
        if part.startswith("dielectric")
    }


def test_each_dielectric_takes_its_own_type():
    """dyad.ink Rev B: half-b's stackup called dielectrics 1 and 3 core and
    2 prepreg, main the reverse, with the same thicknesses. A standard
    4-layer is prepreg outside one core, and only Board Setup could say so."""
    from kforge.board.stackup import stackup_text

    out = stackup_text(
        _four_layer(), finish=None, copper_oz=None,
        dielectric_type={1: "prepreg", 2: "core", 3: "prepreg"},
    )  # fmt: skip
    assert _types(out) == {
        "dielectric 1": "prepreg", "dielectric 2": "core", "dielectric 3": "prepreg"
    }  # fmt: skip
    # The type alone changes nothing else in the file.
    assert out.replace('"prepreg"', '"X"').replace('"core"', '"X"') == (
        _four_layer().replace('"prepreg"', '"X"').replace('"core"', '"X"')
    )


@pytest.mark.parametrize(
    "kind, message",
    [({4: "core"}, "dielectric 4"), ({2: "glass"}, "core or prepreg"),
     ({2: "core"}, "sublayer")],
)  # fmt: skip
def test_a_type_kforge_cannot_set_is_refused(kind, message):
    from kforge.board.stackup import stackup_text

    with pytest.raises(ForgeError, match=message):
        stackup_text(
            _four_layer(SUBLAYER), finish=None, copper_oz=None, dielectric_type=kind
        )


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_kicad_reads_back_each_type(tmp_path):
    from kforge.board import sync
    from kforge.board.stackup import set_stackup

    pcb = tmp_path / "four.kicad_pcb"
    sync(FIX / "render" / "small.net", pcb, outline=FIX / "board" / "outline.dxf",
         copper_layers=4, thickness_mm=0.8)  # fmt: skip
    text = pcb.read_text()
    pcb.write_text(text.replace("\t(setup\n", "\t(setup\n" + _four_layer_stackup(), 1))
    set_stackup(pcb, dielectric_type={1: "prepreg", 2: "core", 3: "prepreg"})
    assert _types(pcb.read_text()) == {
        "dielectric 1": "prepreg", "dielectric 2": "core", "dielectric 3": "prepreg"
    }  # fmt: skip
