from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from kforge import ForgeError
from kforge.report.board_diff import (
    _A_COLOR,
    _B_COLOR,
    _BOTH_COLOR,
    diff_images,
)


def _img(pixels):
    """pixels: list of rows of 0 (white/no ink) or 1 (black/ink)."""
    h = len(pixels)
    w = len(pixels[0])
    img = Image.new("L", (w, h), 255)
    px = img.load()
    for y, row in enumerate(pixels):
        for x, v in enumerate(row):
            px[x, y] = 0 if v else 255
    return img


def test_identical_images_have_zero_changed_fraction():
    a = _img([[1, 0], [0, 1]])
    b = _img([[1, 0], [0, 1]])
    d = diff_images(a, b, "F.Cu")
    assert d.changed_fraction == 0.0


def test_ink_only_in_a_counts_as_changed():
    a = _img([[1, 0]])
    b = _img([[0, 0]])
    d = diff_images(a, b, "F.Cu")
    assert d.changed_fraction == 0.5


def test_ink_only_in_b_counts_as_changed():
    a = _img([[0, 0]])
    b = _img([[1, 0]])
    d = diff_images(a, b, "F.Cu")
    assert d.changed_fraction == 0.5


def test_output_image_colors_a_only_b_only_and_both_distinctly():
    a = _img([[1, 1, 0]])
    b = _img([[1, 0, 1]])
    d = diff_images(a, b, "F.Cu")
    from io import BytesIO

    out = Image.open(BytesIO(d.png_bytes)).convert("RGB")
    assert out.getpixel((0, 0)) == _BOTH_COLOR  # ink in both
    assert out.getpixel((1, 0)) == _A_COLOR  # ink only in a
    assert out.getpixel((2, 0)) == _B_COLOR  # ink only in b


def test_size_mismatch_raises_forge_error_not_bare_value_error():
    # ForgeError, so main() prints it and exits 2 instead of tracebacking
    # out with exit 1 - which is the "layers changed" code.
    a = _img([[1, 1]])
    b = _img([[1, 1, 1]])
    with pytest.raises(ForgeError, match="size mismatch"):
        diff_images(a, b, "F.Cu")


def test_export_svg_forces_black_and_white(monkeypatch, tmp_path):
    """Without it, ink detection depends on whatever color theme the machine's
    PCB editor happens to be set to - a light theme renders no ink at all and
    the diff silently reports zero change."""
    from kforge import kicad

    calls: list[list[str]] = []
    out = tmp_path / "a.svg"

    def fake_run(args):
        calls.append(args)
        out.write_text("<svg/>")

    monkeypatch.setattr(kicad, "_run", fake_run)
    kicad.export_svg(tmp_path / "b.kicad_pcb", "F.Cu", out)
    assert "--black-and-white" in calls[0]


def _fake_plot_run(tmp_path, calls, *, plotted_names, stdout_template):
    """A stand-in for kicad._run that writes the files it claims to plot."""

    def fake_run(args):
        calls.append(args)
        written = []
        if "--mode-multi" in args:
            for name in plotted_names:
                p = tmp_path / "out" / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("<svg/>")
                written.append(p)
        else:
            p = Path(args[args.index("-o") + 1])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("<svg/>")
            written.append(p)
        return SimpleNamespace(
            stdout="".join(stdout_template.format(path=p) for p in written)
        )

    return fake_run


def test_export_svgs_plots_every_layer_in_one_run(monkeypatch, tmp_path):
    from kforge import kicad

    calls: list[list[str]] = []
    # kicad-cli names mode-multi files after the user-visible layer name, not
    # the file-format name it takes as input: F.SilkS lands in F_Silkscreen.
    monkeypatch.setattr(
        kicad,
        "_run",
        _fake_plot_run(
            tmp_path,
            calls,
            plotted_names=["b-F_Silkscreen.svg", "b-F_Cu.svg"],
            stdout_template="Plotted to '{path}'.\n",
        ),
    )
    paths = kicad.export_svgs(
        tmp_path / "b.kicad_pcb", ["F.SilkS", "F.Cu"], tmp_path / "out"
    )

    assert len(calls) == 1
    assert "--mode-multi" in calls[0]
    assert "F.SilkS,F.Cu" in calls[0]
    # In request order, so the caller can pair each image with its layer.
    assert [p.name for p in paths] == ["b-F_Silkscreen.svg", "b-F_Cu.svg"]


