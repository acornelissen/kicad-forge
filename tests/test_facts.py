from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.facts import (
    load_fab,
    load_lands,
    load_nonpolar_prefixes,
    load_rotations,
    rotation_coverage,
    write_land_fact,
    write_rotation_fact,
)
from kforge.model import Design, Land, Part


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


def test_rotation_fact_footprint_is_provenance_not_the_key(tmp_path, monkeypatch):
    """footprint records which land the residual was measured against.
    It's optional (old facts have none) and never part
    of the lookup key, unlike LandFact's (mpn, footprint) pair: two lands
    do not make two rotations."""
    import kforge.facts as facts_mod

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

    write_rotation_fact(
        lcsc="C1",
        rotation=0,
        measured_by="test",
        residual_mm=0.05,
        verified_on="2026-01-01",
    )
    assert load_rotations()["C1"].footprint == ""


def test_nonpolar_prefixes():
    p = load_nonpolar_prefixes()
    assert "R_0" in p and "C_0" in p
    assert not any(x.startswith("CP_") for x in p)  # polarised: never here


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
            "U3": Part(
                ref="U3", footprint="whatever", in_bom=True, lands=()
            ),  # not placed
        },
    )
    covered, missing = rotation_coverage(design)
    assert covered == ("R1", "U2")  # measured (U2) and non-polar (R1)
    assert missing == ("Q9",)  # placed, in-BOM, polarised, unmeasured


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
