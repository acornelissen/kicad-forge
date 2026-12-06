import pytest

from kforge import ForgeError
from kforge.gates.base import Context
from kforge.gates.pcb_zonefill import DIFF_KEY, STALE_MM2, PcbZonefill
from kforge.model import Design, FilledZone, ZoneOutline
from kforge.report.board_diff import LayerDiff

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'


def _board(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    return tmp_path / "b.kicad_pcb"


def _zone(layer, net="GND"):
    return FilledZone(
        net=net, layer=layer, points=(), min_x_mm=0, min_y_mm=0, max_x_mm=1, max_y_mm=1
    )


def _delta(layer, mm2):
    """A LayerDiff whose changed area works out to mm2 at the module's DPI."""
    per_px = LayerDiff(layer, 1, 1, b"").changed_mm2
    return LayerDiff(
        layer=layer,
        changed_pixels=round(mm2 / per_px),
        total_pixels=2_174_960,
        png_bytes=b"",
    )


def _outline(layers, filled=None, net="GND", keepout=False, uuid="dead0001"):
    """`filled` defaults to every declared layer. is_filled tracks it, the
    way KiCad's own (fill yes ...) flag does - it is written iff the zone
    has fill data, never as a statement of intent."""
    filled_layers = frozenset(tuple(layers) if filled is None else filled)
    return ZoneOutline(
        net=net,
        layers=tuple(layers),
        is_filled=bool(filled_layers),
        is_keepout=keepout,
        filled_layers=filled_layers,
        uuid=uuid,
    )


def _ctx(tmp_path, zones=(), diff=None, outlines=None):
    """`outlines` defaults to one fully-poured zone per FilledZone, which is
    what a board that has been poured looks like."""
    if outlines is None:
        outlines = tuple(_outline([z.layer], net=z.net) for z in zones)
    design = Design(
        source=_board(tmp_path), kind="pcb", zones=zones, zone_outlines=outlines
    )
    extras = {DIFF_KEY: diff} if diff else {}
    ctx = Context(repo=tmp_path, pcb=design.source, extras=extras)
    ctx._pcb_design = design  # pre-seed the memoized cache, skip real parsing
    return ctx


def test_na_without_pcb(tmp_path):
    assert PcbZonefill().run(Context(repo=tmp_path)).status == "na"


def test_na_when_the_board_has_no_zones(tmp_path):
    r = PcbZonefill().run(_ctx(tmp_path, zones=()))
    assert r.status == "na"
    assert "no zones" in r.evidence


def test_refuses_when_kicad_cli_is_unavailable(tmp_path):
    # This was once n/a.
    def unavailable(pcb, layers):
        raise ForgeError("kicad-cli not found")

    r = PcbZonefill().run(_ctx(tmp_path, zones=(_zone("F.Cu"),), diff=unavailable))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["unchecked"]
    assert "kicad-cli" in r.findings[0].detail


def test_a_zone_that_was_never_poured_fails_and_names_it(tmp_path):
    """ICARUS field report 03: four In1.Cu ground zones, drawn and never
    filled, read as "no zones on this board" and the gate went NA. A pcbnew
    oracle put the same file 3416.77 mm2 from a fresh pour - 68,000x the
    floor. An unfilled zone is not no zones; it is the worst case this gate
    exists for, because those gerbers carry no plane copper at all."""

    def never_called(pcb, layers):
        raise AssertionError("nothing is poured; there is nothing to compare")

    r = PcbZonefill().run(
        _ctx(
            tmp_path,
            zones=(),
            outlines=tuple(
                _outline(["In1.Cu"], filled=(), net=n, uuid=f"zone000{i}")
                for i, n in enumerate(("/A1_GND", "/A2_GND", "/B_GND", "/C_GND"))
            ),
            diff=never_called,
        )
    )
    assert r.status == "fail"
    assert len(r.findings) == 4
    assert r.findings[0].key == "In1.Cu:/A1_GND:zone0000"
    assert "never poured" in r.findings[0].detail
    assert "no plane copper" in r.findings[0].detail


def test_one_unpoured_layer_of_a_poured_zone_is_still_a_finding(tmp_path):
    asked = []

    def record(pcb, layers):
        asked.extend(layers)
        return [_delta(la, 0.0) for la in layers]

    r = PcbZonefill().run(
        _ctx(
            tmp_path,
            zones=(_zone("F.Cu"),),
            outlines=(_outline(["F.Cu", "B.Cu"], filled=("F.Cu",)),),
            diff=record,
        )
    )
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["B.Cu:GND:dead0001"]
    assert asked == ["F.Cu"]  # only the layer with copper to compare


def test_a_rule_area_is_not_an_unpoured_zone(tmp_path):
    r = PcbZonefill().run(
        _ctx(
            tmp_path,
            outlines=(_outline(["F.Cu", "B.Cu"], filled=(), net=None, keepout=True),),
        )
    )
    assert r.status == "na"
    assert "no zones" in r.evidence


def test_two_zones_on_one_net_and_layer_get_distinct_override_keys(tmp_path):
    """Several pours on one plane and one net is the normal shape of a real
    board (67Back v2 carries two GND zones on In1.Cu and two SYS_3V3 on
    In2.Cu). Findings key overrides, and finish() accepts every finding whose
    (gate, key) matches - so a layer:net key would let one --accept written
    for one zone silence a second unpoured plane, forever, including zones
    added later."""
    r = PcbZonefill().run(
        _ctx(
            tmp_path,
            outlines=(
                _outline(["In1.Cu"], filled=(), uuid="aaaa1111"),
                _outline(["In1.Cu"], filled=(), uuid="bbbb2222"),
            ),
            diff=lambda pcb, layers: [],
        )
    )
    assert r.status == "fail"
    keys = [f.key for f in r.findings]
    assert keys == ["In1.Cu:GND:aaaa1111", "In1.Cu:GND:bbbb2222"]
    assert len(set(keys)) == 2


def test_an_unpoured_finding_survives_kicad_cli_being_unavailable(tmp_path):
    """A zone with no fill under it is read out of the board file itself and
    needs no external tool. Reporting NA because the rasterizer is missing
    would put the gate back to silent on its worst case, one tool outage
    away."""

    def unavailable(pcb, layers):
        raise ForgeError("kicad-cli not found")

    r = PcbZonefill().run(
        _ctx(
            tmp_path,
            zones=(_zone("F.Cu"),),
            outlines=(
                _outline(["F.Cu"]),
                _outline(["In1.Cu"], filled=(), net="GND2", uuid="cccc3333"),
            ),
            diff=unavailable,
        )
    )
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["In1.Cu:GND2:cccc3333"]
    assert "kicad-cli" in r.evidence


def test_current_fill_passes(tmp_path):
    """Every real board measured (T45 v5/v6, L45, ICARUS coupon - 11 zone
    layers) differs by exactly zero pixels when its fill is current."""
    r = PcbZonefill().run(
        _ctx(
            tmp_path,
            zones=(_zone("F.Cu"), _zone("B.Cu")),
            diff=lambda pcb, layers: [_delta(la, 0.0) for la in layers],
        )
    )
    assert r.status == "pass"


def test_stale_fill_fails_and_names_the_layer(tmp_path):
    r = PcbZonefill().run(
        _ctx(
            tmp_path,
            zones=(_zone("F.Cu"), _zone("B.Cu")),
            diff=lambda pcb, layers: [
                _delta("F.Cu", 32.0),  # a 1mm track's worth of pour change
                _delta("B.Cu", 0.0),
            ],
        )
    )
    assert r.status == "fail"
    # The layer and how much is stale, in whole mm2 rounded up.
    assert [f.key for f in r.findings] == ["F.Cu@32"]
    assert "32" in r.findings[0].detail


def test_difference_below_the_calibrated_floor_passes(tmp_path):
    """A fresh pour tessellates differently from the stored one, so a current
    board can still differ by a stray pixel or two (measured: 0 at 150 dpi, 1
    at 600, 7 at 1200). Below the floor is not a finding."""
    r = PcbZonefill().run(
        _ctx(
            tmp_path,
            zones=(_zone("F.Cu"),),
            diff=lambda pcb, layers: [_delta("F.Cu", STALE_MM2 * 0.5)],
        )
    )
    assert r.status == "pass"


def test_only_layers_that_actually_have_zones_are_plotted(tmp_path):
    """Plotting a layer with no pour on it costs a kicad-cli run and can only
    ever report zero."""
    asked = []

    def record(pcb, layers):
        asked.extend(layers)
        return [_delta(la, 0.0) for la in layers]

    PcbZonefill().run(
        _ctx(tmp_path, zones=(_zone("In1.Cu"), _zone("In1.Cu")), diff=record)
    )
    assert asked == ["In1.Cu"]  # deduplicated, and F.Cu never asked for


def test_override_accepts_a_stale_layer(tmp_path):
    from kforge.gates.overrides import Override

    ctx = _ctx(
        tmp_path,
        zones=(_zone("F.Cu"),),
        diff=lambda pcb, layers: [_delta("F.Cu", 32.0)],
    )
    ctx.overrides = [
        Override(
            gate="PCB-ZONEFILL",
            key="F.Cu@32",
            because="pouring by hand before fab",
            date="2026-08-17",
        )
    ]
    r = PcbZonefill().run(ctx)
    assert r.status == "pass"
    assert [f.key for f in r.accepted] == ["F.Cu@32"]


STALE_TRACK = """\t(segment
\t\t(start 100.0 80.0)
\t\t(end 150.0 110.0)
\t\t(width 1.0)
\t\t(layer "F.Cu")
\t\t(net "5VBUS")
\t\t(uuid "deadbeef-0000-4000-8000-000000000001")
\t)
"""


@pytest.mark.corpus
@pytest.mark.kicad
def test_corpus_board_edited_after_its_pour_is_caught(t45, tmp_path):
    """The whole chain against real kicad-cli: copy a real board, lay a 1mm
    track straight across a pour without re-pouring, and the gate has to see
    the copper that a fab export would now get wrong."""
    stale = tmp_path / "stale.kicad_pcb"
    text = (t45 / "EnlargerTimerv6.0.kicad_pcb").read_text(encoding="utf-8")
    assert "\t(segment\n" in text
    stale.write_text(
        text.replace("\t(segment\n", STALE_TRACK + "\t(segment\n", 1), encoding="utf-8"
    )

    r = PcbZonefill().run(Context(repo=tmp_path, pcb=stale))
    assert r.status == "fail"
    assert [f.key.split("@")[0] for f in r.findings] == ["F.Cu"]
    # Comfortably above the floor, not a borderline call.
    assert "mm2" in r.findings[0].detail


@pytest.mark.corpus
@pytest.mark.kicad
def test_corpus_real_boards_have_current_fills(t45):
    """The calibration, as a test: real boards whose fills are current must
    not trip this gate. If KiCad's pour changes in a future version such that
    a fresh refill no longer matches a stored one, this fails loudly here
    rather than crying wolf on every board in the field."""
    design_pcb = t45 / "EnlargerTimerv6.0.kicad_pcb"
    ctx = Context(repo=t45, pcb=design_pcb)
    r = PcbZonefill().run(ctx)
    assert r.status == "pass", r.findings
    assert "mm2" in r.evidence


def _strip_fill(text: str) -> str:
    """A real board as it looked before anyone poured it: every
    (filled_polygon ...) block removed, and the `yes` dropped from
    (fill yes ...) - KiCad writes that token iff the zone HAS fill data,
    so a never-poured zone in a real file carries a bare (fill ...)."""
    out, i = [], 0
    while True:
        j = text.find("(filled_polygon", i)
        if j == -1:
            out.append(text[i:])
            break
        out.append(text[i:j])
        depth, k = 0, j
        while k < len(text):
            if text[k] == "(":
                depth += 1
            elif text[k] == ")":
                depth -= 1
                if depth == 0:
                    k += 1
                    break
            k += 1
        i = k
    return "".join(out).replace("(fill yes", "(fill")


@pytest.mark.corpus
def test_corpus_never_poured_board_fails_end_to_end(t45, tmp_path):
    """Parser and gate together, through a real .kicad_pcb rather than a
    hand-built Design. ICARUS's report was a board whose zones were drawn and
    never poured, and the first fix for it did not fire on a real file at all:
    it keyed on (fill yes ...) as though that were a designer setting, when
    KiCad writes it to mean "this zone currently has fill data". Every test
    for that fix hand-built a shape KiCad never produces, so they all passed.
    This one cannot: it mutates a real board into the real never-poured shape.

    No kicad-cli needed - a board with no copper in it has nothing to compare
    against a fresh pour, and the finding is read straight out of the file."""
    board = tmp_path / "never-poured.kicad_pcb"
    text = (t45 / "EnlargerTimerv6.0.kicad_pcb").read_text(encoding="utf-8")
    assert "(fill yes" in text and "(filled_polygon" in text
    board.write_text(_strip_fill(text), encoding="utf-8")

    r = PcbZonefill().run(Context(repo=tmp_path, pcb=board))
    assert r.status == "fail", r.evidence
    assert r.findings, "a board with zones and no copper in them must be a finding"
    assert all("never poured" in f.detail for f in r.findings)
    assert any(f.key.startswith("F.Cu:") for f in r.findings)
    assert len({f.key for f in r.findings}) == len(r.findings), "keys must be unique"


def test_missing_rasterizer_refuses_without_crashing_the_stage(tmp_path, monkeypatch):
    """kforge.report.board_diff needs resvg-py and Pillow. If they aren't
    installed - an older install of kforge predating the dependency, say - this
    gate must bow out, not raise ModuleNotFoundError. run_stage only converts
    ForgeError into a per-gate failure, so anything else takes down every
    other gate in the stage with it."""
    import sys

    monkeypatch.setitem(sys.modules, "kforge.report.board_diff", None)
    r = PcbZonefill().run(_ctx(tmp_path, zones=(_zone("F.Cu"),)))
    # A result, not an exception; and a refusal, not n/a.
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["unchecked"]
    assert "resvg" in r.findings[0].detail or "install" in r.findings[0].detail


VIA_ON_A_SIGNAL_NET = """\t(via
\t\t(at 36.0 74.0)
\t\t(size 0.4)
\t\t(drill 0.2)
\t\t(layers "F.Cu" "B.Cu")
\t\t(net "5VBUS")
\t\t(uuid "deadbeef-1111-4000-8000-000000000002")
\t)
"""


@pytest.mark.corpus
@pytest.mark.kicad
def test_corpus_single_via_added_after_the_pour_is_caught(t45, tmp_path):
    """The 2026-08-20 ICARUS regression. One signal via dropped into a pour
    after the last fill takes a real void out of the copper - 0.42 mm2 by
    their pcbnew oracle - and this gate passed it, because at 150 dpi the
    void is under five pixels across and read as 0.06. Boards get stitched
    with vias after routing routinely; if this ever passes again the gate is
    back to being decorative."""
    stale = tmp_path / "stale.kicad_pcb"
    text = (t45 / "EnlargerTimerv6.0.kicad_pcb").read_text(encoding="utf-8")
    assert "\t(via\n" in text
    stale.write_text(
        text.replace("\t(via\n", VIA_ON_A_SIGNAL_NET + "\t(via\n", 1), encoding="utf-8"
    )

    r = PcbZonefill().run(Context(repo=tmp_path, pcb=stale))
    assert r.status == "fail", r.evidence


def test_changed_area_uses_the_resolution_it_was_measured_at(tmp_path):
    """LayerDiff carries its own dpi because staleness plots finer than
    revision diffing. A fixed module constant would silently mis-scale one of
    them into a wrong area."""
    from kforge.report.board_diff import _DPI, _REFILL_DPI, LayerDiff

    assert _REFILL_DPI > _DPI
    coarse = LayerDiff("In1.Cu", 100, 1000, b"", dpi=_DPI)
    fine = LayerDiff("In1.Cu", 100, 1000, b"", dpi=_REFILL_DPI)
    assert coarse.changed_mm2 > fine.changed_mm2  # same pixels, smaller pixels


def test_a_board_without_project_rules_says_the_pour_used_defaults(tmp_path):
    """kicad-cli re-pours against KiCad's defaults when there is no
    .kicad_pro, so the difference measured is staleness plus whatever the
    rules disagree about. ICARUS hit exactly this on an old revision and
    couldn't separate the two."""
    ctx = _ctx(
        tmp_path,
        zones=(_zone("In1.Cu"),),
        diff=lambda pcb, layers: [_delta("In1.Cu", 5.892)],
    )
    ctx._pcb_design.rules = {}
    r = PcbZonefill().run(ctx)
    assert r.status == "fail"
    assert "default rules" in r.evidence


def test_a_board_with_rules_says_nothing_extra(tmp_path):
    ctx = _ctx(
        tmp_path,
        zones=(_zone("In1.Cu"),),
        diff=lambda pcb, layers: [_delta("In1.Cu", 0.0)],
    )
    ctx._pcb_design.rules = {"min_track_width": 0.2}
    r = PcbZonefill().run(ctx)
    assert "default rules" not in r.evidence
