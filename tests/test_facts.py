from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.facts import (
    load_fab,
    load_lands,
    load_nonpolar,
    load_rotations,
    rotation_coverage,
    write_land_fact,
    write_rotation_fact,
)
from kforge.model import Design, Land, Part
from tests.typing_helpers import must


def test_rotations_load_and_carry_provenance():
    rots = load_rotations()
    assert len(rots) >= 40  # the migrated IDEN45 table
    c = rots["C58756"]  # the part that proved the point
    assert c.rotation == 180
    assert "derive_cpl_rotations" in c.measured_by
    assert c.residual_mm == 0.213
    assert "270" in c.contradicts  # disagrees with JLCKicadTools


def test_the_sot23_6_pair_is_the_argument():
    """Two SOT-23-6 parts, ninety degrees apart. The whole reason facts
    are keyed by LCSC number and never by package name."""
    rots = load_rotations()
    assert rots["C205990"].rotation == 270  # T45 TPS22810
    assert rots["C58756"].rotation == 180  # L45 TPS61165


def test_a_rotation_fact_names_its_footprint_but_is_filed_by_lcsc(
    tmp_path, monkeypatch
):
    """The footprint is the land the fact was measured on and holds on. It
    is not part of the lookup key, unlike LandFact's (mpn, footprint) pair.
    A new fact must name it; a file from before the rule still loads."""
    import kforge.facts as facts_mod
    from kforge import ForgeError

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts_mod, "_root", lambda: tmp_path)

    write_rotation_fact(
        lcsc="C965789",
        rotation=0,
        measured_by="test",
        residual_mm=0.05,
        footprint="coupon:LED-0201-ipc",
        verified_on="2026-01-01",
    )
    fact = load_rotations()["C965789"]
    assert fact.footprint == "coupon:LED-0201-ipc"

    with pytest.raises(ForgeError, match="names the footprint"):
        write_rotation_fact(
            lcsc="C1",
            rotation=0,
            measured_by="test",
            residual_mm=0.05,
            verified_on="2026-01-01",
        )
    assert not (tmp_path / "rotations" / "C1.toml").exists()

    (tmp_path / "rotations" / "C1.toml").write_text(
        'lcsc = "C1"\nrotation = 0\nmeasured_by = "test"\n'
        'residual_mm = 0.05\nverified_on = "2026-01-01"\n'
    )
    assert load_rotations()["C1"].footprint == ""


def test_the_chip_exemption_is_a_listed_name_from_a_listed_library():
    chips = load_nonpolar()
    assert chips.covers("Resistor_SMD:R_0603_1608Metric")
    assert chips.covers("Capacitor_SMD:C_0402_1005Metric")
    assert chips.covers("Inductor_SMD:L_0603_1608Metric")
    assert not chips.covers("Capacitor_SMD:CP_Elec_4x5.4")  # polarised
    # The name alone is not enough: nobody checked how these are drawn.
    assert not chips.covers("mylib:R_0603_1608Metric")
    assert not chips.covers("R_0603_1608Metric")
    assert not chips.covers("LED_SMD:C_0603_lookalike")
    assert not chips.covers(None)


def test_fab_facts():
    fab = load_fab("jlcpcb")
    assert fab["min_land_level_c"]["status"] == "open"


def test_shipped_land_facts_load_and_carry_their_source():
    """The store started empty and fills one measured datasheet at a time.
    XL-0201UWC's datasheet land is the first: a real citation, and global -
    the same part bought anywhere has the same recommended pattern. Its IPC
    sibling deliberately did NOT come upstream, because that label was
    asserted rather than derived from the standard."""
    lands = load_lands()
    fact = lands[("XL-0201UWC", "LED-0201-datasheet")]
    assert fact.pad_count == 2
    assert "datasheet" in fact.source
    assert fact.verified_on
    assert all(f.source and f.verified_on for f in lands.values())


def _placed(ref, footprint, lcsc=None, in_bom=True):
    pad = Land(number="1", x_mm=0, y_mm=0, size_x_mm=0.6, size_y_mm=0.7, shape="rect")
    return Part(ref=ref, footprint=footprint, lcsc=lcsc, in_bom=in_bom, lands=(pad,))


def test_rotation_coverage_partitions_measured_nonpolar_and_missing():
    design = Design(
        source=Path("b.kicad_pcb"),
        kind="pcb",
        parts={
            "U2": _placed("U2", "Package_TO_SOT_SMD:SOT-23-6", lcsc="C58756"),
            "R1": _placed("R1", "Resistor_SMD:R_0603_1608Metric"),
            "Q9": _placed("Q9", "Package_TO_SOT_SMD:SOT-23", lcsc="C55555"),
            "C7": _placed("C7", "mylib:C_0603_1608Metric"),
            "U3": Part(
                ref="U3", footprint="whatever", in_bom=True, lands=()
            ),  # not placed
        },
    )
    covered, missing = rotation_coverage(design)
    assert covered == ("R1", "U2")  # measured (U2) and non-polar (R1)
    # Q9: placed, in-BOM, polarised, unmeasured. C7: a chip by name only.
    assert missing == ("C7", "Q9")


