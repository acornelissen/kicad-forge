import pytest

from kforge.cli.decisions import lint_decisions

GOOD = """# Decisions

Intro prose.

## Display

| # | Decision | Reasoning |
|---|---|---|
| 1 | First choice | Because reasons |
| 2 | Second choice | Because more reasons |

## Electronics

| # | Decision | Reasoning |
|---|---|---|
| 3 | Third choice | Chip reasons |

## Open

- **Item with a cross-reference.** Still bench-testing. See "The headroom
  problem" for context.
- **Item naming a file.** Answered once `docs/mono-coupon.md` reports back.
"""


def test_sequential_numbering_clean_is_ok():
    r = lint_decisions(GOOD)
    assert r.numbers == (1, 2, 3)
    assert r.numbering_gaps == ()


def test_open_items_with_location_cues_pass():
    r = lint_decisions(GOOD)
    assert r.open_items_missing_location == ()
    assert r.ok


def test_gap_in_numbering_detected():
    bad = GOOD.replace("| 3 | Third choice | Chip reasons |", "| 4 | Skipped 3 |  |")
    r = lint_decisions(bad)
    assert r.numbers == (1, 2, 4)
    assert r.numbering_gaps == ("expected #3, found #4",)
    assert not r.ok


def test_duplicate_number_detected():
    bad = GOOD.replace("| 3 | Third choice | Chip reasons |", "| 2 | Duplicate |  |")
    r = lint_decisions(bad)
    assert r.numbering_gaps == ("expected #3, found #2",)


def test_open_item_missing_location_flagged():
    bad = GOOD + "- **No cross-reference at all.** Just a bare open question.\n"
    r = lint_decisions(bad)
    assert len(r.open_items_missing_location) == 1
    assert "No cross-reference" in r.open_items_missing_location[0]
    assert not r.ok


def test_no_open_section_is_clean():
    r = lint_decisions(
        "# Decisions\n\n## Display\n\n| # | Decision | Reasoning |\n|---|---|---|\n| 1 | X | Y |\n"
    )
    assert r.ok


def test_other_tables_are_not_mistaken_for_decision_rows():
    text = GOOD + "\n| Pitch | Pixels |\n|---|---|\n| 1.4 mm | ~320 |\n"
    r = lint_decisions(text)
    assert r.numbers == (1, 2, 3)  # the extra table's rows aren't counted


@pytest.mark.icarus_corpus
def test_against_real_icarus_decisions_md(icarus):
    text = (icarus / "docs" / "decisions.md").read_text()
    r = lint_decisions(text)
    # Numbering discipline holds on the real file even where the Open
    # list doesn't yet - a real, honest finding, not a bug in the linter.
    assert r.numbering_gaps == ()
