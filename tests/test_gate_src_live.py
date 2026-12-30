import json
import time

import pytest

from kforge.gates.base import Context
from kforge.gates.src_live import FETCH_KEY, SrcLive

PCB = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))
  (footprint "R_0603" (layer "F.Cu") (at 0 0)
    (property "Reference" "R1") (property "LCSC" "C25804")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "R_0603" (layer "F.Cu") (at 5 0)
    (property "Reference" "R2") (property "LCSC" "C25804")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "X" (layer "F.Cu") (at 9 0)
    (property "Reference" "U1") (property "LCSC" "C404")
    (pad "1" smd rect (at 0 0) (size 1 1))))
"""


def _fetch_factory(stock_by_code):
    def fetch(url, body):
        kw = json.loads(body)["keyword"]
        items = (
            [
                {
                    "componentCode": kw,
                    "stockCount": stock_by_code[kw],
                    "componentLibraryType": "base",
                    "describe": "",
                }
            ]
            if kw in stock_by_code
            else []
        )
        return json.dumps({"code": 200, "data": {"componentPageInfo": {"list": items}}})

    return fetch


def test_src_live(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    fetch = _fetch_factory({"C25804": 73000})  # C404 not in catalogue
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["C404"]
    assert "checked live" in r.evidence


def test_src_live_zero_stock(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    fetch = _fetch_factory({"C25804": 0, "C404": 12})
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert any(f.key == "C25804" and "0 in stock" in f.detail for f in r.findings)


def test_src_live_queries_run_concurrently(tmp_path):
    """Independent per-part stock lookups must run in parallel, not one
    curl subprocess after another - a fetch that sleeps 50ms per call
    proves it: 6 sequential calls would take >=300ms, in parallel well
    under that."""
    lcscs = [f"C{n}" for n in range(6)]
    footprints = "\n".join(
        f'  (footprint "X" (layer "F.Cu") (at {i} 0)\n'
        f'    (property "Reference" "U{i}") (property "LCSC" "{lcsc}")\n'
        '    (pad "1" smd rect (at 0 0) (size 1 1)))'
        for i, lcsc in enumerate(lcscs)
    )
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        f'(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n{footprints})\n'
    )

    def slow_fetch(url, body):
        time.sleep(0.05)
        kw = json.loads(body)["keyword"]
        return json.dumps(
            {
                "code": 200,
                "data": {
                    "componentPageInfo": {
                        "list": [
                            {
                                "componentCode": kw,
                                "stockCount": 5,
                                "componentLibraryType": "base",
                                "describe": "",
                            }
                        ]
                    }
                },
            }
        )

    start = time.monotonic()
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: slow_fetch}))
    elapsed = time.monotonic() - start

    assert r.status == "pass"
    assert elapsed < 0.3  # 6 * 50ms sequential would be >=300ms


def test_src_live_flags_in_bom_part_with_no_lcsc(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "R_0603" (layer "F.Cu") (at 0 0)\n'
        '    (property "Reference" "R1") (property "Value" "10k")\n'
        '    (pad "1" smd rect (at 0 0) (size 1 1))))\n'
    )
    fetch = _fetch_factory({})
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert r.status == "fail"
    assert any(f.key == "R1" and "no LCSC" in f.detail for f in r.findings)


def test_src_live_does_not_flag_board_only_part_with_no_lcsc(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "MountingHole" (layer "F.Cu") (at 0 0)\n'
        "    (attr exclude_from_bom)\n"
        '    (property "Reference" "H1") (property "Value" "M2")\n'
        '    (pad "1" thru_hole circle (at 0 0) (size 2 2) (drill 2))))\n'
    )
    fetch = _fetch_factory({})
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert r.status == "pass"


def test_src_live_raw_exception_becomes_finding_not_crash(tmp_path):
    """A fetch that raises a raw (non-SourceError) exception - e.g. curl
    missing from PATH, or an injected fetch that doesn't pre-wrap
    its own errors - must not crash the gate run. It has to surface as a
    finding for the affected part, same as any other transport failure."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)

    def fetch(url, body):
        raise ConnectionError("curl not found")

    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert r.status == "fail"
    assert {f.key for f in r.findings} == {"unchecked:C25804", "unchecked:C404"}