def test_write_and_reload_land_fact(tmp_path, monkeypatch):
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)

    fact = write_land_fact(
        mpn="TPS22810DBVR",
        footprint="SOT-23-6",
        pads=((-0.9, 0.0, 0.9, 0.35), (0.9, 0.0, 0.9, 0.35)),
        source="datasheet rev C fig 8",
        verified_on="2026-08-14",
    )
    assert fact.pad_count == 2
    assert (tmp_path / "lands" / "TPS22810DBVR__SOT-23-6.toml").exists()

    reloaded = facts.load_lands()[("TPS22810DBVR", "SOT-23-6")]
    assert reloaded.pad_count == 2
    assert reloaded.pads == fact.pads
    assert reloaded.source == "datasheet rev C fig 8"
    assert reloaded.verified_on == "2026-08-14"


def test_write_land_fact_defaults_verified_on_to_today(tmp_path, monkeypatch):
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)

    fact = write_land_fact(
        mpn="TPS61165DBVR",
        footprint="SOT-23-6",
        pads=((0.0, 0.0, 1.0, 1.0),),
        source="datasheet",
    )
    assert fact.verified_on  # non-empty, format checked by load_lands roundtrip
    assert (
        facts.load_lands()[("TPS61165DBVR", "SOT-23-6")].verified_on == fact.verified_on
    )


def test_missing_provenance_raises(tmp_path, monkeypatch):
    bad = tmp_path / "rotations"
    bad.mkdir()
    (bad / "C1.toml").write_text('lcsc = "C1"\nrotation = 90\n')
    from kforge import facts

    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    with pytest.raises(ForgeError, match="C1.toml"):
        facts.load_rotations()


def test_land_facts_key_on_mpn_not_a_distributor_number(tmp_path, monkeypatch):
    """A land pattern is measured from the manufacturer's datasheet, so the
    manufacturer's part number is what identifies it. Rotation facts key on
    LCSC for the opposite reason - see the module docstring."""
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    write_land_fact(
        mpn="RC0402FR-071KL",
        footprint="R_0402",
        pads=((-0.5, 0.0, 0.5, 0.5), (0.5, 0.0, 0.5, 0.5)),
        source="Yageo RC series datasheet",
    )
    body = (tmp_path / "lands" / "RC0402FR-071KL__R_0402.toml").read_text()
    assert 'mpn = "RC0402FR-071KL"' in body
    assert "lcsc" not in body


def test_land_fact_filename_is_sanitised_but_the_mpn_is_kept_verbatim(
    tmp_path, monkeypatch
):
    """MPNs are manufacturer strings, not tokens: they carry slashes and
    spaces that cannot go in a filename. The file body stays authoritative so
    the real MPN survives the round trip."""
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    write_land_fact(
        mpn="ABC/123 XYZ",
        footprint="Weird:Foot print",
        pads=((-0.5, 0.0, 0.5, 0.5),),
        source="datasheet",
    )
    assert (tmp_path / "lands" / "ABC_123_XYZ__Foot_print.toml").exists()
    assert facts.load_lands()[("ABC/123 XYZ", "Foot print")].source == "datasheet"


def test_land_facts_key_on_mpn_and_footprint(tmp_path, monkeypatch):
    """One part can be placed on two different lands deliberately - a
    datasheet land and an IPC land on the same board is a real experiment, not
    a mistake. Keyed on MPN alone, recording either land condemns every
    placement of the other."""
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    write_land_fact(
        mpn="XL-0201UWC",
        footprint="LED-0201-datasheet",
        pads=((-0.17, 0.0, 0.24, 0.28), (0.17, 0.0, 0.24, 0.28)),
        source="XINGLIGHT XL-0201UWC datasheet, Level C land",
    )
    write_land_fact(
        mpn="XL-0201UWC",
        footprint="LED-0201-ipc",
        pads=((-0.3, 0.0, 0.3, 0.35), (0.3, 0.0, 0.3, 0.35)),
        source="IPC-7351 nominal",
    )

    lands = facts.load_lands()
    assert set(lands) == {
        ("XL-0201UWC", "LED-0201-datasheet"),
        ("XL-0201UWC", "LED-0201-ipc"),
    }
    assert lands[("XL-0201UWC", "LED-0201-ipc")].pads[0][2] == 0.3


