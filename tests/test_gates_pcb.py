import json
import uuid

import pytest

from kforge.gates.base import Context
from kforge.gates.pcb_armed import PcbArmed
from kforge.gates.pcb_outline import PcbOutline
from kforge.gates.pcb_silk import PcbSilk, _same_footprint
from kforge.gates.pcb_viapad import PcbViapad

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'


def _board(tmp_path, rules, severities=None):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    (tmp_path / "b.kicad_pro").write_text(
        json.dumps(
            {
                "board": {
                    "design_settings": {
                        "rules": rules,
                        "rule_severities": severities or {},
                    }
                }
            }
        )
    )
    return tmp_path / "b.kicad_pcb"


GOOD_RULES = {
    "min_connection": 0.25,
    "min_track_width": 0.2,
    "min_hole_to_hole": 0.5,
    "min_clearance": 0.2,
    "min_resolved_spokes": 2,
}


def test_armed_pass(tmp_path):
    pcb = _board(tmp_path, GOOD_RULES)
    assert PcbArmed().run(Context(repo=tmp_path, pcb=pcb)).status == "pass"


def test_armed_zero_min_connection_fails(tmp_path):
    pcb = _board(tmp_path, {**GOOD_RULES, "min_connection": 0.0})
    r = PcbArmed().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "fail"
    assert any(f.key == "min_connection" for f in r.findings)


def test_armed_ignored_severity_fails(tmp_path):
    pcb = _board(tmp_path, GOOD_RULES, {"silk_over_copper": "ignore"})
    r = PcbArmed().run(Context(repo=tmp_path, pcb=pcb))
    assert any(f.key == "silk_over_copper" for f in r.findings)


def test_armed_missing_min_resolved_spokes_fails(tmp_path):
    rules = {k: v for k, v in GOOD_RULES.items() if k != "min_resolved_spokes"}
    pcb = _board(tmp_path, rules)
    r = PcbArmed().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "fail"
    assert any(f.key == "min_resolved_spokes" for f in r.findings)


def test_armed_min_resolved_spokes_one_fails(tmp_path):
    # IDEN45 incident: min_resolved_spokes=1 is non-zero but still lets a
    # thermal relief resolve on a single spoke - not zero, still disarmed.
    pcb = _board(tmp_path, {**GOOD_RULES, "min_resolved_spokes": 1})
    r = PcbArmed().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "fail"
    assert any(f.key == "min_resolved_spokes" for f in r.findings)


def _classes_board(tmp_path, classes):
    pcb = _board(tmp_path, GOOD_RULES)
    pro = tmp_path / "b.kicad_pro"
    data = json.loads(pro.read_text())
    data["net_settings"] = {"classes": classes}
    pro.write_text(json.dumps(data))
    return pcb


def test_armed_default_class_zero_track_width_fails(tmp_path):
    pcb = _classes_board(tmp_path, [{"name": "Default", "track_width": 0.0}])
    r = PcbArmed().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "fail"
    (f,) = [f for f in r.findings if f.key == "netclass:Default"]
    assert "0 mm" in f.detail and "Board Setup > Net Classes" in f.detail


def test_armed_named_class_zero_track_width_fails(tmp_path):
    pcb = _classes_board(
        tmp_path,
        [{"name": "Default", "track_width": 0.2}, {"name": "Power", "track_width": 0}],
    )
    r = PcbArmed().run(Context(repo=tmp_path, pcb=pcb))
    assert [f.key for f in r.findings] == ["netclass:Power"]


def test_armed_class_inheriting_default_width_passes(tmp_path):
    # KiCad gives a class that sets no track width Default's (net_settings.cpp).
    pcb = _classes_board(
        tmp_path, [{"name": "Default", "track_width": 0.25}, {"name": "Power"}]
    )
    assert PcbArmed().run(Context(repo=tmp_path, pcb=pcb)).status == "pass"


