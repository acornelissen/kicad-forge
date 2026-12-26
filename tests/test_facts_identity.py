"""Which part a fact is about: manufacturer and MPN, with distributor
numbers as mappings, and how a board part's fields find it."""

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.facts.identity import (
    FactIndex,
    PartId,
    PartKey,
    fact_filename,
    load_makers,
    read_part_id,
)
from kforge.model import Part


def test_a_maker_is_found_by_any_name_a_board_gives_it():
    makers = load_makers()
    for name in (
        "TI", "Texas Instruments", "TEXAS INSTRUMENTS", "Texas Instruments Inc.",
    ):  # fmt: skip
        assert makers.token(name) == "TI", name
    # JLCPCB's catalogue writes some makers with a second name.
    assert makers.token("Analog Devices Inc./Maxim Integrated") == "ADI"
    assert makers.token("ISSI(Integrated Silicon Solution)") == "ISSI"
    assert makers.token("Lumissil Microsystems") == "ISSI"
    assert makers.token("Acme Widgets") is None


def test_a_maker_kforge_does_not_list_is_filed_under_its_name():
    makers = load_makers()
    assert makers.file_token("Acme Widgets, Ltd.") == "AcmeWidgetsLtd"
    assert makers.file_token("Texas Instruments") == "TI"


def test_the_file_name_keeps_only_what_a_path_can_hold():
    assert fact_filename("TI", "TPD4E05U06DQAR") == "TI__TPD4E05U06DQAR.toml"
    assert fact_filename("Nexperia", "74LVC1G17GM,115") == (
        "Nexperia__74LVC1G17GM_115.toml"
    )
    # A slash or a parent directory never reaches the path.
    assert "/" not in fact_filename("X", "../../etc/passwd")


def test_a_key_ignores_case_as_catalogues_do():
    assert PartKey("MicroCrystal", "RV-3032-C7-32.768kHz") == PartKey(
        "microcrystal", "RV-3032-C7-32.768KHZ"
    )
    assert len({PartKey("TI", "abc"), PartKey("TI", "ABC")}) == 1


def test_a_key_ignores_punctuation_as_catalogues_do():
    """Molex prints 104031-0811 where LCSC lists 1040310811: one part. An
    MPN is compared on its letters and digits alone."""
    assert PartKey("Molex", "104031-0811") == PartKey("Molex", "1040310811")
    assert PartKey("Hirose", "FH34SRJ-24S-0.5SH(50)") == PartKey(
        "Hirose", "fh34srj 24s 05sh_50"
    )
    assert PartKey("Nexperia", "74LVC1G17GM,115") == PartKey(
        "Nexperia", "74LVC1G17GM/115"
    )
    assert PartKey("TI", "A1") != PartKey("TI", "A2")


def test_two_facts_whose_mpns_differ_only_in_punctuation_are_refused(
    tmp_path, monkeypatch
):
    from kforge.facts.parts import load_part_facts

    root = tmp_path / "shipped"
    (root / "parts").mkdir(parents=True)
    monkeypatch.setattr("kforge.facts._root", lambda: root)
    for name, mpn in (("TI__AB-1.toml", "AB-1"), ("TI__AB1.toml", "AB1")):
        (root / "parts" / name).write_text(
            f'manufacturer = "TI"\nmpn = "{mpn}"\nsource = "p.1"\n'
            'verified_on = "2026-12-26"\nnothing_required = "a test"\n'
        )
    with pytest.raises(ForgeError, match="TI__AB-1.toml and TI__AB1.toml"):
        load_part_facts(None)


def _read(tmp_path, name, text):
    import tomllib

    path = tmp_path / name
    path.write_text(text)
    return read_part_id(tomllib.loads(text), path, load_makers(), "part")


