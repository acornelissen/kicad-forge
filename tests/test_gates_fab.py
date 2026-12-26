import pytest

from kforge.facts import LandFact
from kforge.gates.base import Context
from kforge.gates.fab_land import FabLand
from kforge.gates.fab_layers import FabLayers
from kforge.gates.fab_rot import FabRot
from kforge.gates.fab_stackup import FabStackup
from tests.typing_helpers import must

PCB = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))
  (footprint "Package_TO_SOT_SMD:SOT-23-6" (layer "F.Cu") (at 10 10 0)
    (property "Reference" "U2") (property "Value" "TPS61165")
    (property "LCSC" "C58756") (property "MPN" "TPS61165DBVR")
    (pad "1" smd rect (at -1.3 -0.95) (size 0.6 0.7)))
  (footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu") (at 20 10 0)
    (property "Reference" "R1") (property "Value" "10k")
    (property "LCSC" "C99999")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9)))
  (footprint "Package_TO_SOT_SMD:SOT-23" (layer "F.Cu") (at 30 10 0)
    (property "Reference" "Q9") (property "Value" "MMBTMYSTERY")
    (property "LCSC" "C55555")
    (pad "1" smd rect (at -1 -0.95) (size 0.6 0.7))))
"""


def _pcb(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(PCB)
    return p


# U2 with the six pads of KiCad's SOT-23-6, where C58756's shipped fact
# was measured: a fact that records its pads holds only on those.
SOT23_6 = '(pad "1" smd roundrect (at -1.1375 -0.95) (size 1.325 0.6)) (pad "2" smd roundrect (at -1.1375 0) (size 1.325 0.6)) (pad "3" smd roundrect (at -1.1375 0.95) (size 1.325 0.6)) (pad "4" smd roundrect (at 1.1375 0.95) (size 1.325 0.6)) (pad "5" smd roundrect (at 1.1375 0) (size 1.325 0.6)) (pad "6" smd roundrect (at 1.1375 -0.95) (size 1.325 0.6))'


def test_rot_measured_and_nonpolar_pass_unmeasured_fails(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        PCB.replace('(pad "1" smd rect (at -1.3 -0.95) (size 0.6 0.7))', SOT23_6, 1)
    )
    r = FabRot().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "fail"
    keys = [f.key for f in r.findings]
    assert "Q9" in keys  # C55555: polarised package, unmeasured
    assert "U2" not in keys  # C58756: measured fact exists
    assert "R1" not in keys  # R_0603: non-polar prefix
    q9 = next(f for f in r.findings if f.key == "Q9")
    assert "kforge facts verify-rotation Q9 --record" in q9.detail


def _fact_on(repo, lcsc, footprint):
    d = repo / "kforge.facts" / "rotations"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{lcsc}.toml").write_text(
        f'lcsc = "{lcsc}"\nrotation = 90\nmeasured_by = "test"\n'
        f'residual_mm = 0.01\nverified_on = "2026-10-04"\n'
        f'footprint = "{footprint}"\norigin_dx_mm = 0.0\norigin_dy_mm = 0.0\n'
    )


def test_rot_fails_a_fact_measured_on_another_footprint(tmp_path):
    """dyad.ink 2026-10-03: Q1 moved to a new footprint kept its old fact.
    FAB-ROT passed and board fab refused it; the gate must refuse it too,
    and say how to re-measure."""
    _fact_on(tmp_path, "C55555", "Package_TO_SOT_SMD:SOT-323_SC-70")
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    q9 = next(f for f in r.findings if f.key == "Q9")
    assert "measured on Package_TO_SOT_SMD:SOT-323_SC-70" in q9.detail
    assert "kforge facts verify-rotation Q9" in q9.detail


def test_rot_fails_a_rotation_measured_on_another_footprint_origin_or_not(tmp_path):
    """A fact holds on the land it was measured on. C189624 measures 270 on
    KiCad's stock LGA-12 and 0 on a footprint made from EasyEDA's drawing, a
    quarter turn round: the angle does not carry to another land any more
    than the origin does."""
    d = tmp_path / "kforge.facts" / "rotations"
    d.mkdir(parents=True)
    (d / "C55555.toml").write_text(
        'lcsc = "C55555"\nrotation = 90\nmeasured_by = "test"\n'
        'residual_mm = 0.01\nverified_on = "2026-10-04"\n'
        'footprint = "Package_TO_SOT_SMD:SOT-323_SC-70"\n'
    )
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    q9 = next(f for f in r.findings if f.key == "Q9")
    assert "measured on Package_TO_SOT_SMD:SOT-323_SC-70" in q9.detail
    assert "kforge facts verify-rotation Q9" in q9.detail


def test_rot_fails_a_fact_that_does_not_say_which_footprint_it_measured(tmp_path):
    d = tmp_path / "kforge.facts" / "rotations"
    d.mkdir(parents=True)
    (d / "C55555.toml").write_text(
        'lcsc = "C55555"\nrotation = 90\nmeasured_by = "test"\n'
        'residual_mm = 0.01\nverified_on = "2026-10-04"\n'
        "origin_dx_mm = 0.0\norigin_dy_mm = 0.0\n"
    )
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    q9 = next(f for f in r.findings if f.key == "Q9")
    assert "does not say which footprint" in q9.detail
    assert "kforge facts verify-rotation Q9" in q9.detail


def _project_chip(tmp_path):
    """R1 on a project library's footprint that is named like a stock chip."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(PCB.replace("Resistor_SMD:R_0603", "mylib:R_0603"))
    return p