def test_land_fact_filenames_keep_repo_library_names_out(tmp_path, monkeypatch):
    """The footprint is stored by its basename: a library prefix is a per-repo
    naming choice, and kforge's shipped facts must not carry one."""
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    fact = write_land_fact(
        mpn="XL-0201UWC",
        footprint="somerepo:LED-0201-ipc",
        pads=((-0.3, 0.0, 0.3, 0.35),),
        source="IPC-7351 nominal",
    )
    assert fact.footprint == "LED-0201-ipc"
    assert not any("somerepo" in f.name for f in (tmp_path / "lands").iterdir())


# --- one part on two footprints: a fact for each


def _two_lands(tmp_path, monkeypatch):
    import kforge.facts as facts_mod

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts_mod, "_root", lambda: tmp_path)
    for footprint, rotation in (("coupon:LED-0201-ipc", 0), ("lib:LED-0201-wide", 90)):
        write_rotation_fact(
            lcsc="C965789",
            rotation=rotation,
            measured_by="test",
            residual_mm=0.05,
            footprint=footprint,
            origin=(0.0, 0.0),
            verified_on="2026-01-01",
        )
    return tmp_path / "rotations"


def test_a_part_measured_on_two_footprints_keeps_both_facts(tmp_path, monkeypatch):
    """One file per LCSC number meant recording a part's second footprint
    overwrote its first, and a board with the part on both could never
    satisfy FAB-ROT (the ICARUS process coupon has one LED on two lands)."""
    made = _two_lands(tmp_path, monkeypatch)
    assert sorted(p.name for p in made.iterdir()) == [
        "C965789__LED-0201-ipc.toml",
        "C965789__LED-0201-wide.toml",
    ]
    rotations = load_rotations()
    assert "C965789" in rotations and list(rotations) == ["C965789"]
    assert must(rotations.on("C965789", "coupon:LED-0201-ipc")).rotation == 0
    assert must(rotations.on("C965789", "another:LED-0201-wide")).rotation == 90
    assert len(rotations.all()) == 2


def test_a_part_on_a_footprint_nobody_measured_gets_a_fact_to_refuse(
    tmp_path, monkeypatch
):
    """on() hands back a fact for another footprint when that is all there
    is, so the gate can say where it was measured instead of 'no fact'."""
    _two_lands(tmp_path, monkeypatch)
    rotations = load_rotations()
    other = rotations.on("C965789", "lib:LED-0201-narrow")
    assert other is not None and other.footprint == "coupon:LED-0201-ipc"
    assert rotations.on("C0000001", "lib:LED-0201-narrow") is None


def test_recording_a_footprint_again_replaces_that_fact_only(tmp_path, monkeypatch):
    made = _two_lands(tmp_path, monkeypatch)
    write_rotation_fact(
        lcsc="C965789",
        rotation=180,
        measured_by="test",
        residual_mm=0.01,
        footprint="mine:LED-0201-ipc",  # the same land, filed elsewhere
        verified_on="2026-02-02",
    )
    assert len(list(made.iterdir())) == 2
    rotations = load_rotations()
    assert must(rotations.on("C965789", "coupon:LED-0201-ipc")).rotation == 180
    assert must(rotations.on("C965789", "lib:LED-0201-wide")).rotation == 90


def test_a_fact_file_under_its_old_name_still_loads_and_is_replaced(
    tmp_path, monkeypatch
):
    """Files written before the rule are named for the LCSC number alone."""
    import kforge.facts as facts_mod

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts_mod, "_root", lambda: tmp_path)
    old = tmp_path / "rotations" / "C1.toml"
    old.write_text(
        'lcsc = "C1"\nrotation = 90\nmeasured_by = "test"\nresidual_mm = 0.05\n'
        'footprint = "lib:SOT-23"\nnote = "pin 1 top left"\n'
        'verified_on = "2026-01-01"\n'
    )
    assert must(load_rotations().on("C1", "lib:SOT-23")).rotation == 90
    write_rotation_fact("C1", 270, "test", 0.01, "lib:SOT-23", verified_on="2026-02-02")
    assert [p.name for p in (tmp_path / "rotations").iterdir()] == ["C1__SOT-23.toml"]
    fact = must(load_rotations().on("C1", "lib:SOT-23"))
    assert fact.rotation == 270 and fact.note == "pin 1 top left"


def test_two_files_for_one_part_on_one_footprint_are_refused(tmp_path, monkeypatch):
    import kforge.facts as facts_mod

    made = _two_lands(tmp_path, monkeypatch)
    (made / "C965789.toml").write_text(
        (made / "C965789__LED-0201-ipc.toml").read_text().replace("= 0\n", "= 90\n", 1)
    )
    with pytest.raises(ForgeError, match=r"C965789.toml.*C965789__LED-0201-ipc.toml"):
        facts_mod.load_rotations()


# --- a fact knows where its footprint's pads sit

