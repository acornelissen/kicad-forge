"""A board repo must be able to record a measured fact without forking kforge.

The shipped store is what kforge knows; the overlay is what this board's owner
measured. Local wins, because a measurement made against the board in hand is
the more specific evidence - but never silently, because silent shadowing is
how a bad local measurement survives.
"""

import pytest

from kforge import ForgeError, facts
from kforge.facts import (
    LandFact,
    RotationFact,
    fact_conflicts,
    load_lands,
    load_rotations,
    overlay_root,
)
from tests.typing_helpers import must

SHIPPED_ROT = """lcsc = "C205990"
rotation = 270
measured_by = "derive_cpl_rotations.py"
residual_mm = 0.012
verified_on = "2026-08-14"
"""


def _shipped(tmp_path, monkeypatch, rot_toml=SHIPPED_ROT):
    root = tmp_path / "shipped"
    (root / "rotations").mkdir(parents=True)
    (root / "lands").mkdir()
    (root / "rotations" / "C205990.toml").write_text(rot_toml)
    (root / "rotations" / "nonpolar.toml").write_text(
        'libraries = ["Resistor_SMD"]\nprefixes = ["R_"]\n'
    )
    monkeypatch.setattr(facts, "_root", lambda: root)
    return root


def _overlay(repo, name, body):
    d = repo / "kforge.facts" / "rotations"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(body)
    return repo


def test_no_overlay_is_the_common_case(tmp_path, monkeypatch):
    _shipped(tmp_path, monkeypatch)
    repo = tmp_path / "board"
    repo.mkdir()
    assert overlay_root(repo) is None
    assert load_rotations(repo)["C205990"].rotation == 270
    assert fact_conflicts(repo) == ()


def test_overlay_adds_a_fact_forge_has_never_seen(tmp_path, monkeypatch):
    _shipped(tmp_path, monkeypatch)
    repo = _overlay(
        tmp_path / "board",
        "C999999.toml",
        'lcsc = "C999999"\nrotation = 90\nmeasured_by = "me"\n'
        'residual_mm = 0.01\nverified_on = "2026-08-20"\n',
    )
    rots = load_rotations(repo)
    assert rots["C999999"].rotation == 90
    assert rots["C205990"].rotation == 270  # shipped still there
    assert fact_conflicts(repo) == ()  # nothing to disagree with


def test_local_measurement_wins_and_the_conflict_is_reported(tmp_path, monkeypatch):
    """The board in hand is the more specific evidence. Shadowing it silently
    is what lets a bad local measurement survive."""
    _shipped(tmp_path, monkeypatch)
    repo = _overlay(
        tmp_path / "board",
        "C205990.toml",
        'lcsc = "C205990"\nrotation = 90\nmeasured_by = "measured here"\n'
        'residual_mm = 0.02\nverified_on = "2026-08-20"\n',
    )
    assert load_rotations(repo)["C205990"].rotation == 90

    (conflict,) = fact_conflicts(repo)
    assert conflict.key == "C205990"
    assert conflict.kind == "rotation"
    assert not conflict.redundant
    assert "270" in conflict.detail and "90" in conflict.detail


def test_a_local_fact_that_agrees_is_flagged_redundant(tmp_path, monkeypatch):
    """Every repo keeping a private copy of the same global truth is the
    failure mode the shipped store exists to prevent. Say so, so it gets
    promoted upstream instead."""
    _shipped(tmp_path, monkeypatch)
    repo = _overlay(
        tmp_path / "board",
        "C205990.toml",
        'lcsc = "C205990"\nrotation = 270\nmeasured_by = "measured here"\n'
        'residual_mm = 0.03\nverified_on = "2026-08-20"\n',
    )
    (conflict,) = fact_conflicts(repo)
    assert conflict.redundant
    assert "agrees" in conflict.detail


def test_overlay_facts_need_provenance_too(tmp_path, monkeypatch):
    """A local fact is still a fact. Skipping the provenance check for the
    overlay would make the easy path the unprovenanced one."""
    _shipped(tmp_path, monkeypatch)
    repo = _overlay(tmp_path / "board", "C7.toml", 'lcsc = "C7"\nrotation = 90\n')
    with pytest.raises(ForgeError, match="provenance"):
        load_rotations(repo)


