"""Every fact file kforge ships, held to its own schema.

The readers check a file when a gate loads it. This walks the whole store,
so a file nobody's board happens to use is still read, and holds each to
what a reviewer would ask of it: named for what it is about, dated, and
saying where its numbers came from.
"""

import datetime
import tomllib
from pathlib import Path

import pytest

from kforge.facts import (
    load_fab_profile,
    load_lands,
    load_rotations,
    rotation_fact_filename,
)
from kforge.facts.bias import load_bias_facts, read_bias_fact
from kforge.facts.identity import load_makers
from kforge.facts.parts import load_part_facts, read_part_fact
from tests.typing_helpers import must

STORE = Path(__file__).resolve().parents[1] / "kforge" / "facts"


# rotations/nonpolar.toml is not a part's fact: it lists the footprint
# prefixes of two-pad parts that have no rotation to get wrong.
NOT_A_FACT = {"nonpolar.toml"}


def _files(kind: str) -> list[Path]:
    return sorted(p for p in (STORE / kind).glob("*.toml") if p.name not in NOT_A_FACT)


def _is_a_date(text: str) -> bool:
    try:
        today = datetime.datetime.now(datetime.UTC).date()
        return datetime.date.fromisoformat(text) <= today + datetime.timedelta(days=1)
    except ValueError:
        return False


def test_the_store_has_only_the_kinds_of_fact_there_are_readers_for():
    kinds = sorted(
        p.name for p in STORE.iterdir() if p.is_dir() and p.name != "__pycache__"
    )
    assert kinds == [
        "bias", "bodies", "fab", "lands", "mating", "parts", "plugs", "rotations"
    ]  # fmt: skip
    for kind in kinds:
        assert _files(kind), kind
        strays = [p.name for p in (STORE / kind).iterdir() if p.suffix != ".toml"]
        assert strays in ([], [".gitkeep"]), strays


def _rotation(path: Path):
    """The fact a shipped rotation file holds."""
    data = tomllib.loads(path.read_text())
    fact = must(load_rotations(None).on(data["lcsc"], data.get("footprint", "")))
    assert fact.footprint == data.get("footprint", "")
    return fact


def test_every_rotation_file_is_read_and_none_is_left_out():
    facts = load_rotations(None).all()
    assert len(facts) == len(_files("rotations"))
    assert sorted(rotation_fact_filename(f.lcsc, f.footprint) for f in facts) == [
        p.name for p in _files("rotations")
    ]


@pytest.mark.parametrize("path", _files("rotations"), ids=lambda p: p.stem)
def test_a_rotation_fact_says_what_it_measured_and_when(path):
    fact = _rotation(path)
    assert path.name == rotation_fact_filename(fact.lcsc, fact.footprint)
    assert fact.rotation in (0, 90, 180, 270)
    assert fact.measured_by.strip()
    assert 0 <= fact.residual_mm < 1, "a residual of a millimetre is not a fit"
    assert _is_a_date(fact.verified_on), fact.verified_on
    # An origin is measured on one footprint, and means nothing without it.
    if fact.origin_dx_mm is not None or fact.origin_dy_mm is not None:
        assert fact.origin_dx_mm is not None and fact.origin_dy_mm is not None
        assert fact.footprint.strip()


@pytest.mark.parametrize("path", _files("parts"), ids=lambda p: p.stem)
def test_a_part_fact_cites_its_datasheet_rule_by_rule(path):
    fact = read_part_fact(path)
    assert path.name == fact.ident.key.filename
    # Every shipped part fact reaches a board that carries LCSC numbers only.
    assert fact.ident.lcsc
    assert _is_a_date(fact.verified_on), fact.verified_on
    # A revision or a date, not just a maker's name.
    assert any(ch.isdigit() for ch in fact.source), fact.source
    for rule in fact.rules:
        assert any(ch.isdigit() for ch in rule.why), (
            f"no page or section in: {rule.why}"
        )
    assert load_part_facts()[fact.ident.key].rules == fact.rules


@pytest.mark.parametrize("kind", ["parts", "bodies", "plugs", "bias", "mating"])
def test_a_shipped_fact_s_maker_is_one_kforge_lists(kind):
    """A maker kforge lists is matched by every name it goes by; one filed
    under a token made up from its name is matched by that name only."""
    makers = load_makers()
    for path in _files(kind):
        manufacturer = tomllib.loads(path.read_text())["manufacturer"]
        assert makers.token(manufacturer), (path.name, manufacturer)


def test_no_two_shipped_facts_of_a_kind_carry_one_lcsc_number():
    """A board with only an LCSC number finds its fact through it, which a
    number two facts carry cannot do."""
    for kind in ("parts", "bodies", "plugs", "bias", "mating"):
        numbers = [tomllib.loads(p.read_text()).get("lcsc") for p in _files(kind)]
        numbers = [n for n in numbers if n]
        assert len(numbers) == len(set(numbers)), kind


def test_every_land_file_is_read():
    lands = load_lands(None)
    assert len(lands) == len(_files("lands"))
    for (mpn, footprint), fact in lands.items():
        assert mpn and footprint and fact is not None


@pytest.mark.parametrize("path", _files("fab"), ids=lambda p: p.stem)
def test_a_fab_profile_loads_and_names_its_source(path):
    profile = load_fab_profile(path.stem)
    assert profile.name.strip()
    raw = tomllib.loads(path.read_text())
    text = path.read_text()
    assert "http" in text, "a fab house's limits come from a page someone can open"
    assert raw, path.name


@pytest.mark.parametrize("path", _files("rotations"), ids=lambda p: p.stem)
def test_a_rotation_fact_without_a_footprint_claims_nothing(path):
    """A fact holds on the land it was measured on. A few early facts never
    recorded theirs; they are only read for a stock chip footprint, where
    rotation 0 and a centred origin is what kforge assumes anyway. A new
    fact names its footprint."""
    fact = _rotation(path)
    if not fact.footprint:
        assert fact.rotation == 0
        assert fact.origin_dx_mm is None and fact.origin_dy_mm is None


@pytest.mark.parametrize("path", _files("bias"), ids=lambda p: p.stem)
def test_a_bias_curve_names_its_part_and_its_source(path):
    fact = read_bias_fact(path)
    assert path.name == fact.ident.key.filename and fact.ident.lcsc
    assert _is_a_date(fact.verified_on), fact.verified_on
    # Where to look it up again: a page or a document, not just a maker.
    assert "http" in fact.source or any(ch.isdigit() for ch in fact.source)
    assert load_bias_facts()[fact.ident.key] == fact


@pytest.mark.parametrize("path", _files("mating"), ids=lambda p: p.stem)
def test_a_mating_fact_names_its_part_and_its_source(path):
    from kforge.facts.mating import load_mating_facts, read_mating_fact

    fact = read_mating_fact(path)
    assert path.name == fact.ident.key.filename and fact.ident.lcsc
    assert _is_a_date(fact.verified_on), fact.verified_on
    assert "http" in fact.source or any(ch.isdigit() for ch in fact.source)
    assert load_mating_facts()[fact.ident.key] == fact