def test_export_svgs_falls_back_to_one_run_per_layer_when_output_is_unparsable(
    monkeypatch, tmp_path
):
    """A localized kicad-cli translates "Plotted to", and the filenames can't be
    predicted from the layer names - so rather than risk pairing an image with
    the wrong layer, plot them one at a time to paths we chose ourselves."""
    from kforge import kicad

    calls: list[list[str]] = []
    monkeypatch.setattr(
        kicad,
        "_run",
        _fake_plot_run(
            tmp_path,
            calls,
            plotted_names=["b-F_Silkscreen.svg", "b-F_Cu.svg"],
            stdout_template="Getekend naar '{path}'.\n",
        ),
    )
    paths = kicad.export_svgs(
        tmp_path / "b.kicad_pcb", ["F.SilkS", "F.Cu"], tmp_path / "out"
    )

    assert [p.name for p in paths] == ["F_SilkS.svg", "F_Cu.svg"]
    assert all(p.exists() for p in paths)
    assert [a for a in calls[1:] if "--mode-single" not in a] == []
    assert len(calls) == 3  # the mode-multi attempt, then one run per layer


def test_changed_area_is_reported_in_mm2_at_the_plot_resolution():
    """Gates threshold on area, not pixel count: a fresh pour's tessellation
    noise is a fixed physical size, so it scales with DPI while an area
    threshold doesn't."""
    from kforge.report.board_diff import _DPI, LayerDiff

    one_px_mm2 = (25.4 / _DPI) ** 2
    assert LayerDiff("F.Cu", 1, 100, b"").changed_mm2 == pytest.approx(one_px_mm2)
    assert LayerDiff("F.Cu", 1000, 100, b"").changed_mm2 == pytest.approx(
        1000 * one_px_mm2
    )


def test_changed_fraction_still_reads_off_the_pixel_counts():
    from kforge.report.board_diff import LayerDiff

    assert LayerDiff("F.Cu", 25, 100, b"").changed_fraction == 0.25


def test_diff_refill_plots_the_same_board_stored_and_refilled(monkeypatch, tmp_path):
    """The staleness question: does the fill saved in the file still match what
    a fresh pour produces. Same board both times - only --check-zones differs."""
    from kforge.report import board_diff

    calls = []

    def fake_export(pcb, layers, out_dir, *, check_zones=False):
        calls.append((Path(pcb).name, list(layers), check_zones))
        return [tmp_path / f"{la}.svg" for la in layers]

    monkeypatch.setattr(board_diff, "export_svgs", fake_export)
    monkeypatch.setattr(
        board_diff, "_rasterize", lambda svg, dpi=None: Image.new("L", (2, 1), 255)
    )
    board_diff.diff_refill(tmp_path / "b.kicad_pcb", ["F.Cu"])

    assert [c[0] for c in calls] == ["b.kicad_pcb", "b.kicad_pcb"]
    assert sorted(c[2] for c in calls) == [False, True]


def test_export_svgs_passes_check_zones_through(monkeypatch, tmp_path):
    from kforge import kicad

    calls: list[list[str]] = []
    monkeypatch.setattr(
        kicad,
        "_run",
        _fake_plot_run(
            tmp_path,
            calls,
            plotted_names=["b-F_Cu.svg"],
            stdout_template="Plotted to '{path}'.\n",
        ),
    )
    kicad.export_svgs(
        tmp_path / "b.kicad_pcb", ["F.Cu"], tmp_path / "out", check_zones=True
    )
    assert "--check-zones" in calls[0]


def test_export_svgs_does_not_check_zones_by_default(monkeypatch, tmp_path):
    """Refilling changes what gets plotted, so the pixel diff between two
    revisions must not silently do it."""
    from kforge import kicad

    calls: list[list[str]] = []
    monkeypatch.setattr(
        kicad,
        "_run",
        _fake_plot_run(
            tmp_path,
            calls,
            plotted_names=["b-F_Cu.svg"],
            stdout_template="Plotted to '{path}'.\n",
        ),
    )
    kicad.export_svgs(tmp_path / "b.kicad_pcb", ["F.Cu"], tmp_path / "out")
    assert "--check-zones" not in calls[0]


def test_parse_layers_strips_whitespace_and_drops_empties():
    from kforge.cli import _parse_layers

    assert _parse_layers("F.Cu, B.Cu ,") == ("F.Cu", "B.Cu")