def test_land_facts_overlay_the_same_way(tmp_path, monkeypatch):
    root = _shipped(tmp_path, monkeypatch)
    (root / "lands" / "XL__LED-ipc.toml").write_text(
        'mpn = "XL"\nfootprint = "LED-ipc"\npad_count = 1\n'
        'pads = [[0.0, 0.0, 0.24, 0.28]]\nsource = "datasheet"\n'
        'verified_on = "2026-08-20"\n'
    )
    repo = tmp_path / "board"
    d = repo / "kforge.facts" / "lands"
    d.mkdir(parents=True)
    (d / "XL__LED-ipc.toml").write_text(
        'mpn = "XL"\nfootprint = "LED-ipc"\npad_count = 1\n'
        'pads = [[0.0, 0.0, 0.30, 0.35]]\nsource = "measured here"\n'
        'verified_on = "2026-08-20"\n'
    )
    lands = load_lands(repo)
    assert lands[("XL", "LED-ipc")].pads[0][2] == 0.30
    (conflict,) = fact_conflicts(repo)
    assert conflict.kind == "land" and not conflict.redundant


_LAND = (
    'mpn = "{mpn}"\nfootprint = "LED-ipc"\npad_count = 1\n'
    'pads = [[0.0, 0.0, {sx}, 0.28]]\nsource = "{source}"\n'
    'verified_on = "2026-08-20"\n'
)


def test_two_land_facts_whose_mpns_differ_only_in_case_are_refused(
    tmp_path, monkeypatch
):
    """A board's MPN is matched without case, so two facts for one MPN in
    two cases on one footprint would each claim the part: nothing says
    which is right."""
    root = _shipped(tmp_path, monkeypatch)
    (root / "lands" / "a.toml").write_text(
        _LAND.format(mpn="XL-A", sx=0.24, source="p1")
    )
    (root / "lands" / "b.toml").write_text(
        _LAND.format(mpn="xl-a", sx=0.3, source="p2")
    )
    with pytest.raises(ForgeError, match="two land facts for XL-A on LED-ipc"):
        load_lands(None)


def test_two_land_facts_whose_mpns_differ_only_in_punctuation_are_refused(
    tmp_path, monkeypatch
):
    root = _shipped(tmp_path, monkeypatch)
    (root / "lands" / "a.toml").write_text(
        _LAND.format(mpn="XL-A", sx=0.24, source="p1")
    )
    (root / "lands" / "b.toml").write_text(
        _LAND.format(mpn="XL A", sx=0.3, source="p2")
    )
    with pytest.raises(ForgeError, match="two land facts for XL-A on LED-ipc"):
        load_lands(None)


def test_a_repo_land_fact_replaces_the_shipped_one_in_another_case(
    tmp_path, monkeypatch
):
    root = _shipped(tmp_path, monkeypatch)
    (root / "lands" / "a.toml").write_text(
        _LAND.format(mpn="XL-A", sx=0.24, source="p1")
    )
    repo = tmp_path / "board"
    d = repo / "kforge.facts" / "lands"
    d.mkdir(parents=True)
    (d / "a.toml").write_text(_LAND.format(mpn="xl-a", sx=0.3, source="here"))
    lands = load_lands(repo)
    assert list(lands) == [("xl-a", "LED-ipc")]
    (conflict,) = fact_conflicts(repo)
    assert conflict.kind == "land" and not conflict.redundant


def test_conflicts_are_stable_and_sorted(tmp_path, monkeypatch):
    _shipped(tmp_path, monkeypatch)
    repo = tmp_path / "board"
    for lcsc, rot in (("C205990", 90), ("C3", 90)):
        _overlay(
            repo,
            f"{lcsc}.toml",
            f'lcsc = "{lcsc}"\nrotation = {rot}\nmeasured_by = "me"\n'
            'residual_mm = 0.01\nverified_on = "2026-08-20"\n',
        )
    assert [c.key for c in fact_conflicts(repo)] == ["C205990"]


def test_fact_types_round_trip_through_the_overlay(tmp_path, monkeypatch):
    _shipped(tmp_path, monkeypatch)
    repo = tmp_path / "board"
    (repo / "kforge.facts" / "rotations").mkdir(parents=True)
    facts.write_rotation_fact(
        lcsc="C42",
        rotation=180,
        measured_by="verify-rotation",
        residual_mm=0.004,
        footprint="lib:SOT-23-6",
        verified_on="2026-08-20",
        repo=repo,
    )
    assert (repo / "kforge.facts" / "rotations" / "C42__SOT-23-6.toml").is_file()
    assert load_rotations(repo)["C42"].rotation == 180
    assert "C42" not in load_rotations(None)  # shipped store untouched


def test_types_are_unchanged_by_where_a_fact_came_from(tmp_path, monkeypatch):
    _shipped(tmp_path, monkeypatch)
    repo = _overlay(
        tmp_path / "board",
        "C1.toml",
        'lcsc = "C1"\nrotation = 90\nmeasured_by = "me"\n'
        'residual_mm = 0.01\nverified_on = "2026-08-20"\n',
    )
    assert isinstance(load_rotations(repo)["C1"], RotationFact)
    assert isinstance(load_lands(repo), dict)
    assert LandFact  # imported for the gates' benefit