def test_armed_class_inheriting_zero_default_fails_once(tmp_path):
    pcb = _classes_board(
        tmp_path, [{"name": "Default", "track_width": 0.0}, {"name": "Power"}]
    )
    r = PcbArmed().run(Context(repo=tmp_path, pcb=pcb))
    assert [f.key for f in r.findings] == ["netclass:Default"]


def test_armed_no_rules_is_a_finding(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)  # no .kicad_pro at all
    r = PcbArmed().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail" and r.findings[0].key == "rules"


_OUTLINE = (
    '  (gr_line (start 0 0) (end 100 0) (layer "Edge.Cuts"))\n'
    '  (gr_line (start 100 0) (end 100 80) (layer "Edge.Cuts"))\n'
    '  (gr_line (start 100 80) (end 0 80) (layer "Edge.Cuts"))\n'
    '  (gr_line (start 0 80) (end 0 0) (layer "Edge.Cuts"))\n'
)


def _bounded_board(tmp_path, footprints=""):
    text = (
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        + _OUTLINE
        + footprints
        + ")\n"
    )
    p = tmp_path / "b.kicad_pcb"
    p.write_text(text)
    return p


def _footprint(ref, x, y):
    return (
        f'  (footprint "MountingHole:M2" (layer "F.Cu") (at {x} {y} 0)\n'
        f'    (property "Reference" "{ref}")\n'
        f"    (attr exclude_from_pos_files exclude_from_bom)\n"
        '    (pad "" np_thru_hole circle (at 0 0) (size 2.2 2.2) (drill 2.2)))\n'
    )