def test_parse_layers_defaults_when_not_given():
    from kforge.cli import _DEFAULT_DIFF_LAYERS, _parse_layers

    assert _parse_layers(None) == _DEFAULT_DIFF_LAYERS


def test_parse_layers_rejects_an_all_empty_list():
    from kforge.cli import _parse_layers

    with pytest.raises(ForgeError, match="--layers"):
        _parse_layers(" , ")


def test_tiny_change_is_not_printed_as_zero_percent():
    """The command exits 1 on a single differing pixel, so a fraction that
    rounds to 0.0% must not print as if the layers were identical."""
    from kforge.cli import _format_changed_pct

    assert _format_changed_pct(0.0).strip() == "0.0%"
    assert _format_changed_pct(1e-7).strip() == "<0.1%"
    assert _format_changed_pct(0.127).strip() == "12.7%"


@pytest.mark.corpus
@pytest.mark.kicad
def test_corpus_t45_v5_to_v6_real_diff(t45, t45_v5):
    from kforge.report.board_diff import diff_layer

    d = diff_layer(t45_v5, t45 / "EnlargerTimerv6.0.kicad_pcb", "F.Cu")
    assert d.layer == "F.Cu"
    assert 0.0 < d.changed_fraction < 1.0  # real, bounded change - not noise
    assert d.png_bytes[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.corpus
@pytest.mark.kicad
def test_corpus_multi_layer_diff_runs_kicad_once_per_revision(t45, t45_v5, monkeypatch):
    """The whole point of batching: two board loads for the run, not two per
    layer. Against real kicad-cli, since the layer-to-file pairing it depends
    on is kicad-cli's behaviour and no mock can vouch for it."""
    from kforge import kicad
    from kforge.report.board_diff import diff_layers

    v6 = t45 / "EnlargerTimerv6.0.kicad_pcb"
    real_run = kicad._run
    calls: list[list[str]] = []

    def counting_run(args):
        calls.append(args)
        return real_run(args)

    monkeypatch.setattr(kicad, "_run", counting_run)
    diffs = diff_layers(t45_v5, v6, ["F.Cu", "F.SilkS", "Edge.Cuts"])

    assert len(calls) == 2
    assert [d.layer for d in diffs] == ["F.Cu", "F.SilkS", "Edge.Cuts"]
    # Every layer really got its own image, and no two layers got the same one
    # (which is what a mispaired mode-multi filename would look like).
    assert len({d.png_bytes for d in diffs}) == 3
    assert all(0.0 < d.changed_fraction < 1.0 for d in diffs)

    # The pairing itself: F.Cu out of the three-layer batch must be the same
    # image as F.Cu plotted on its own, where there is nothing to mix up.
    from kforge.report.board_diff import diff_layer

    assert diffs[0].png_bytes == diff_layer(t45_v5, v6, "F.Cu").png_bytes


def _stub_design(copper):
    from kforge.model import Design, Stackup

    return Design(
        source=Path("x"), kind="pcb", stackup=Stackup(copper_layers=tuple(copper))
    )


def test_default_layers_cover_every_copper_layer_the_board_has():
    """The default used to be F.Cu,B.Cu plus silk and edge, which on a
    four-layer board silently skips the inner planes - the exact layers
    PCB-ZONEFILL exists to protect."""
    from kforge.cli import _diff_layer_plan

    four = _stub_design(["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])
    layers, note = _diff_layer_plan(four, four)
    assert layers[:4] == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    assert "F.SilkS" in layers and "Edge.Cuts" in layers
    assert note is None


def test_default_layers_use_only_copper_both_revisions_have():
    """Plotting a layer one revision doesn't have compares real copper against
    an empty page, which reads as "all of it changed" and means nothing."""
    from kforge.cli import _diff_layer_plan

    six = _stub_design(["F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "B.Cu"])
    four = _stub_design(["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])
    layers, note = _diff_layer_plan(six, four)
    assert "In3.Cu" not in layers and "In4.Cu" not in layers
    assert note is not None
    assert "6" in note and "4" in note  # says the stackups differ, and how


def test_layer_plan_falls_back_when_a_board_declares_no_stackup():
    from kforge.cli import _DEFAULT_DIFF_LAYERS, _diff_layer_plan

    layers, note = _diff_layer_plan(_stub_design([]), _stub_design([]))
    assert layers == _DEFAULT_DIFF_LAYERS
    assert note is not None