def test_a_part_that_could_not_be_checked_says_so(tmp_path):
    """A failed lookup is not a stock answer; the finding must not read
    like one."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)

    def fetch(url, body):
        raise ConnectionError("reset")

    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert all("could not check" in f.detail for f in r.findings), r.findings


def test_a_web_page_for_an_answer_is_one_line_a_part(tmp_path):
    """The service limiting requests answers with its web page. Each part
    says so in a line; none of the page reaches the gate's output."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)

    def fetch(url, body):
        return '<!DOCTYPE html>\n<html lang="en">\n<head><script>x</script>'

    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert r.status == "fail"
    for f in r.findings:
        assert "could not check" in f.detail
        assert "\n" not in f.detail and "<" not in f.detail, f.detail


# --- a part that could not be checked is not a part that is out of stock
#
# Both were keyed on the part's number, so the accept recorded for a part
# with none on the shelf also passed every later run that never reached the
# catalogue for it.


def _only_c404_fails(url, body):
    if json.loads(body)["keyword"] == "C404":
        raise ConnectionError("reset")
    return _fetch_factory({"C25804": 0})(url, body)


def _accept(key, board=""):
    from kforge.gates.overrides import Override

    return Override(
        gate="SRC-LIVE", key=key, because="why", date="2026-12-08", board=board
    )


def _src_live(tmp_path, fetch, overrides=()):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    ctx = Context(
        repo=tmp_path, pcb=pcb, overrides=list(overrides), extras={FETCH_KEY: fetch}
    )
    return SrcLive().run(ctx)


def test_a_failed_lookup_has_a_key_of_its_own(tmp_path):
    r = _src_live(tmp_path, _only_c404_fails)
    assert sorted(f.key for f in r.findings) == ["C25804", "unchecked:C404"]


def test_an_accept_for_an_empty_shelf_does_not_cover_a_failed_lookup(tmp_path):
    r = _src_live(tmp_path, _only_c404_fails, [_accept("C25804"), _accept("C404")])
    assert r.status == "fail"
    assert [f.key for f in r.accepted] == ["C25804"]
    assert [f.key for f in r.findings] == ["unchecked:C404"]


def test_a_failed_lookup_cannot_be_accepted_under_its_own_key_either(tmp_path):
    r = _src_live(tmp_path, _only_c404_fails, [_accept("unchecked:C404")])
    assert r.status == "fail"
    assert "unchecked:C404" in [f.key for f in r.findings]
    assert r.accepted == []


def test_an_accept_is_not_called_dead_on_a_run_that_could_not_check_its_part(tmp_path):
    from kforge.gates import dead_overrides

    waiting, gone = _accept("C404", "."), _accept("C777", ".")
    r = _src_live(tmp_path, _only_c404_fails, [waiting, gone])
    assert [o.key for o in dead_overrides([waiting, gone], [r])] == ["C777"]


# --- the house a board goes to decides where stock is checked

MPN_PCB = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))
  (footprint "J" (layer "F.Cu") (at 0 0)
    (property "Reference" "J1") (property "LCSC" "C160403")
    (property "MPN" "SM03B-SRSS-TB(LF)(SN)")
    (pad "1" smd rect (at 0 0) (size 1 1)))
  (footprint "R" (layer "F.Cu") (at 5 0)
    (property "Reference" "R1")
    (pad "1" smd rect (at 0 0) (size 1 1))))