def test_outline_na_without_edge_cuts(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text('(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))')
    assert PcbOutline().run(Context(repo=tmp_path, pcb=p)).status == "na"


def test_outline_parts_without_any_outline_fail(tmp_path):
    """Parts and no Edge.Cuts at all: nothing can be said about where they
    sit, and no fab house can cut the board. That is not 'does not
    apply'."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        + _footprint("H1", 50, 40)
        + ")\n"
    )
    r = PcbOutline().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["outline"]
    assert "Edge.Cuts" in r.findings[0].detail


def test_outline_part_inside_passes(tmp_path):
    pcb = _bounded_board(tmp_path, _footprint("H1", 50, 40))
    assert PcbOutline().run(Context(repo=tmp_path, pcb=pcb)).status == "pass"


def test_outline_stray_mounting_hole_fails(tmp_path):
    # The T45 incident this exists for: a mounting hole sat outside the
    # board profile - and it's exclude_from_bom, so any in_bom filter
    # would have hidden exactly the part that mattered.
    pcb = _bounded_board(tmp_path, _footprint("H1", 137, 40))
    r = PcbOutline().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "fail"
    assert r.findings[0].key == "H1"
    assert "outside the board outline" in r.findings[0].detail


_VIAPAD_FOOTPRINT = (
    '  (footprint "X" (layer "F.Cu") (at 10 10 0)\n'
    '    (property "Reference" "U1")\n'
    '    (pad "1" smd rect (at 0 0) (size 1 1)))\n'
)
_VIA_IN_PAD = "  (via (at 10 10) (size 0.4) (drill 0.2))\n"


def _viapad_board(tmp_path, protection=""):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        + _VIAPAD_FOOTPRINT
        + _VIA_IN_PAD
        + protection
        + ")\n"
    )
    return p


def test_viapad_na_without_vias_in_pads(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        + _VIAPAD_FOOTPRINT
        + ")\n"
    )
    assert PcbViapad().run(Context(repo=tmp_path, pcb=p)).status == "na"


def test_viapad_fails_when_unprotected(tmp_path):
    pcb = _viapad_board(tmp_path)
    r = PcbViapad().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "fail"
    # One finding for each pad, so an accept covers that pad alone.
    assert [f.key for f in r.findings] == ["protection:U1:1"]
    assert "U1 pad 1" in r.findings[0].detail


def test_viapad_passes_when_protection_declared(tmp_path):
    pcb = _viapad_board(
        tmp_path,
        "  (setup (plugging (front yes) (back yes)) (capping yes))\n",
    )
    r = PcbViapad().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "pass"


_VIA_ON_PAD_EDGE = "  (via (at 10.65 10) (size 0.4) (drill 0.2))\n"


def _via_on_edge_board(tmp_path, protection=""):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        + _VIAPAD_FOOTPRINT
        + _VIA_ON_PAD_EDGE
        + protection
        + ")\n"
    )
    return p


def test_viapad_fails_a_tented_via_whose_ring_laps_a_pad(tmp_path):
    """The hole clears the pad, the ring does not: the pad's mask aperture
    opens onto the ring, so tenting cannot cover it."""
    r = PcbViapad().run(Context(repo=tmp_path, pcb=_via_on_edge_board(tmp_path)))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["ring:U1:1"]
    assert "U1 pad 1" in r.findings[0].detail


def test_viapad_passes_a_ring_on_a_pad_when_protection_declared(tmp_path):
    pcb = _via_on_edge_board(
        tmp_path, "  (setup (plugging (front yes) (back yes)) (capping yes))\n"
    )
    assert PcbViapad().run(Context(repo=tmp_path, pcb=pcb)).status == "pass"


def test_same_footprint_port():
    v = {
        "items": [
            {"description": "Reference field of R7 on F.Silkscreen"},
            {"description": "Line of R7 on F.Silkscreen"},
        ]
    }
    assert _same_footprint(v)
    v2 = {
        "items": [
            {"description": "Reference field of R7 on F.Silkscreen"},
            {"description": "Pad 2 of U3 on F.Cu"},
        ]
    }
    assert not _same_footprint(v2)


def test_silk_findings_from_drc(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "silk_over_copper",
                "description": "Silk over pads of U1",
                "items": [
                    {"description": "Text of U1 on F.Silkscreen"},
                    {"description": "Pad 3 of U1 on F.Cu"},
                ],
            },
            {
                "type": "silk_overlap",
                "description": "self overlap",
                "items": [
                    {"description": "Reference field of R7 on F.Silkscreen"},
                    {"description": "Line of R7 on F.Silkscreen"},
                ],
            },
            {"type": "track_width", "description": "unrelated"},
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert len(r.findings) == 1  # self-overlap allowed
    assert r.findings[0].key.startswith("silk_over_copper:")


def test_silk_evidence_names_the_violation_types(tmp_path, monkeypatch):
    """ICARUS read "2 silk/copper-edge violations" and went looking at the
    silkscreen. The count now names the types."""
    from kforge.gates import base

    report = {
        "violations": [
            {"type": "silk_edge_clearance", "description": "Silk clipped by edge"},
            {"type": "silk_edge_clearance", "description": "Silk clipped by edge"},
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert "silk_edge_clearance 2" in r.evidence


def test_copper_to_edge_belongs_to_the_copper_gate_not_the_silk_one(
    tmp_path, monkeypatch
):
    """The other half of ICARUS's confusion. Fixing the wording was not
    enough: copper near the board edge has no silkscreen in it, and reading
    it out of the silk gate sent them to the wrong layer to begin with."""
    from kforge.gates import base
    from kforge.gates.pcb_drc import PcbDrc

    report = {
        "violations": [
            {
                "type": "copper_edge_clearance",
                "description": "Copper too close to edge",
                "items": [],
            }
        ],
        "unconnected_items": [],
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    assert (
        PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")).status
        == "pass"
    )
    drc = PcbDrc().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert drc.status == "fail"
    assert drc.findings[0].key.startswith("copper_edge_clearance:")


def test_silk_finding_says_where_to_look(tmp_path, monkeypatch):
    """The old detail cut at 90 characters, which on a real edge-clearance
    violation landed one character before the number that decides whether it
    matters, and carried no location at all - so the reader knew the layer
    and still could not find the spot."""
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "silk_edge_clearance",
                "description": (
                    "Silkscreen clipped by board edge (board setup constraints "
                    "silk clearance 0.5000 mm; actual 0.3200 mm)"
                ),
                "items": [
                    {"description": "Track on F.Cu", "pos": {"x": 148.5, "y": 92.25}}
                ],
            }
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert "actual 0.3200 mm" in r.findings[0].detail
    # The place is the finding's own field, so it is printed the same way
    # for every gate and a program need not pick it out of the words.
    assert r.findings[0].at == ((148.5, 92.25),)


def test_silk_evidence_counts_only_violations_that_still_stand(tmp_path, monkeypatch):
    """A reference designator overlapping its own footprint is exempt. If the
    breakdown still counts it, a clean board reads "silk_overlap 1, 1
    same-footprint exemptions allowed" and looks like two things."""
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "silk_overlap",
                "description": "self overlap",
                "items": [
                    {"description": "Reference field of R7 on F.Silkscreen"},
                    {"description": "Line of R7 on F.Silkscreen"},
                ],
            }
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "pass"
    assert "silk_overlap" not in r.evidence
    assert "no silk or copper-edge violations" in r.evidence
    assert "1 same-footprint exemption(s) allowed" in r.evidence