_SOT = (("1", -1.1, 0.95), ("2", -1.1, 0.0), ("3", -1.1, -0.95), ("4", 1.1, 0.0))


def _sot_fact(pads=_SOT):
    from kforge.facts import RotationFact

    return RotationFact(
        lcsc="C55555",
        rotation=90,
        measured_by="test",
        residual_mm=0.01,
        verified_on="2026-01-01",
        footprint="Package_TO_SOT_SMD:SOT-23",
        origin_dx_mm=0.0,
        origin_dy_mm=0.0,
        pads=pads,
    )


def test_a_fact_keeps_where_its_footprint_s_pads_sit(tmp_path, monkeypatch):
    import kforge.facts as facts_mod

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts_mod, "_root", lambda: tmp_path)
    write_rotation_fact(
        "C55555", 90, "test", 0.01, "Package_TO_SOT_SMD:SOT-23",
        origin=(0.0, 0.0), pads=_SOT, verified_on="2026-01-01",
    )  # fmt: skip
    assert must(load_rotations().on("C55555", "x:SOT-23")).pads == _SOT


def test_a_footprint_with_the_same_name_and_other_pads_is_not_the_same_land():
    """A project footprint can keep a stock name and be drawn another way
    round. The name alone gave it the stock footprint's fact."""
    from kforge.facts import Nonpolar, resolve_placement

    nobody = Nonpolar((), ())
    mine = "myproject:SOT-23"
    assert resolve_placement(mine, _sot_fact(), nobody, pads=_SOT).status == "ok"
    nudged = tuple((n, x + 0.004, y - 0.004) for n, x, y in _SOT)
    assert resolve_placement(mine, _sot_fact(), nobody, pads=nudged).status == "ok"
    # The same land drawn a quarter turn round: (x, y) -> (-y, x).
    turned = tuple((n, -y, x) for n, x, y in _SOT)
    assert resolve_placement(mine, _sot_fact(), nobody, pads=turned).status == "redrawn"
    # The same places with the pin numbers running the other way.
    renumbered = tuple(zip(("4", "3", "2", "1"), *zip(*((x, y) for _, x, y in _SOT))))
    assert (
        resolve_placement(mine, _sot_fact(), nobody, pads=renumbered).status
        == "redrawn"
    )
    assert (
        resolve_placement(mine, _sot_fact(), nobody, pads=_SOT[:3]).status == "redrawn"
    )


def test_a_fact_with_no_pad_record_is_matched_by_name_as_before():
    from kforge.facts import Nonpolar, resolve_placement

    turned = tuple((n, -y, x) for n, x, y in _SOT)
    old = _sot_fact(pads=())
    assert (
        resolve_placement("m:SOT-23", old, Nonpolar((), ()), pads=turned).status == "ok"
    )


def test_a_cap_rule_s_effective_minimum_is_a_number_above_zero(tmp_path):
    from kforge.facts.parts import read_part_fact

    head = (
        'manufacturer = "ACME"\nmpn = "X"\nlcsc = "C100001"\nsource = "X rev 1"\n'
        'verified_on = "2026-12-17"\n[[require]]\npins = ["OUT"]\nwhy = "p1"\n'
    )
    path = tmp_path / "ACME__X.toml"
    path.write_text(head + 'cap = { min_uf = 1.0, effective_uf = 0.5, to = "GND" }\n')
    assert read_part_fact(path).rules[0].effective_uf == 0.5
    for bad in ("0", "true", '"0.5"'):
        path.write_text(
            head + f'cap = {{ min_uf = 1.0, effective_uf = {bad}, to = "GND" }}\n'
        )
        with pytest.raises(ForgeError, match="effective_uf must be a number above 0"):
            read_part_fact(path)


def test_a_kicad_chip_footprint_is_not_held_to_a_fact_from_another_land():
    """dyad.ink, 2026-12-11: R30 (C17477) on KiCad's R_0805_2012Metric was
    refused by FAB-ROT because the shipped fact for C17477 was measured on
    L_0805_2012Metric. A listed chip needs no fact; one measured on another
    land says nothing about it either way."""
    from kforge.facts import RotationFact, load_nonpolar, resolve_placement

    other = RotationFact(
        lcsc="C17477", rotation=0, measured_by="test", residual_mm=0.01,
        verified_on="2026-01-01", footprint="Inductor_SMD:L_0805_2012Metric",
        origin_dx_mm=0.0, origin_dy_mm=0.0,
    )  # fmt: skip
    placed = resolve_placement("Resistor_SMD:R_0805_2012Metric", other, load_nonpolar())
    assert (placed.status, placed.rotation, placed.origin) == ("ok", 0, (0.0, 0.0))
    # A footprint that is not a listed chip still needs its own fact.
    assert resolve_placement("my:R_0805", other, load_nonpolar()).status == "elsewhere"