def test_a_shadowed_fact_surfaces_as_a_gate_finding(tmp_path, monkeypatch):
    """Not a log line. A local fact overriding kforge's own is a decision, and
    every other decision in kforge lands where it can be accepted with a
    reason."""
    from kforge.gates.base import Context
    from kforge.gates.fab_rot import FabRot
    from kforge.model import Design, Land, Part

    _shipped(tmp_path, monkeypatch, SHIPPED_ROT + 'footprint = "lib:SOT-23-6"\n')
    repo = _overlay(
        tmp_path / "board",
        "C205990.toml",
        'lcsc = "C205990"\nrotation = 90\nmeasured_by = "measured here"\n'
        'residual_mm = 0.02\nverified_on = "2026-08-20"\n'
        'footprint = "lib:SOT-23-6"\norigin_dx_mm = 0.0\norigin_dy_mm = 0.0\n',
    )
    (repo / "b.kicad_pcb").write_text("(kicad_pcb)")
    land = Land(number="1", x_mm=0, y_mm=0, size_x_mm=1, size_y_mm=1, shape="rect")
    design = Design(
        source=repo / "b.kicad_pcb",
        kind="pcb",
        parts={
            "U1": Part(
                ref="U1",
                lcsc="C205990",
                footprint="lib:SOT-23-6",
                in_bom=True,
                lands=(land,),
            )
        },
    )
    ctx = Context(repo=repo, pcb=design.source)
    ctx._pcb_design = design

    r = FabRot().run(ctx)
    assert r.status == "fail"
    assert any(f.key == "fact:C205990" for f in r.findings)
    # The part itself is covered - the local fact counts as a measured one.
    assert not any(f.key == "U1" for f in r.findings)


def test_a_shadowed_fact_can_be_accepted_like_any_other_finding(tmp_path, monkeypatch):
    from kforge.gates.base import Context
    from kforge.gates.fab_rot import FabRot
    from kforge.gates.overrides import Override
    from kforge.model import Design, Land, Part

    _shipped(tmp_path, monkeypatch, SHIPPED_ROT + 'footprint = "lib:SOT-23-6"\n')
    repo = _overlay(
        tmp_path / "board",
        "C205990.toml",
        'lcsc = "C205990"\nrotation = 90\nmeasured_by = "measured here"\n'
        'residual_mm = 0.02\nverified_on = "2026-08-20"\n'
        'footprint = "lib:SOT-23-6"\norigin_dx_mm = 0.0\norigin_dy_mm = 0.0\n',
    )
    (repo / "b.kicad_pcb").write_text("(kicad_pcb)")
    land = Land(number="1", x_mm=0, y_mm=0, size_x_mm=1, size_y_mm=1, shape="rect")
    design = Design(
        source=repo / "b.kicad_pcb",
        kind="pcb",
        parts={
            "U1": Part(
                ref="U1",
                lcsc="C205990",
                footprint="lib:SOT-23-6",
                in_bom=True,
                lands=(land,),
            )
        },
    )
    ctx = Context(repo=repo, pcb=design.source)
    ctx._pcb_design = design
    ctx.overrides = [
        Override(
            gate="FAB-ROT",
            key="fact:C205990",
            because="our board's own measurement, EasyEDA redrew the part",
            date="2026-08-20",
        )
    ]
    assert FabRot().run(ctx).status == "pass"


# --- the same rotation on a different land is its own fact

SHIPPED_ON_TE = SHIPPED_ROT + (
    'footprint = "Connector_FFC-FPC:TE_0-1734839-8_1x08-1MP_P0.5mm_Horizontal"\n'
    "origin_dx_mm = 0.0\norigin_dy_mm = -1.2\n"
)


def test_the_same_rotation_measured_on_another_land_is_not_a_duplicate(
    tmp_path, monkeypatch
):
    """A rotation holds on any land, but where EasyEDA's origin sits does
    not. A board on a different land needs its own fact for that origin;
    calling it redundant told its owner to delete what the CPL needs."""
    _shipped(tmp_path, monkeypatch, SHIPPED_ON_TE)
    repo = tmp_path / "board"
    _overlay(
        repo,
        "C205990.toml",
        SHIPPED_ROT
        + 'footprint = "mrbp:FPC_XUNPU_8P"\norigin_dx_mm = 0.0\norigin_dy_mm = -0.9\n',
    )
    assert fact_conflicts(repo) == ()