def test_silk_evidence_when_the_board_is_clean(tmp_path, monkeypatch):
    from kforge.gates import base

    monkeypatch.setattr(base, "drc_json", lambda pcb: {"violations": []})
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "pass"
    assert r.evidence == "no silk or copper-edge violations"


def test_silk_distinct_violations_same_owner_get_different_keys(tmp_path, monkeypatch):
    """Two genuinely distinct silk_over_copper violations that happen to
    share an owner footprint (e.g. two different pads of U1 each silked
    over) must get DIFFERENT finding keys - an --accept on one must never
    silently accept the other, now or on any future run."""
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "silk_over_copper",
                "description": "Silk over pad 3 of U1",
                "items": [
                    {"description": "Text of U1 on F.Silkscreen"},
                    {"description": "Pad 3 of U1 on F.Cu"},
                ],
            },
            {
                "type": "silk_over_copper",
                "description": "Silk over pad 7 of U1",
                "items": [
                    {"description": "Text of U1 on F.Silkscreen"},
                    {"description": "Pad 7 of U1 on F.Cu"},
                ],
            },
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert len(r.findings) == 2
    keys = [f.key for f in r.findings]
    assert keys[0] != keys[1]
    assert keys[0].startswith("silk_over_copper:U1:")
    assert keys[1].startswith("silk_over_copper:U1:")


def test_silk_flags_suspected_truncation_at_kicad_error_cap(tmp_path, monkeypatch):
    """pcbnew's DRC engine silently stops counting a violation type at a
    hardcoded cap (199 per type) and the JSON report carries no signal that
    this happened - a count landing exactly on the cap must be flagged as
    unverified rather than reported as a clean, trustworthy number."""
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "silk_over_copper",
                "description": f"Silk over pads of U{i}",
                "items": [
                    {"description": f"Text of U{i} on F.Silkscreen"},
                    {"description": f"Pad 1 of U{i} on F.Cu"},
                ],
            }
            for i in range(199)
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    truncated = [f for f in r.findings if f.key == "truncated:silk_over_copper"]
    assert len(truncated) == 1
    assert "199" in truncated[0].detail