def test_rot_asks_a_chip_named_footprint_from_a_project_library_for_a_fact(tmp_path):
    """The chip exemption gives a part rotation 0 with no measurement, which
    is only true of KiCad's own chip footprints, all drawn the same way
    round. A project footprint can carry the same name with its pads top and
    bottom, and would be placed a quarter turn out with every gate green."""
    r = FabRot().run(Context(repo=tmp_path, pcb=_project_chip(tmp_path)))
    r1 = next(f for f in r.findings if f.key == "R1")
    assert "no measured rotation" in r1.detail
    assert "kforge facts verify-rotation R1" in r1.detail


def test_rot_does_not_trust_a_fact_without_a_footprint_on_a_project_chip(tmp_path):
    d = tmp_path / "kforge.facts" / "rotations"
    d.mkdir(parents=True)
    (d / "C99999.toml").write_text(
        'lcsc = "C99999"\nrotation = 0\nmeasured_by = "test"\n'
        'residual_mm = 0.01\nverified_on = "2026-10-04"\n'
    )
    r = FabRot().run(Context(repo=tmp_path, pcb=_project_chip(tmp_path)))
    assert "R1" in [f.key for f in r.findings]
    stock = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert "R1" not in [f.key for f in stock.findings]


def test_rot_passes_a_fact_measured_on_this_footprint(tmp_path):
    _fact_on(tmp_path, "C55555", "Package_TO_SOT_SMD:SOT-23")
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert "Q9" not in [f.key for f in r.findings]


def test_rot_fails_a_polarised_part_whose_fact_has_no_origin(tmp_path):
    """Board fab refuses a polarised part whose fact says
    where nothing sits; FAB-ROT passed it. A listed non-polar chip needs no
    origin, there or here."""
    d = tmp_path / "kforge.facts" / "rotations"
    d.mkdir(parents=True)
    for lcsc in ("C55555", "C99999"):
        (d / f"{lcsc}.toml").write_text(
            f'lcsc = "{lcsc}"\nrotation = 90\nmeasured_by = "test"\n'
            'residual_mm = 0.01\nverified_on = "2026-10-04"\n'
        )
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    by_ref = {f.key: f.detail for f in r.findings}
    assert "no measured origin" in by_ref["Q9"]
    assert "kforge facts verify-rotation Q9" in by_ref["Q9"]
    assert "R1" not in by_ref  # R_0603: a listed non-polar chip


def test_rot_passes_one_part_on_two_footprints_with_a_fact_for_each(tmp_path):
    """The ICARUS process coupon carries one LED on two lands. With one fact
    per LCSC number the second measurement overwrote the first, and the
    parts on the first land could never pass."""
    from kforge.facts import write_rotation_fact

    (tmp_path / "kforge.facts").mkdir()
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        PCB.replace(
            "))\n",
            ")\n"
            '  (footprint "Package_TO_SOT_SMD:SOT-23_Handsoldering" (layer "F.Cu")'
            " (at 40 10 0)\n"
            '    (property "Reference" "Q10") (property "Value" "MMBTMYSTERY")\n'
            '    (property "LCSC" "C55555")\n'
            '    (pad "1" smd rect (at -1 -0.95) (size 0.6 0.7))))\n',
        )
    )
    for footprint, rotation in (("SOT-23", 90), ("SOT-23_Handsoldering", 180)):
        write_rotation_fact(
            "C55555", rotation, "test", 0.01, f"Package_TO_SOT_SMD:{footprint}",
            origin=(0.0, 0.0), repo=tmp_path,
        )  # fmt: skip
    r = FabRot().run(Context(repo=tmp_path, pcb=pcb))
    keys = [f.key for f in r.findings]
    assert "Q9" not in keys and "Q10" not in keys


def _fact_with_pads(repo, pads):
    from kforge.facts import write_rotation_fact

    (repo / "kforge.facts").mkdir(exist_ok=True)
    write_rotation_fact(
        "C55555", 90, "test", 0.01, "Package_TO_SOT_SMD:SOT-23",
        origin=(0.0, 0.0), pads=pads, repo=repo,
    )  # fmt: skip


def test_rot_fails_a_fact_measured_on_a_footprint_drawn_differently(tmp_path):
    """Q9's one pad is at (-1, -0.95) in the board file, so (-1, 0.95) with
    y up. A fact whose footprint had it elsewhere was measured on another
    drawing that happens to share the name."""
    _fact_with_pads(tmp_path, (("1", -1.0, 0.95),))
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert "Q9" not in [f.key for f in r.findings]

    _fact_with_pads(tmp_path, (("1", 0.95, 1.0),))
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    q9 = next(f for f in r.findings if f.key == "Q9")
    assert "drawn differently" in q9.detail
    assert "kforge facts verify-rotation Q9 --record" in q9.detail


