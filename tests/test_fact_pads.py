from kforge.model import Land, Part
from kforge.model.rotation_match import fact_pads


def _land(number, x, layers, pad_type="smd"):
    return Land(
        number=number,
        x_mm=x,
        y_mm=0.0,
        size_x_mm=1.0,
        size_y_mm=1.0,
        shape="rect",
        pad_type=pad_type,
        layers=layers,
    )


def test_paste_only_apertures_are_not_pads():
    """dyad.ink Rev B splits U2's and U11's stencil out into unnumbered
    F.Paste-only apertures over the copper Rev A pastes whole. The part lands
    on the same copper either way, so its fact pads are the same."""
    copper = (
        _land("1", -1.0, ("F.Cu", "F.Mask")),
        _land("2", 1.0, ("F.Cu", "F.Mask")),
    )
    rev_a = Part(ref="U2", side="F", lands=copper)
    rev_b = Part(
        ref="U2",
        side="F",
        lands=(*copper, _land("", -1.0, ("F.Paste",)), _land("", 1.0, ("F.Paste",))),
    )
    assert fact_pads(rev_b) == fact_pads(rev_a)


def test_holes_and_pasted_copper_stay():
    """An unnumbered mounting hole is still part of the land pattern, and a
    copper pad that also carries paste is still a pad."""
    lands = (
        _land("1", -1.0, ("F.Cu", "F.Paste", "F.Mask")),
        _land("", 3.0, ("*.Cu", "*.Mask"), pad_type="np_thru_hole"),
        _land("", 5.0, ("*.Mask",), pad_type="np_thru_hole"),
        _land("2", 1.0, ()),
    )
    pads = fact_pads(Part(ref="J1", side="F", lands=lands))
    assert [(n, x) for n, x, _ in pads] == [
        ("1", -1.0),
        ("", 3.0),
        ("", 5.0),
        ("2", 1.0),
    ]