def test_silk_does_not_flag_truncation_below_the_cap(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "violations": [
            {
                "type": "silk_over_copper",
                "description": f"Silk over pads of U{i}",
                "items": [
                    {"description": f"Text of U{i} on F.Silkscreen"},
                    {"description": f"Pad 1 of U{i} on F.Cu"},
                ],
            }
            for i in range(198)
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert not any(f.key.startswith("truncated:") for f in r.findings)


def _write_silk_over_copper_board(tmp_path, n):
    """A real, loadable board with n genuine silk-over-copper defects: each
    footprint's reference text sits directly on top of its own copper pad.
    Used to prove the truncation cap against real kicad-cli output, not just
    a hand-typed JSON fixture standing in for it."""
    cols = 20
    step = 5.0
    rows = (n + cols - 1) // cols
    width = cols * step + 10
    height = rows * step + 10

    parts = [
        f'''(kicad_pcb
\t(version 20260206)
\t(generator "pcbnew")
\t(generator_version "10.0")
\t(general (thickness 1.6))
\t(paper "A4")
\t(layers
\t\t(0 "F.Cu" signal)
\t\t(2 "B.Cu" signal)
\t\t(5 "F.SilkS" user "F.Silkscreen")
\t\t(1 "F.Mask" user)
\t\t(35 "F.Fab" user)
\t\t(25 "Edge.Cuts" user)
\t)
\t(gr_rect
\t\t(start 0 0) (end {width} {height})
\t\t(stroke (width 0.1) (type default)) (fill none)
\t\t(layer "Edge.Cuts")
\t\t(uuid "{uuid.uuid4()}")
\t)
'''
    ]
    for i in range(n):
        x = 5 + (i % cols) * step
        y = 5 + (i // cols) * step
        parts.append(f'''\t(footprint "TestSilk:SilkOverCopper"
\t\t(layer "F.Cu")
\t\t(uuid "{uuid.uuid4()}")
\t\t(at {x} {y})
\t\t(property "Reference" "U{i}"
\t\t\t(at 0 0 0) (layer "F.SilkS") (uuid "{uuid.uuid4()}")
\t\t\t(effects (font (size 1 1) (thickness 0.15)))
\t\t)
\t\t(property "Value" "SilkOverCopper"
\t\t\t(at 0 1.5 0) (layer "F.Fab") (hide yes) (uuid "{uuid.uuid4()}")
\t\t\t(effects (font (size 1 1) (thickness 0.15)))
\t\t)
\t\t(pad "1" smd rect
\t\t\t(at 0 0) (size 2 2) (layers "F.Cu" "F.Mask")
\t\t\t(uuid "{uuid.uuid4()}")
\t\t)
\t)
''')
    parts.append(")\n")
    pcb = tmp_path / "truncation.kicad_pcb"
    pcb.write_text("".join(parts))
    return pcb


@pytest.mark.kicad
def test_silk_truncation_flag_fires_on_real_kicad_cli_output(tmp_path, monkeypatch):
    """Empirical, not just documented: build a board with 205 genuine
    silk-over-copper defects and run real kicad-cli DRC (no mock) to prove
    KiCad's engine actually caps the count at 199, and that PCB-SILK's
    truncation flag fires on that real, capped report - not just on a
    hand-typed JSON standing in for one."""
    import subprocess

    from kforge.gates import base
    from kforge.kicad import kicad_cli

    pcb = _write_silk_over_copper_board(tmp_path, n=205)
    out = tmp_path / "drc.json"
    subprocess.run(
        [
            kicad_cli(),
            "pcb",
            "drc",
            "--severity-all",
            "--format",
            "json",
            "-o",
            str(out),
            str(pcb),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    report = json.loads(out.read_text())
    silk_count = sum(1 for v in report["violations"] if v["type"] == "silk_over_copper")
    assert silk_count == 199, "KiCad's real cap moved - update DRC_ERROR_LIMIT"

    monkeypatch.setattr(base, "drc_json", lambda _pcb: report)
    r = PcbSilk().run(Context(repo=tmp_path, pcb=pcb))

    assert r.status == "fail"
    assert any(f.key == "truncated:silk_over_copper" for f in r.findings)


@pytest.mark.corpus
@pytest.mark.kicad
def test_corpus_t45_silk_runs(t45, tmp_path):
    r = PcbSilk().run(Context(repo=tmp_path, pcb=t45 / "EnlargerTimerv6.0.kicad_pcb"))
    assert r.status in ("pass", "fail")  # frozen corpus; just must complete
    assert "violation" in r.evidence or r.evidence
