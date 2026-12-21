from pathlib import Path
from typing import Any

from kforge.model import BoardOutline, Design, Land, Part
from kforge.report.bom_html import render_bom_html
from tests.typing_helpers import must

_DEFAULT_OUTLINE = BoardOutline(0, 0, 50, 30)
_UNSET = object()


def _design(parts, outline: Any = _UNSET):
    d = Design(
        source=Path("b.kicad_pcb"),
        kind="pcb",
        outline=_DEFAULT_OUTLINE if outline is _UNSET else outline,
    )
    for p in parts:
        d.parts[p.ref] = p
    return d


def _r0402(ref, value, side="F", x=0.0, y=0.0, rot=0.0, in_bom=True, lcsc=None):
    return Part(
        ref=ref,
        value=value,
        lcsc=lcsc,
        footprint="myproj:R_0402",
        x_mm=x,
        y_mm=y,
        rotation_deg=rot,
        side=side,
        in_bom=in_bom,
        lands=(
            Land(
                number="1",
                x_mm=-0.5,
                y_mm=0,
                size_x_mm=0.5,
                size_y_mm=0.6,
                shape="rect",
            ),
            Land(
                number="2", x_mm=0.5, y_mm=0, size_x_mm=0.5, size_y_mm=0.6, shape="rect"
            ),
        ),
    )


def test_groups_identical_parts_together():
    d = _design([_r0402("R1", "10k"), _r0402("R2", "10k"), _r0402("R3", "4k7")])
    html = render_bom_html(d)
    # 10k group carries both refs in one row, 4k7 is separate
    assert "R1, R2" in html or "R1,R2" in html.replace(" ", "")
    assert "4k7" in html


def test_natural_ref_sort_r2_before_r10():
    d = _design([_r0402("R10", "10k"), _r0402("R2", "10k"), _r0402("R1", "10k")])
    html = render_bom_html(d)
    table = html.split("<tbody>")[1]
    assert table.index("R1,") < table.index("R2,") < table.index("R10")


def test_excludes_not_in_bom_parts_from_bom_table_but_still_draws_them():
    d = _design([_r0402("R1", "10k"), _r0402("MH1", "MountingHole", in_bom=False)])
    html = render_bom_html(d)
    assert "MountingHole" not in html.split("<svg")[0]  # not in the BOM table text
    assert 'data-ref="MH1"' in html  # still drawn on the board


def test_every_part_gets_a_data_ref_element():
    d = _design([_r0402("R1", "10k"), _r0402("U1", "MCU", side="B")])
    html = render_bom_html(d)
    assert 'data-ref="R1"' in html
    assert 'data-ref="U1"' in html


def test_no_external_resources_self_contained():
    d = _design([_r0402("R1", "10k")])
    html = render_bom_html(d)
    assert "http://" not in html
    assert "https://" not in html
    assert "<script src=" not in html
    assert "<link " not in html


def test_empty_design_still_renders_valid_looking_html():
    d = _design([])
    html = render_bom_html(d)
    assert html.strip().startswith("<!doctype html>")
    assert "</html>" in html


def test_part_with_no_lands_does_not_crash():
    d = _design([Part(ref="MH1", value="MountingHole", footprint="x:y", lands=())])
    html = render_bom_html(d)
    assert 'data-ref="MH1"' in html


def test_missing_outline_falls_back_to_part_bounding_box():
    d = _design([_r0402("R1", "10k", x=10, y=10)], outline=None)
    html = render_bom_html(d)
    assert 'data-ref="R1"' in html


# --- usable without a mouse, and without telling colours apart (WCAG 2.2 AA)


def _sample():
    """R1 and R2 share a row on top; C1 is alone on the back."""
    return _design(
        [
            _r0402("R1", "10k", x=5, y=5),
            _r0402("R2", "10k", x=8, y=5),
            _r0402("C1", "100n", side="B", x=12, y=9),
        ]
    )