def test_rot_fact_holds_whatever_thermal_vias_a_board_adds(tmp_path):
    """Thermal vias are through-hole pads inside a larger pad with the same
    number. Boards add or drop them (IDEN45's T45 v6 has 12 fewer under
    the ESP32-S3's ground pad than KiCad's library), but the part lands on
    the same copper either way, so a fact recorded without them still
    holds. A through-hole pad that is not inside its namesake still counts."""
    ground = '(pad "2" smd rect (at 1 0) (size 1.2 1.2))'
    vias = (
        '(pad "2" thru_hole circle (at 0.7 0.3) (size 0.6 0.6) (drill 0.3))'
        '(pad "2" thru_hole circle (at 1.3 -0.3) (size 0.6 0.6) (drill 0.3))))'
    )
    q9 = '(pad "1" smd rect (at -1 -0.95) (size 0.6 0.7))))'
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB.replace(q9, q9[:-2] + ground + vias, 1))
    _fact_with_pads(tmp_path, (("1", -1.0, 0.95), ("2", 1.0, 0.0)))
    r = FabRot().run(Context(repo=tmp_path, pcb=pcb))
    assert "Q9" not in [f.key for f in r.findings]

    stray = '(pad "2" thru_hole circle (at 3 3) (size 0.6 0.6) (drill 0.3))))'
    pcb.write_text(PCB.replace(q9, q9[:-2] + ground + stray, 1))
    r = FabRot().run(Context(repo=tmp_path, pcb=pcb))
    assert "drawn differently" in next(f for f in r.findings if f.key == "Q9").detail


def test_rot_is_na_for_a_house_that_places_kicad_s_own_footprints(tmp_path):
    """Rotation facts correct KiCad's angle to EasyEDA's library, which only
    JLCPCB places from. At PCBWay an unmeasured part is not a finding."""
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "pcbway"\n')
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert r.status == "na"
    assert "PCBWay" in r.evidence and "EasyEDA" in r.evidence


def test_rot_still_runs_for_jlcpcb_flex(tmp_path):
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "jlcpcb-flex"\n')
    assert FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path))).status == "fail"


