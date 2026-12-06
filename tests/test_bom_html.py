from pathlib import Path

from kforge.model import BoardOutline, Design, Land, Part
from kforge.report.bom_html import render_bom_html

_DEFAULT_OUTLINE = BoardOutline(0, 0, 50, 30)
_UNSET = object()


def _design(parts, outline=_UNSET):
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