def _contrast(fg: str, bg: str) -> float:
    def luminance(colour: str) -> float:
        channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    hi, lo = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _rule(css: str, selector: str) -> str:
    """The declarations of the one rule with exactly this selector."""
    import re

    found = re.findall(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert len(found) == 1, (selector, found)
    return found[0]


def _colour(declarations: str, prop: str = "color") -> str:
    import re

    return must(
        re.search(rf"(?:^|;|\s){prop}\s*:[^;]*?(#[0-9a-fA-F]{{6}})", declarations)
    ).group(1)


def _style(html: str) -> str:
    return html.split("<style>", 1)[1].split("</style>", 1)[0]


def test_a_row_ticked_as_placed_is_still_readable():
    """Text on white needs 4.5:1. The placed rows were #999, about 2.8:1."""
    placed = _rule(_style(render_bom_html(_sample())), "tr.placed td")
    assert _contrast(_colour(placed), "#ffffff") >= 4.5
    assert "line-through" in placed  # and not by colour alone


def test_each_row_has_a_button_to_show_its_parts_on_the_board():
    """Selecting a row was a mouse click on the row. A real button takes
    the keyboard, says what it does, and says whether it is on."""
    import re

    html = render_bom_html(_sample())
    buttons = re.findall(r"<button[^>]*>", html)
    rows = html.count("<tr data-refs=")
    assert rows and len(buttons) == rows
    for tag in buttons:
        assert 'type="button"' in tag and 'aria-pressed="false"' in tag
    # The visible text is part of the name a speech user would say.
    assert re.search(
        r'aria-label="R1, R2: show on the board"[^>]*>R1, R2</button>', html
    )
    assert "tabindex" not in html  # nothing made focusable by hand


def test_keyboard_focus_is_visible_and_not_hidden_under_the_sticky_header():
    css = _style(render_bom_html(_sample()))
    focus = _rule(css, ":focus-visible")
    assert "outline:" in focus and "outline: none" not in css and "outline:0" not in css
    assert _contrast(_colour(focus, "outline"), "#ffffff") >= 3
    assert "scroll-margin-top" in css


def test_selected_and_highlighted_parts_differ_by_more_than_colour():
    css = _style(render_bom_html(_sample()))
    selected = _rule(css, ".fp.selected rect, .fp.selected ellipse")
    highlight = _rule(css, ".fp.highlight rect, .fp.highlight ellipse")
    # Pointed at is dashed, chosen is solid; a part that is both reads as chosen.
    assert "stroke-dasharray: 0.3 0.2" in highlight
    assert "stroke-dasharray: none" in selected
    assert css.index(".fp.highlight rect") < css.index(".fp.selected rect")
    assert "stroke-width" in selected and "stroke-width" in highlight
    # and the selected row is marked by more than its background
    assert "box-shadow" in _rule(css, "tr.row-selected td:first-child")


def test_each_board_drawing_has_a_name_and_the_filter_a_visible_label():
    import re

    html = render_bom_html(_sample())
    svgs = re.findall(r"<svg[^>]*>", html)
    assert len(svgs) == 2
    assert all('role="img"' in s and "aria-label=" in s for s in svgs)
    assert 'aria-label="Top side of the board: 2 parts"' in svgs[0]
    assert 'aria-label="Bottom side of the board: 1 part"' in svgs[1]
    assert re.search(r'<label for="search">[^<]+</label>', html)
    assert 'aria-live="polite"' in html  # the count the filter leaves is announced


def test_controls_have_a_boundary_you_can_see_and_a_target_you_can_hit():
    css = _style(render_bom_html(_sample()))
    assert _contrast(_colour(_rule(css, "#search"), "border"), "#ffffff") >= 3
    assert "min-height: 24px" in _rule(css, "button.locate")
    assert "width: 20px" in _rule(css, "input[type=checkbox]")


def test_a_footprint_is_found_without_building_a_selector_from_its_name():
    """A reference goes into no selector string unescaped."""
    script = render_bom_html(_sample()).split("<script>", 1)[1]
    assert "data-refs~=" not in script
    assert script.count("CSS.escape(") == script.count("[data-ref=")


def test_the_count_is_written_as_a_person_would():
    html = render_bom_html(_sample())
    assert "<p>3 parts in 2 rows.</p>" in html
    assert "<p>1 part in 1 row.</p>" in render_bom_html(_design([_r0402("R1", "10k")]))