def test_a_fact_carries_its_distributor_numbers(tmp_path):
    ident = _read(
        tmp_path,
        "TI__TPS7A0233PDQNR.toml",
        'manufacturer = "Texas Instruments"\nmpn = "TPS7A0233PDQNR"\n'
        'lcsc = "C2860046"\ndigikey = "296-TPS7A0233PDQNRCT-ND"\n'
        'mouser = "595-TPS7A0233PDQNR"\n',
    )
    assert (ident.maker, ident.lcsc, ident.digikey, ident.mouser) == (
        "TI", "C2860046", "296-TPS7A0233PDQNRCT-ND", "595-TPS7A0233PDQNR",
    )  # fmt: skip
    assert ident.label == "Texas Instruments TPS7A0233PDQNR"


@pytest.mark.parametrize(
    "text, match",
    [
        ('manufacturer = "TI"\nmpn = "X"\nlcsc = "12"\n', "not an LCSC part number"),
        ('manufacturer = "TI"\nmpn = "X"\nmouser = "a b"\n', "not a distributor"),
        ('manufacturer = "TI"\nmpn = "X"\ndigikey = 5\n', "must be a string"),
        ('manufacturer = "TI"\nmpn = "Y"\n', "name it TI__Y.toml"),
        ('mpn = "X"\n', "needs manufacturer"),
    ],
)
def test_an_identity_that_cannot_be_trusted_is_refused(tmp_path, text, match):
    with pytest.raises(ForgeError, match=match):
        _read(tmp_path, "TI__X.toml", text)


def test_a_fact_filed_by_lcsc_number_is_read_through_its_lcsc(tmp_path):
    """A board repo's facts from before the re-key still load; the gate run
    warns how to move them (legacy_fact_warnings)."""
    ident = _read(tmp_path, "C100001.toml", 'mpn = "REG33"\n')
    assert (ident.legacy, ident.lcsc, ident.mpn, ident.maker) == (
        True, "C100001", "REG33", ""
    )  # fmt: skip
    assert ident.stem == "C100001" and ident.label == "REG33"
    # One that names its maker is found through it too.
    ident = _read(tmp_path, "C100001.toml", 'manufacturer = "TI"\nmpn = "REG33"\n')
    assert ident.key == PartKey("TI", "REG33")
    # Its lcsc, if it gives one, is the number it is named for.
    with pytest.raises(ForgeError, match="LCSC number the file is named for"):
        _read(tmp_path, "C100001.toml", 'lcsc = "C2"\nmpn = "REG33"\n')


def _overlay(tmp_path, text):
    (tmp_path / "kforge.facts").mkdir(exist_ok=True)
    (tmp_path / "kforge.facts" / "manufacturers.toml").write_text(text)
    return tmp_path


def test_a_board_repo_adds_names_and_makers_of_its_own(tmp_path):
    repo = _overlay(
        tmp_path,
        '[TI]\naliases = ["Texas Instr."]\n\n[Acme]\nname = "Acme Widgets"\n',
    )
    makers = load_makers(repo)
    assert makers.token("Texas Instr.") == "TI"
    assert makers.token("ACME WIDGETS") == "Acme"
    assert load_makers().token("Texas Instr.") is None


@pytest.mark.parametrize(
    "text, match",
    [
        ('[Acme]\nname = "Acme"\naliases = ["TI"]\n', "names both TI and Acme"),
        ('["A B"]\nname = "x"\n', "letters and digits only"),
        ("[Acme]\n", "needs name"),
        ('[Acme]\nname = "Acme"\nurl = "x"\n', "unknown key"),
    ],
)
def test_a_list_of_makers_that_cannot_be_read_one_way_is_refused(tmp_path, text, match):
    with pytest.raises(ForgeError, match=match):
        load_makers(_overlay(tmp_path, text))


# --- finding a board part's fact


class _Fact:
    def __init__(self, ident: PartId):
        self.ident = ident


def _index(*idents: PartId) -> FactIndex:
    return FactIndex({i.key: _Fact(i) for i in idents}, load_makers(), "part")


REG = PartId("Texas Instruments", "TI", "TPS7A0233PDQNR", lcsc="C2860046")
ESD = PartId("Texas Instruments", "TI", "TPD4E05U06DQAR", lcsc="C138714")
ODD = PartId("Acme Widgets", "AcmeWidgets", "AW1")