def test_layers_flags_bare_export(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "mise.toml").write_text(
        '[tasks.fab]\nrun = "kicad-cli pcb export gerbers -o out b.kicad_pcb"\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert "mise.toml" in r.findings[0].key


def test_layers_passes_explicit(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "mise.toml").write_text(
        '[tasks.fab]\nrun = "kicad-cli pcb export gerbers '
        '--layers F.Cu,B.Cu,Edge.Cuts -o out b.kicad_pcb"\n'
    )
    assert (
        FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")).status
        == "pass"
    )


def test_layers_export_cmd_passthrough(tmp_path):
    from kforge.gates.fab_layers import EXPORT_CMD_KEY

    _pcb(tmp_path)
    r = FabLayers().run(
        Context(
            repo=tmp_path,
            pcb=tmp_path / "b.kicad_pcb",
            extras={EXPORT_CMD_KEY: "kicad-cli pcb export gerbers -o out b.kicad_pcb"},
        )
    )
    assert r.status == "fail" and r.findings[0].key == "cmd"


def test_layers_na_when_nothing_found(tmp_path):
    _pcb(tmp_path)
    assert (
        FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")).status
        == "na"
    )


# The three below are ICARUS field report 03 (2026-08-23): the same correct
# coupon:fab command, written three ways, read three different ways.


def test_layers_passes_when_layers_sits_after_a_continuation(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "mise.toml").write_text(
        '[tasks.fab]\nrun = """\n'
        "kicad-cli pcb export gerbers \\\n"
        "  --layers F.Cu,In1.Cu,In2.Cu,B.Cu,Edge.Cuts \\\n"
        '  -o out b.kicad_pcb\n"""\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "pass", r.findings


def test_layers_sees_an_export_run_through_a_shell_variable(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "mise.toml").write_text(
        '[tasks.fab]\nrun = """\n'
        '"$KICAD_CLI" pcb export gerbers \\\n'
        "  --layers F.Cu,In1.Cu,In2.Cu,B.Cu,Edge.Cuts \\\n"
        '  -o out b.kicad_pcb\n"""\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "pass", r.findings


def test_layers_flags_a_bare_export_run_through_a_shell_variable(tmp_path):
    """The dangerous half: pinning the binary in a variable must not buy
    silence. Before this, the gate read NA whether --layers was there or not."""
    _pcb(tmp_path)
    (tmp_path / "mise.toml").write_text(
        '[tasks.fab]\nrun = "${KICAD_CLI} pcb export gerbers -o out b.kicad_pcb"\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert "mise.toml" in r.findings[0].key


def test_layers_flags_an_export_it_cannot_parse_rather_than_going_na(tmp_path):
    """'I could not find your export' and 'you have no export' are different
    states; only the second one is honestly NA. A wrapper binary kforge has
    never heard of is the first one."""
    _pcb(tmp_path)
    (tmp_path / "mise.toml").write_text(
        '[tasks.fab]\nrun = "uvx --from kicad-tools kc pcb export gerbers '
        '--layers F.Cu -o out b.kicad_pcb"\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert "mise.toml" in r.findings[0].key
    assert "--layers" in r.findings[0].detail or "could not" in r.findings[0].detail


def test_layers_reads_a_binary_from_a_command_substitution(tmp_path):
    """`$(command -v kicad-cli)` is a binary in the command position, so its
    --layers can be checked - which beats declaring it unreadable."""
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        "$(command -v kicad-cli) pcb export gerbers -o out b.kicad_pcb\n"
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert "no --layers" in r.findings[0].detail


def test_layers_ignores_a_command_that_only_prints_or_searches(tmp_path):
    """A variable is a binary where a command stands and an argument
    everywhere else. `echo $MSG pcb export gerbers` runs no export."""
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        'echo "$MSG pcb export gerbers"\n'
        'grep -n "kicad-cli pcb export gerbers" docs/fab.md\n'
        "kicad-cli pcb export gerbers --layers F.Cu,B.Cu -o out b.kicad_pcb\n"
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "pass", [f.detail for f in r.findings]


def test_layers_does_not_call_a_drill_export_a_gerbers_export(tmp_path):
    """`--output "$out/gerbers"` is an ordinary fab output directory. Reading
    the subcommand off the word "gerbers" anywhere on the line failed the
    Enlarger repo over a correct drill export, and called it a gerbers one."""
    _pcb(tmp_path)
    (tmp_path / "mise.toml").write_text(
        '[tasks.fab]\nrun = """\n'
        '"$KICAD_CLI" pcb export gerbers --layers F.Cu,B.Cu -o "$out/gerbers" b.kicad_pcb\n'
        '"$KICAD_CLI" pcb export drill --output "$out/gerbers" --format excellon b.kicad_pcb\n'
        '"""\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "pass", [f.detail for f in r.findings]


def test_layers_ignores_a_comment_that_merely_mentions_the_command(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        "#!/bin/sh\n"
        "# This wraps `kicad-cli pcb export gerbers`. See docs/fab.md.\n"
        "kicad-cli pcb export gerbers --layers F.Cu,B.Cu -o out b.kicad_pcb\n"
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "pass", [f.detail for f in r.findings]


def test_layers_comment_ending_in_a_backslash_lends_nothing_to_the_line_below(tmp_path):
    """The mirror of the continuation fix: a comment must not fold into the
    command under it and vouch for a flag that command does not carry."""
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        "#!/bin/sh\n"
        "# see docs/fab.md: --layers is mandatory, never omit it \\\n"
        "kicad-cli pcb export gerbers -o out b.kicad_pcb\n"
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert r.findings[0].key == "export.sh:3"


def test_layers_a_layered_export_does_not_vouch_for_one_beside_it(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        "kicad-cli pcb export gerbers -o out b.kicad_pcb ; "
        "kicad-cli pcb export gerbers --layers F.Cu -o out2 b.kicad_pcb\n"
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert len(r.findings) == 1
    assert "-o out b.kicad_pcb" in r.findings[0].detail


def test_layers_an_escaped_backslash_is_not_a_continuation(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        'printf "a\\\\"\nkicad-cli pcb export gerbers -o out b.kicad_pcb\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert r.findings[0].key == "export.sh:2"


def test_layers_ignores_the_words_carried_as_an_argument(tmp_path):
    """Quoted text is data the command was handed, not a command. Nothing
    here runs an export, so nothing here is one."""
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        'notify --msg "kicad-cli pcb export gerbers"\n'
        'kforge gate --stage fab --export-cmd "kicad-cli pcb export gerbers -o out"\n'
        "kicad-cli pcb export gerbers --layers F.Cu,B.Cu -o out b.kicad_pcb\n"
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "pass", [f.detail for f in r.findings]


def test_layers_sees_an_export_whose_command_opens_and_closes_with_a_quote(tmp_path):
    """The Enlarger repo's real fab task, in shape: a quoted binary at the
    front and a quoted argument at the end. Treating that outer pair as
    wrapping the whole command shifts every quote inside it onto the wrong
    neighbour, and a quote-aware read then swallows the export whole - which
    is a silent NA on a real gerbers plot, the worst outcome this gate has."""
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        '"$KICAD_CLI" pcb export gerbers --output "$out/gerbers" '
        '--no-protel-ext "$pcb"\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert "no --layers" in r.findings[0].detail


def test_layers_reads_a_binary_named_by_its_full_path(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "export.sh").write_text(
        "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli "
        "pcb export gerbers -o out b.kicad_pcb\n"
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert "no --layers" in r.findings[0].detail


def test_layers_line_number_points_at_the_start_of_the_invocation(tmp_path):
    _pcb(tmp_path)
    (tmp_path / "mise.toml").write_text(
        '[tasks.fab]\nrun = """\n'
        "kicad-cli pcb export gerbers \\\n"
        '  -o out b.kicad_pcb\n"""\n'
    )
    r = FabLayers().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert r.status == "fail"
    assert r.findings[0].key == "mise.toml:3"


def test_land_na_without_facts(tmp_path, monkeypatch):
    import kforge.gates.fab_land as mod

    monkeypatch.setattr(mod, "load_lands", lambda repo=None: {})
    assert FabLand().run(Context(repo=tmp_path, pcb=_pcb(tmp_path))).status == "na"


def test_stackup_missing_block_fails(tmp_path):
    r = FabStackup().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert r.status == "fail"
    assert r.findings[0].key == "copper_finish"


def test_stackup_declared_none_fails(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (setup (stackup (copper_finish "None"))))\n'
    )
    r = FabStackup().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "fail"


def test_stackup_declared_finish_passes(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (setup (stackup (copper_finish "ENIG"))))\n'
    )
    r = FabStackup().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "pass"


def _finished_pcb(tmp_path, layers_sexpr, thickness_mm):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        f"(kicad_pcb (version 20241229)\n"
        f"  (general (thickness {thickness_mm}))\n"
        f"  (layers {layers_sexpr})\n"
        '  (setup (stackup (copper_finish "ENIG"))))\n'
    )
    return p


def test_stackup_no_expectation_declared_skips_layer_and_thickness_checks(tmp_path):
    p = _finished_pcb(tmp_path, '(0 "F.Cu" signal) (2 "B.Cu" signal)', 1.6)
    r = FabStackup().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "pass"


def test_stackup_declared_layer_count_matches_passes(tmp_path):
    (tmp_path / "kforge.toml").write_text("[board.stackup]\nlayers = 2\n")
    p = _finished_pcb(tmp_path, '(0 "F.Cu" signal) (2 "B.Cu" signal)', 1.6)
    r = FabStackup().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "pass"


def test_stackup_declared_layer_count_mismatch_fails(tmp_path):
    (tmp_path / "kforge.toml").write_text("[board.stackup]\nlayers = 4\n")
    p = _finished_pcb(tmp_path, '(0 "F.Cu" signal) (2 "B.Cu" signal)', 1.6)
    r = FabStackup().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "fail"
    assert any(f.key == "layers" for f in r.findings)


def test_stackup_declared_thickness_matches_within_tolerance(tmp_path):
    (tmp_path / "kforge.toml").write_text("[board.stackup]\nthickness_mm = 1.6\n")
    p = _finished_pcb(tmp_path, '(0 "F.Cu" signal)', 1.602)
    r = FabStackup().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "pass"


def test_stackup_declared_thickness_mismatch_fails(tmp_path):
    (tmp_path / "kforge.toml").write_text("[board.stackup]\nthickness_mm = 0.8\n")
    p = _finished_pcb(tmp_path, '(0 "F.Cu" signal)', 1.6)
    r = FabStackup().run(Context(repo=tmp_path, pcb=p))
    assert r.status == "fail"
    assert any(f.key == "thickness" for f in r.findings)


def test_land_mismatch_found(tmp_path, monkeypatch):
    import kforge.gates.fab_land as mod

    fact = LandFact(
        mpn="TPS61165DBVR",
        footprint="SOT-23-6",
        pad_count=1,
        pads=((-1.3, -0.95, 0.9, 0.7),),  # sx differs: 0.9 vs 0.6
        source="datasheet rev C fig 8",
        verified_on="2026-08-14",
    )
    monkeypatch.setattr(
        mod, "load_lands", lambda repo=None: {("TPS61165DBVR", "SOT-23-6"): fact}
    )
    r = FabLand().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert r.status == "fail" and r.findings[0].key == "U2"


def test_land_fact_matches_an_mpn_written_in_another_case(tmp_path, monkeypatch):
    """Catalogues do not agree on an MPN's case (LCSC has Micro Crystal's
    32.768kHz and 32.768KHZ), so a board's MPN in another case than its
    fact's must still find it, not be counted as having no fact."""
    import kforge.gates.fab_land as mod

    fact = LandFact(
        mpn="tps61165dbvr",
        footprint="SOT-23-6",
        pad_count=1,
        pads=((-1.3, -0.95, 0.9, 0.7),),  # sx differs: 0.9 vs 0.6
        source="datasheet rev C fig 8",
        verified_on="2026-08-14",
    )
    monkeypatch.setattr(
        mod, "load_lands", lambda repo=None: {("tps61165dbvr", "SOT-23-6"): fact}
    )
    r = FabLand().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert r.status == "fail" and r.findings[0].key == "U2"


def test_a_land_key_ignores_punctuation_in_the_mpn():
    from kforge.facts import land_key

    assert land_key("104031-0811", "SD") == land_key("1040310811", "SD")
    assert land_key("FH34SRJ-6S-0.5SH(50)", "F") == land_key("fh34srj6s05sh50", "F")
    assert land_key("A1", "F") != land_key("A1", "G")


def test_land_check_needs_an_mpn_on_the_part(tmp_path, monkeypatch):
    """Land facts come from datasheets, so a part that never says which
    manufacturer part it is cannot be checked against one. Silently passing
    such a part would read as "measured and correct"."""
    import kforge.gates.fab_land as mod

    fact = LandFact(
        mpn="TPS61165DBVR",
        footprint="SOT-23-6",
        pad_count=1,
        pads=((-1.3, -0.95, 0.6, 0.7),),
        source="datasheet rev C fig 8",
        verified_on="2026-08-14",
    )
    monkeypatch.setattr(
        mod, "load_lands", lambda repo=None: {("TPS61165DBVR", "SOT-23-6"): fact}
    )
    pcb = tmp_path / "no_mpn.kicad_pcb"
    pcb.write_text(PCB.replace(' (property "MPN" "TPS61165DBVR")', ""))
    r = FabLand().run(Context(repo=tmp_path, pcb=pcb))
    # Nothing was compared, and that is n/a, not a pass:
    # "PASS 0 part(s) checked" read as measured and correct.
    assert r.status == "na"
    assert "carry no MPN" in r.evidence


def test_land_gate_reports_what_it_skipped_and_why(tmp_path, monkeypatch):
    """ "3 part(s) checked" on a board of 1375 is not a result, it's a riddle:
    the reader cannot tell a thin facts store from parts that carry no MPN to
    key one on. FAB-ROT names every part it couldn't measure; this now at
    least counts them."""
    import kforge.gates.fab_land as mod

    fact = LandFact(
        mpn="TPS61165DBVR",
        footprint="SOT-23-6",
        pad_count=1,
        pads=((-1.3, -0.95, 0.6, 0.7),),
        source="datasheet rev C fig 8",
        verified_on="2026-08-14",
    )
    monkeypatch.setattr(
        mod, "load_lands", lambda repo=None: {("TPS61165DBVR", "SOT-23-6"): fact}
    )
    r = FabLand().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    # U2 has the MPN and the fact; R1 and Q9 carry LCSC numbers but no MPN.
    assert "1 part(s) checked" in r.evidence
    assert "carry no MPN" in r.evidence


def test_land_tolerance_scales_with_the_pad(tmp_path, monkeypatch):
    """A flat 50um tolerance was 83% of the difference between the ICARUS
    coupon's two lands (60um in pad width), so the board could not tell them
    apart. On a 0.24mm pad the tolerance is now 24um."""
    from kforge.gates.fab_land import _mismatch

    datasheet = ((-0.17, 0.0, 0.24, 0.28),)
    # Tolerance on a 0.24mm pad is 24um: 30um out is a finding, 20um is not.
    assert _mismatch(((-0.17, 0.0, 0.27, 0.28),), datasheet) is not None
    assert _mismatch(((-0.17, 0.0, 0.26, 0.28),), datasheet) is None

    # A big pad keeps the absolute cap: 10% of 3mm would be a 300um tolerance.
    big = ((0.0, 0.0, 3.0, 1.0),)
    assert _mismatch(((0.0, 0.0, 3.04, 1.0),), big) is None  # 40um, under the cap
    assert _mismatch(((0.0, 0.0, 3.2, 1.0),), big) is not None  # 200um


def test_land_comparison_is_reproducible_at_the_boundary(tmp_path):
    """0.40 - 0.35 is 0.050000000000000044 in binary floating point, so a
    comparison at exactly the tolerance flipped on which decimal literals were
    typed. Integer nanometres make the boundary the documented one."""
    from kforge.gates.fab_land import _mismatch

    # A 1mm pad scales to 100um, so the 50um cap governs: 50um out is within
    # it, 51um is not, and neither answer depends on float representation.
    expected = ((0.0, 0.0, 1.0, 1.0),)
    assert _mismatch(((0.0, 0.0, 1.0, 1.05),), expected) is None
    assert _mismatch(((0.0, 0.0, 1.0, 1.051),), expected) is not None


def test_rot_guidance_warns_about_back_side_parts(tmp_path, monkeypatch):
    """A back-side part's pads are stored mirrored, and a pipeline that
    doesn't un-mirror them reports a flat large residual at all four angles.
    ICARUS read that as "wrong part?" on a QFN that was correct to 4.9um, so
    the gate that sends people to measure should say so.

    The store is emptied for the duration: this test is about what the gate
    SAYS to someone measuring a back-side part, and it must not start or stop
    saying it because a real rotation fact for one of these LCSC numbers
    landed in the shipped store."""
    from kforge import facts
    from kforge.gates.base import Context
    from kforge.gates.fab_rot import FabRot
    from kforge.model import Design, Land, Part

    monkeypatch.setattr(facts, "load_rotations", lambda repo=None: {})

    land = Land(number="1", x_mm=0, y_mm=0, size_x_mm=1, size_y_mm=1, shape="rect")
    design = Design(
        source=tmp_path / "b.kicad_pcb",
        kind="pcb",
        parts={
            "U1": Part(ref="U1", lcsc="C2940604", side="B", in_bom=True, lands=(land,)),
            "U2": Part(ref="U2", lcsc="C2940605", side="F", in_bom=True, lands=(land,)),
        },
    )
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    ctx = Context(repo=tmp_path, pcb=design.source)
    ctx._pcb_design = design

    by_ref = {f.key: f.detail for f in FabRot().run(ctx).findings}
    assert "mirrored" in by_ref["U1"]
    assert "mirrored" not in by_ref["U2"]


def _turned_pad_board(tmp_path, fp_rot, pad_rot):
    """The SOT-23-6 of PCB, its one pad drawn 0.7 x 0.6 instead of 0.6 x
    0.7. A board file stores a pad's angle with its footprint's added."""
    pcb = tmp_path / f"turned_{fp_rot}_{pad_rot}.kicad_pcb"
    pcb.write_text(
        PCB.replace("(at 10 10 0)", f"(at 10 10 {fp_rot})").replace(
            '(pad "1" smd rect (at -1.3 -0.95) (size 0.6 0.7))',
            f'(pad "1" smd rect (at -1.3 -0.95 {pad_rot}) (size 0.7 0.6))',
        )
    )
    return pcb


def _sot_fact(monkeypatch):
    import kforge.gates.fab_land as mod

    fact = LandFact(
        mpn="TPS61165DBVR",
        footprint="SOT-23-6",
        pad_count=1,
        pads=((-1.3, -0.95, 0.6, 0.7),),
        source="datasheet rev C fig 8",
        verified_on="2026-08-14",
    )
    monkeypatch.setattr(
        mod, "load_lands", lambda repo=None: {("TPS61165DBVR", "SOT-23-6"): fact}
    )


@pytest.mark.parametrize("fp_rot,pad_rot", [(0, 90), (90, 180), (-90, 0), (180, 270)])
def test_land_pad_drawn_sideways_and_turned_is_the_same_copper(
    tmp_path, monkeypatch, fp_rot, pad_rot
):
    """A footprint drew its 0.3 x 0.8 contacts as 0.8 x 0.3 turned 90
    degrees, identical copper, and FAB-LAND failed it. The pad's own turn
    is its stored angle less its footprint's."""
    _sot_fact(monkeypatch)
    r = FabLand().run(
        Context(repo=tmp_path, pcb=_turned_pad_board(tmp_path, fp_rot, pad_rot))
    )
    assert r.status == "pass", r.findings


def test_land_ignores_paste_only_aperture_pads(tmp_path, monkeypatch):
    """A paste aperture drawn as its own unnumbered pad on F.Paste is no
    copper: TI's square stencil openings on a DSBGA's round pads doubled its
    pad count and failed FAB-LAND (dyad.ink Rev B, 2026-12-14)."""
    _sot_fact(monkeypatch)
    pcb = tmp_path / "aperture.kicad_pcb"
    pcb.write_text(
        PCB.replace(
            '(pad "1" smd rect (at -1.3 -0.95) (size 0.6 0.7))',
            '(pad "1" smd rect (at -1.3 -0.95) (size 0.6 0.7))'
            ' (pad "" smd roundrect (at -1.3 -0.95) (size 0.5 0.6) (layers "F.Paste")'
            " (roundrect_rratio 0.2))",
        )
    )
    r = FabLand().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "pass", r.findings


def test_land_pad_turned_on_the_board_with_its_footprint_still_mismatches(
    tmp_path, monkeypatch
):
    """Turning the whole footprint turns nothing in its own frame: a
    0.7 x 0.6 pad on a footprint at 90 is still 0.7 x 0.6 against the fact."""
    _sot_fact(monkeypatch)
    r = FabLand().run(Context(repo=tmp_path, pcb=_turned_pad_board(tmp_path, 90, 90)))
    assert r.status == "fail"


def test_land_pad_at_an_oblique_angle_is_reported_not_guessed(tmp_path, monkeypatch):
    _sot_fact(monkeypatch)
    r = FabLand().run(Context(repo=tmp_path, pcb=_turned_pad_board(tmp_path, 0, 45)))
    (f,) = r.findings
    assert f.key == "U2" and "45" in f.detail


# --- the layer flag in either spelling, and with a value


def _layers_result(tmp_path, command):
    from kforge.gates.fab_layers import EXPORT_CMD_KEY

    _pcb(tmp_path)
    ctx = Context(
        repo=tmp_path, pcb=tmp_path / "b.kicad_pcb", extras={EXPORT_CMD_KEY: command}
    )
    return FabLayers().run(ctx)


def test_layers_accepts_the_short_flag(tmp_path):
    """-l is kicad-cli's own short form of --layers; the gate failed it."""
    cmd = "kicad-cli pcb export gerbers -l F.Cu,B.Cu,Edge.Cuts -o out b.kicad_pcb"
    assert _layers_result(tmp_path, cmd).status == "pass"


@pytest.mark.parametrize("empty", ['--layers ""', "--layers ''", "-l ''", "--layers="])
def test_layers_refuses_a_flag_with_no_layers_named(tmp_path, empty):
    """An empty value means every enabled layer, which is the very export
    the gate exists to stop."""
    cmd = f"kicad-cli pcb export gerbers {empty} -o out b.kicad_pcb"
    r = _layers_result(tmp_path, cmd)
    assert r.status == "fail" and "no layers named" in r.findings[0].detail


def test_layers_is_not_fooled_by_the_word_in_a_path(tmp_path):
    cmd = "kicad-cli pcb export gerbers -o out/--layers b.kicad_pcb"
    assert _layers_result(tmp_path, cmd).status == "fail"


def test_layers_accepts_the_equals_form(tmp_path):
    cmd = "kicad-cli pcb export gerbers --layers=F.Cu,B.Cu -o out b.kicad_pcb"
    assert _layers_result(tmp_path, cmd).status == "pass"


# --- a footprint is the same land whichever library it is filed in
#


def test_rot_takes_a_fact_whose_footprint_names_no_library(tmp_path):
    """A repo's own library has a name of its own choosing in front of the
    footprint, and a shipped fact must not carry it. The fact names the
    footprint alone, and it is the same land under any library."""
    on_board = next(
        p.footprint
        for p in Context(repo=tmp_path, pcb=_pcb(tmp_path)).load_pcb().parts.values()
        if p.ref == "Q9"
    )
    bare = must(on_board).split(":")[-1]
    _fact_on(tmp_path, "C55555", bare)
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert "Q9" not in [f.key for f in r.findings]
    _fact_on(tmp_path, "C55555", f"someones_project:{bare}")
    r = FabRot().run(Context(repo=tmp_path, pcb=_pcb(tmp_path)))
    assert "Q9" not in [f.key for f in r.findings]


# --- FAB-STACKUP against the house's layup


def _layup_pcb(
    tmp_path, dielectrics, toml='fab = "jlcpcb"\nlayers = 4\n', layup="JLC04161H-7628"
):
    """A 4-layer board whose stackup holds the given dielectric layers, one
    between each pair of copper layers, each as KiCad writes it."""
    copper = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    body = ""
    for i, name in enumerate(copper):
        body += f'(layer "{name}" (type "copper") (thickness 0.035))'
        if i < 3:
            body += dielectrics[i]
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        "(kicad_pcb (version 20241229) (general (thickness 1.6))\n"
        '  (layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal))\n'
        f'  (setup (stackup (layer "F.Mask" (type "Top Solder Mask") (thickness 0.01)) {body}'
        ' (copper_finish "ENIG"))))\n'
    )
    (tmp_path / "kforge.toml").write_text(
        f"[board]\n{toml}\n[board.stackup]\n"
        + (f'layup = "{layup}"\n' if layup else "")
    )
    return p


def _d(n, kind, mm, er=None, extra=""):
    er_text = f" (epsilon_r {er})" if er is not None else ""
    return f'(layer "dielectric {n}" (type "{kind}") (thickness {mm}){er_text}{extra})'


JLC7628 = [
    _d(1, "prepreg", 0.2104, 4.4),
    _d(2, "core", 1.065, 4.6),
    _d(3, "prepreg", 0.2104, 4.4),
]


def _stackup(tmp_path, *args, **kw):
    return FabStackup().run(
        Context(repo=tmp_path, pcb=_layup_pcb(tmp_path, *args, **kw))
    )


def test_layup_passes_a_board_built_as_the_house_builds_it(tmp_path):
    r = _stackup(tmp_path, JLC7628)
    assert r.status == "pass", r.findings
    assert "JLC04161H-7628" in r.evidence


def test_layup_fails_kicads_default_er_and_a_core_of_the_wrong_thickness(tmp_path):
    """KiCad's 4.5 everywhere, as MRBP has it, and a 1.0 mm core. MRBP's
    own 1.0588 mm core is within 0.01 mm of 1.065, and passes."""
    r = _stackup(
        tmp_path,
        [
            _d(1, "prepreg", 0.2104, 4.5),
            _d(2, "core", 1.0, 4.5),
            _d(3, "prepreg", 0.2104, 4.5),
        ],
    )
    keys = {f.key: f.detail for f in r.findings}
    assert set(keys) == {"layup:gap1", "layup:gap2", "layup:gap3"}
    assert "Er is 4.50, JLC04161H-7628 has 4.40" in keys["layup:gap1"]
    assert "1.0000 mm thick, JLC04161H-7628 has 1.0650" in keys["layup:gap2"]


def test_layup_fails_a_core_where_the_house_lays_prepreg(tmp_path):
    r = _stackup(tmp_path, [_d(1, "core", 0.2104, 4.4), *JLC7628[1:]])
    assert [f.key for f in r.findings] == ["layup:gap1"]
    assert "it is core, JLC04161H-7628 has prepreg" in r.findings[0].detail


def test_layup_weighs_sublayers_by_thickness(tmp_path):
    """Two plies in one dielectric, KiCad's addsublayer: their thicknesses
    add and their Er is weighted. 0.1 at 4.2 and 0.1104 at 4.58 is 4.40."""
    split = _d(
        1, "prepreg", 0.1, 4.2, " addsublayer (thickness 0.1104) (epsilon_r 4.58)"
    )
    assert _stackup(tmp_path, [split, *JLC7628[1:]]).status == "pass"


def test_layup_fails_a_gap_with_no_er(tmp_path):
    r = _stackup(tmp_path, [_d(1, "prepreg", 0.2104), *JLC7628[1:]])
    assert "gives no Er" in r.findings[0].detail


def test_layup_fails_a_build_kforge_holds_no_fact_for(tmp_path):
    r = _stackup(tmp_path, JLC7628, layup="JLC04161H-9999")
    (f,) = r.findings
    assert f.key == "layup" and "JLC04161H-7628" in f.detail


def test_layup_fails_a_layup_with_no_fab_house(tmp_path):
    r = _stackup(tmp_path, JLC7628, toml="layers = 4\n")
    assert [f.key for f in r.findings] == ["layup"]


def test_layup_fails_a_board_with_another_count_of_gaps(tmp_path):
    r = _stackup(tmp_path, JLC7628, layup="JLC06081H-2116")
    assert "5 dielectric gap(s)" in r.findings[0].detail


def test_no_layup_key_checks_no_layup(tmp_path):
    r = _stackup(tmp_path, [_d(1, "prepreg", 0.3, 4.5), *JLC7628[1:]], layup=None)
    assert r.status == "pass"


def test_every_layup_fact_adds_up_to_its_named_thickness():
    """JLC04161H is 1.6 mm, JLC04081H and JLC06081H 0.8 mm: the plies plus
    JLCPCB's copper (35 um outer, 15.2 um inner) come within 0.05 mm."""
    from kforge.facts import load_fab_profile

    for lay in load_fab_profile("jlcpcb").layups:
        layers = int(lay.name[3:5])
        named = int(lay.name[5:8]) / 100
        copper = 2 * 0.035 + (layers - 2) * 0.0152
        total = sum(p.mm for gap in lay.gaps for p in gap) + copper
        assert len(lay.gaps) == layers - 1, lay.name
        assert abs(total - named) < 0.05, (lay.name, total)