"""


def _mpn_house_ctx(tmp_path, fab):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(MPN_PCB)
    (tmp_path / "kforge.toml").write_text(f'[board]\nfab = "{fab}"\n')

    def fetch(url, body):
        raise AssertionError("an MPN-sourcing house must not query LCSC")

    return Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch})


def test_a_nextpcb_board_is_not_failed_on_lcsc_stock(tmp_path):
    """C160403 showed 0 at LCSC while Farnell, TME and
    Mouser held thousands of the same MPN, which is where NextPCB buys."""
    r = SrcLive().run(_mpn_house_ctx(tmp_path, "nextpcb"))
    assert [f.key for f in r.findings] == ["R1"]  # no MPN to buy it by
    assert "MPN" in r.findings[0].detail


def test_an_mpn_house_says_stock_was_not_checked(tmp_path):
    r = SrcLive().run(_mpn_house_ctx(tmp_path, "pcbway"))
    assert "PCBWay" in r.evidence and "not checked" in r.evidence


def test_a_board_with_no_house_is_checked_at_lcsc_as_before(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    (tmp_path / "kforge.toml").write_text("[board]\n")
    fetch = _fetch_factory({"C25804": 73000})
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert [f.key for f in r.findings] == ["C404"]


def test_every_fab_profile_says_how_it_buys_parts():
    from kforge.facts import fab_houses, load_fab_profile

    by = {h: load_fab_profile(h).parts_by for h in fab_houses()}
    assert by == {
        "aisler": "mpn",
        "aisler-hasl": "mpn",
        "eurocircuits": "mpn",
        "jlcpcb": "lcsc",
        "jlcpcb-flex": "lcsc",
        "nextpcb": "mpn",
        "nextpcb-flex": "mpn",
        "oshpark": "mpn",
        "pcbway": "mpn",
        "seeed": "mpn",
    }


# --- a part that is never fitted is never bought

UNFITTED = (
    PCB.replace(
        '(footprint "X" (layer "F.Cu") (at 9 0)',
        '(footprint "X" (layer "F.Cu") (at 9 0) (attr smd dnp exclude_from_pos_files)',
    )
    + ""
)


def test_an_unfitted_part_is_not_checked_for_stock(tmp_path):
    """U1 is do-not-populate and not in LCSC's catalogue. board fab leaves it
    out of the BOM, so the gate has no business failing on it."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(UNFITTED)
    fetch = _fetch_factory({"C25804": 73000})
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert r.status == "pass", [f.detail for f in r.findings]


def test_an_unfitted_part_needs_no_part_number(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(UNFITTED.replace(' (property "LCSC" "C404")', ""))
    fetch = _fetch_factory({"C25804": 73000})
    r = SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))
    assert r.status == "pass", [f.detail for f in r.findings]


def test_an_unfitted_part_needs_no_rotation_fact(tmp_path):
    from kforge.facts import rotation_coverage
    from kforge.model.from_pcb import load_pcb

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(UNFITTED)
    covered, missing = rotation_coverage(load_pcb(pcb))
    assert "U1" not in covered and "U1" not in missing


# Stock depth (7xx.30). Maintainer's decision, 2026-12-28: with [board]
# build_qty, a part fails when the shelf holds fewer than the build needs.


def _build(tmp_path, stock_by_code, qty=None, fab=None):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(PCB)
    lines = ["[board]"]
    if fab is not None:
        lines.append(f'fab = "{fab}"')
    if qty is not None:
        lines.append(f"build_qty = {qty}")
    (tmp_path / "kforge.toml").write_text("\n".join(lines) + "\n")
    fetch = _fetch_factory(stock_by_code)
    return SrcLive().run(Context(repo=tmp_path, pcb=pcb, extras={FETCH_KEY: fetch}))


def test_a_shelf_short_of_the_build_fails(tmp_path):
    """R1 and R2 share C25804: a build of 50 needs 100 of it."""
    r = _build(tmp_path, {"C25804": 99, "C404": 50}, qty=50)
    assert [f.key for f in r.findings] == ["C25804"]
    detail = r.findings[0].detail
    for said in ("99 in stock", "100", "build of 50", "R1, R2"):
        assert said in detail, said
    assert "for a build of 50" in r.evidence


def test_a_shelf_that_covers_the_build_passes(tmp_path):
    r = _build(tmp_path, {"C25804": 100, "C404": 50}, qty=50)
    assert r.status == "pass", r.findings


# Maintainer's decision, 2026-12-30, in place of "any stock passes": with no
# build_qty the shelf must hold one board's worth. T45 6.2 passed with 1 of a
# discontinued LED on the shelf and 4 of it on the board.


def test_without_a_build_qty_a_shelf_short_of_one_board_fails(tmp_path):
    r = _build(tmp_path, {"C25804": 1, "C404": 1})
    assert [f.key for f in r.findings] == ["C25804"]
    assert r.findings[0].detail == (
        "C25804: 1 in stock, and one board needs 2 (R1, R2)"
    )


def test_without_a_build_qty_one_boards_worth_passes_and_the_evidence_says_so(tmp_path):
    r = _build(tmp_path, {"C25804": 2, "C404": 1})
    assert r.status == "pass", r.findings
    assert "for one board" in r.evidence and "build_qty" in r.evidence


@pytest.mark.parametrize("value", ["0", "-3", "2.5", '"50"', "true"])
def test_a_build_qty_that_is_not_a_count_is_refused(tmp_path, value):
    from kforge import ForgeError

    with pytest.raises(ForgeError, match="build_qty"):
        _build(tmp_path, {"C25804": 1, "C404": 1}, qty=value)