@pytest.mark.parametrize(
    "part, status, via, doubt",
    [
        (Part("U1", manufacturer="TI", mpn="tps7a0233pdqnr"), "ok", "mpn", ""),
        (Part("U1", lcsc="C2860046"), "ok", "lcsc", ""),
        (Part("U1", lcsc="C2860046", mpn="TPS7A0233PDQNR"), "ok", "lcsc", ""),
        (
            Part("U1", manufacturer="TI", mpn="TPS7A0233PDQNR", lcsc="C9"),
            "ok", "mpn", "",
        ),
        (Part("U1", manufacturer="Acme Widgets Inc", mpn="AW1"), "ok", "mpn", ""),
        # Found by what it is bought by, and the other fields disagree.
        (Part("U1", lcsc="C2860046", mpn="TPS7A0233PDQNR-R7"), "ok", "lcsc", "MPN"),
        (Part("U1", lcsc="C2860046", manufacturer="ST"), "ok", "lcsc", "aliases"),
        (
            Part("U1", manufacturer="TI", mpn="X", lcsc="C2860046"),
            "ok", "lcsc", "its MPN is X",
        ),
        (Part("U1", manufacturer="TI", mpn="OTHER"), "missing", "", ""),
        (Part("U1", manufacturer="ST", mpn="TPS7A0233PDQNR"), "missing", "", ""),
        (Part("U1", lcsc="C9"), "missing", "", ""),
        (Part("U1", mpn="TPS7A0233PDQNR"), "unidentified", "", ""),
        (Part("U1"), "unidentified", "", ""),
        # Two facts, and nothing says which.
        (
            Part("U1", manufacturer="TI", mpn="TPD4E05U06DQAR", lcsc="C2860046"),
            "conflict", "", "",
        ),
    ],
)  # fmt: skip
def test_a_part_finds_its_fact_or_says_why_not(part, status, via, doubt):
    found = _index(REG, ESD, ODD).find(part)
    assert (found.status, found.via) == (status, via), found.detail
    assert (found.fact is not None) == (status == "ok")
    assert (doubt in found.doubt) if doubt else not found.doubt, found.doubt


def test_a_maker_the_fact_does_not_name_says_how_to_add_the_name():
    found = _index(REG).find(Part("U1", manufacturer="ST", mpn="TPS7A0233PDQNR"))
    assert found.status == "missing"
    assert "only from Texas Instruments" in found.detail
    assert "manufacturers.toml" in found.detail


def test_an_lcsc_number_two_facts_carry_finds_neither():
    twin = PartId("Texas Instruments", "TI", "TPS7A0233PDQNR-Q1", lcsc="C2860046")
    found = _index(REG, twin).find(Part("U1", lcsc="C2860046"))
    assert found.status == "conflict"
    assert "TI__TPS7A0233PDQNR, TI__TPS7A0233PDQNR-Q1" in found.detail


def test_text_from_a_board_is_printed_safely():
    part = Part("U1", manufacturer="TI\x1b[2J", mpn="TPS7A0233PDQNR", lcsc="C2860046")
    found = _index(REG).find(part)
    assert found.doubt and "\x1b" not in found.doubt


def test_two_files_for_one_part_in_one_folder_are_refused(tmp_path, monkeypatch):
    from kforge import facts
    from kforge.facts.parts import load_part_facts

    body = 'source = "x rev 1"\nverified_on = "2026-12-26"\nnothing_required = "p1"\n'
    shipped = tmp_path / "shipped" / "parts"
    shipped.mkdir(parents=True)
    (shipped / "TI__ab.toml").write_text('manufacturer = "TI"\nmpn = "ab"\n' + body)
    (shipped / "TI__AB.toml").write_text('manufacturer = "TI"\nmpn = "AB"\n' + body)
    if len(list(shipped.iterdir())) < 2:
        pytest.skip("this file system does not tell names apart by case")
    monkeypatch.setattr(facts, "_root", lambda: Path(tmp_path / "shipped"))
    with pytest.raises(ForgeError, match="two part facts for TI"):
        load_part_facts()
