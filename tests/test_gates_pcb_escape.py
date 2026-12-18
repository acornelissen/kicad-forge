import json

from kforge.gates.base import Context
from kforge.gates.pcb_escape import PcbEscape

# A 20 x 20 mm board; SIG has a pad at (10, 10) on U1 and another far off.
_EDGE = '  (gr_rect (start 0 0) (end 20 20) (layer "Edge.Cuts"))\n'


def _pad(ref, x, y, net, size=0.5):
    return (
        f'  (footprint "lib:P" (layer "F.Cu") (at {x} {y})\n'
        f'    (property "Reference" "{ref}")\n'
        f'    (pad "1" smd rect (at 0 0) (size {size} {size}) (layers "F.Cu") '
        f'(net "{net}")))\n'
    )


def _track(x0, y0, x1, y1, net, width=0.2):
    return (
        f"  (segment (start {x0} {y0}) (end {x1} {y1}) (width {width}) "
        f'(layer "F.Cu") (net "{net}"))\n'
    )


def _ring(half, *, open_side=False):
    """GND tracks in a square round (10, 10), centre lines `half` out."""
    lo, hi = 10 - half, 10 + half
    sides = [
        _track(lo, lo, hi, lo, "GND"),
        _track(lo, hi, hi, hi, "GND"),
        _track(lo, lo, lo, hi, "GND"),
    ]
    if not open_side:
        sides.append(_track(hi, lo, hi, hi, "GND"))
    return "".join(sides)


def _run(tmp_path, *items, via=0.6, project=True):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229)\n  (layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n'
        + _EDGE
        + _pad("U1", 10, 10, "SIG")
        + _pad("U2", 3, 17, "SIG")
        + _pad("U3", 17, 3, "GND")
        + "".join(items)
        + ")\n"
    )
    if project:
        default = {
            "name": "Default",
            "track_width": 0.2,
            "clearance": 0.2,
            "via_diameter": via,
            "via_drill": 0.3,
        }
        (tmp_path / "b.kicad_pro").write_text(
            json.dumps({"net_settings": {"classes": [default]}})
        )
    return PcbEscape().run(Context(repo=tmp_path, pcb=pcb))


def test_a_pad_sealed_in_by_other_nets_fails(tmp_path):
    """ICARUS Rev B: a generated escape sealed two cathodes, and the router
    said "no path" to them for 120 passes."""
    r = _run(tmp_path, _ring(0.6))
    assert r.status == "fail"
    (f,) = r.findings
    assert f.key == "U1:1"
    assert "walled in on F.Cu" in f.detail and "SIG" in f.detail


def test_a_pad_with_a_way_out_passes(tmp_path):
    assert _run(tmp_path, _ring(0.6, open_side=True)).status == "pass"


def test_a_pocket_its_net_s_via_fits_in_passes_and_its_class_decides(tmp_path):
    """Inside a ring 0.9 mm out a 0.6 mm via fits, a 1.2 mm one does not."""
    assert _run(tmp_path, _ring(0.9), via=0.6).status == "pass"
    assert _run(tmp_path, _ring(0.9), via=1.2).status == "fail"


def test_a_pad_reaching_its_own_net_s_copper_passes(tmp_path):
    """SIG copper inside the pocket, off the pad's centre: the pad can join it."""
    stub = _track(10.25, 9.9, 10.25, 10.1, "SIG", width=0.1)
    assert _run(tmp_path, _ring(0.6), stub).status == "pass"


def test_a_pad_its_own_track_covers_passes(tmp_path):
    routed = _track(10, 10, 10, 10.3, "SIG", width=0.1)
    assert _run(tmp_path, _ring(0.6), routed).status == "pass"


def test_without_the_project_file_it_cannot_check(tmp_path):
    r = _run(tmp_path, _ring(0.6), project=False)
    assert r.status == "fail" and "kicad_pro" in r.findings[0].detail


def _rule_area(x0, y0, x1, y1, forbid):
    allowed = {
        k: "allowed" for k in ("tracks", "vias", "pads", "copperpour", "footprints")
    }
    allowed.update({k: "not_allowed" for k in forbid})
    keepout = " ".join(f"({k} {v})" for k, v in allowed.items())
    return (
        f'  (zone (layers "F.Cu" "B.Cu") (keepout {keepout})\n'
        f"    (polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))\n"
    )


def test_a_rule_area_that_forbids_tracks_closes_the_way_out(tmp_path):
    gap = _rule_area(10.4, 9.2, 10.8, 10.8, {"tracks"})
    assert _run(tmp_path, _ring(0.6, open_side=True), gap).status == "fail"


def test_a_rule_area_that_forbids_vias_takes_the_via_sites(tmp_path):
    no_vias = _rule_area(9.0, 9.0, 11.0, 11.0, {"vias"})
    assert _run(tmp_path, _ring(0.9), no_vias).status == "fail"


def test_a_rule_area_that_keeps_only_footprints_out_blocks_nothing(tmp_path):
    parts = _rule_area(10.4, 9.2, 10.8, 10.8, {"footprints"})
    assert _run(tmp_path, _ring(0.6, open_side=True), parts).status == "pass"


# --- the board's .kicad_dru clearance rules


def _dru(tmp_path, text):
    (tmp_path / "b.kicad_dru").write_text("(version 1)\n" + text)


def test_a_dru_rule_that_widens_the_clearance_walls_the_pad_in(tmp_path):
    """Inside a ring 0.9 mm out a 0.6 mm via fits at the class's 0.2 mm,
    and not at a rule's 0.6 mm from GND."""
    _dru(
        tmp_path,
        '(rule "keep GND back" (constraint clearance (min 0.6mm))\n'
        "  (condition \"A.NetName == 'GND'\"))\n",
    )
    r = _run(tmp_path, _ring(0.9))
    assert r.status == "fail" and [f.key for f in r.findings] == ["U1:1"]
    assert "1 .kicad_dru clearance rule(s) applied" in r.evidence


def test_a_dru_rule_that_narrows_the_clearance_frees_the_pad(tmp_path):
    """The ring 0.6 mm out seals the pad at 0.2 mm; at 0.1 a via fits."""
    _dru(
        tmp_path,
        '(rule "tight" (constraint clearance (min 0.1mm))\n'
        "  (condition \"A.NetName == 'SIG' && B.NetName == 'G*'\"))\n",
    )
    assert _run(tmp_path, _ring(0.6)).status == "pass"


def test_a_dru_rule_for_other_items_changes_nothing(tmp_path):
    """Pad to pad inside U3, and SIG to zones: neither is the escaping
    track or via against a GND track."""
    _dru(
        tmp_path,
        '(rule "U3 land" (constraint clearance (min 0.05mm))\n'
        "  (condition \"A.Type == 'Pad' && B.Type == 'Pad' && A.memberOfFootprint('U3')\"))\n"
        '(rule "SIG off zones" (constraint clearance (min 0.05mm))\n'
        "  (condition \"A.NetName == 'SIG' && B.Type == 'Zone'\"))\n",
    )
    assert _run(tmp_path, _ring(0.6)).status == "fail"


def test_a_dru_rule_it_cannot_read_stops_the_gate(tmp_path):
    _dru(
        tmp_path,
        '(rule "odd" (constraint clearance (min 0.3mm))\n'
        "  (condition \"A.insideArea('X')\"))\n",
    )
    r = _run(tmp_path, _ring(0.6, open_side=True))
    assert r.status == "fail" and r.findings[0].key == "unchecked"
    assert "'odd'" in r.findings[0].detail