def test_another_rotation_measured_on_another_land_is_not_a_conflict(
    tmp_path, monkeypatch
):
    """C189624 is 270 on KiCad's stock LGA-12 and 0 on a footprint made from
    EasyEDA's drawing. Both are right. Asking the board's owner to accept
    the difference treated two facts as one quarrel."""
    _shipped(tmp_path, monkeypatch, SHIPPED_ON_TE)
    repo = tmp_path / "board"
    _overlay(
        repo,
        "C205990.toml",
        SHIPPED_ROT.replace("270", "0")
        + 'footprint = "mrbp:FPC_XUNPU_8P"\norigin_dx_mm = 0.0\norigin_dy_mm = -0.9\n',
    )
    assert fact_conflicts(repo) == ()
    assert load_rotations(repo)["C205990"].rotation == 0


def test_a_shipped_fact_with_no_footprint_is_no_quarrel_with_a_named_land(
    tmp_path, monkeypatch
):
    """A fact that never recorded its footprint is read only for a stock
    chip, so a repo's fact for its own land shadows nothing anyone could
    have used. ICARUS carried two accepts for exactly this."""
    _shipped(tmp_path, monkeypatch)  # the shipped fact names no footprint
    named = SHIPPED_ROT.replace("270", "0") + "origin_dx_mm = 0.0\norigin_dy_mm = 0.0\n"
    repo = tmp_path / "board"
    _overlay(repo, "C205990.toml", named + 'footprint = "icarus:LED-0201-ipc"\n')
    assert fact_conflicts(repo) == ()


def test_a_repo_fact_for_one_land_leaves_the_shipped_one_for_another(
    tmp_path, monkeypatch
):
    """A repo that measured its own footprint used to hide the shipped fact
    for the stock one, so a part still on the stock footprint was told to
    re-measure."""
    _shipped(tmp_path, monkeypatch, SHIPPED_ON_TE)
    repo = tmp_path / "board"
    _overlay(
        repo,
        "C205990__FPC_XUNPU_8P.toml",
        SHIPPED_ROT.replace("270", "0")
        + 'footprint = "mrbp:FPC_XUNPU_8P"\norigin_dx_mm = 0.0\norigin_dy_mm = -0.9\n',
    )
    rotations = load_rotations(repo)
    assert must(rotations.on("C205990", "mrbp:FPC_XUNPU_8P")).rotation == 0
    stock = "Connector_FFC-FPC:TE_0-1734839-8_1x08-1MP_P0.5mm_Horizontal"
    assert must(rotations.on("C205990", stock)).rotation == 270


def test_the_same_rotation_and_land_with_another_origin_is_a_real_difference(
    tmp_path, monkeypatch
):
    _shipped(tmp_path, monkeypatch, SHIPPED_ON_TE)
    repo = tmp_path / "board"
    _overlay(repo, "C205990.toml", SHIPPED_ON_TE.replace("-1.2", "-0.4"))
    (conflict,) = fact_conflicts(repo)
    assert not conflict.redundant
    assert "origin" in conflict.detail


def test_the_same_rotation_land_and_origin_is_still_redundant(tmp_path, monkeypatch):
    _shipped(tmp_path, monkeypatch, SHIPPED_ON_TE)
    repo = tmp_path / "board"
    _overlay(repo, "C205990.toml", SHIPPED_ON_TE)
    (conflict,) = fact_conflicts(repo)
    assert conflict.redundant


# --- re-recording keeps the note


def test_recording_a_fact_again_keeps_its_note_unless_a_new_one_is_given(tmp_path):
    from kforge.facts import write_rotation_fact

    (tmp_path / "kforge.facts").mkdir()
    write_rotation_fact(
        "C205990", 270, "test", 0.01, "lib:OLD", note="pin 1 is top left", repo=tmp_path
    )
    write_rotation_fact("C205990", 270, "test", 0.02, "lib:OLD", repo=tmp_path)
    assert (
        must(load_rotations(tmp_path).on("C205990", "lib:OLD")).note
        == "pin 1 is top left"
    )
    write_rotation_fact(
        "C205990", 270, "test", 0.02, "lib:OLD", note="rechecked", repo=tmp_path
    )
    assert must(load_rotations(tmp_path).on("C205990", "lib:OLD")).note == "rechecked"
    # Another footprint is another fact: the first keeps its note, and what
    # was said of one land is not copied onto the other.
    write_rotation_fact("C205990", 90, "test", 0.02, "lib:NEW", repo=tmp_path)
    rotations = load_rotations(tmp_path)
    assert must(rotations.on("C205990", "lib:NEW")).note == ""
    assert must(rotations.on("C205990", "lib:OLD")).note == "rechecked"
