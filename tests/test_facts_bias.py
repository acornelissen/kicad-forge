"""DC-bias curve facts: what a ceramic capacitor keeps at a voltage."""

import pytest

from kforge import ForgeError
from kforge.facts.bias import load_bias_facts, read_bias_fact
from kforge.facts.identity import PartKey

CURVE = """manufacturer = "ACME"
mpn = "CAP106"
lcsc = "C1525"
source = "ACME CAP106 DC-bias curve, 25 C"
verified_on = "2026-12-17"
points = [[0, 10.0], [3.3, 4.0], [5.0, 2.5]]
"""


def _write(tmp_path, text, name="ACME__CAP106.toml"):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_the_curve_is_read_on_the_line_between_its_points(tmp_path):
    fact = read_bias_fact(_write(tmp_path, CURVE))
    assert fact.uf_at(0) == 10.0
    assert fact.uf_at(3.3) == pytest.approx(4.0)
    assert fact.uf_at(4.15) == pytest.approx(3.25)
    assert fact.uf_at(-3.3) == pytest.approx(4.0)  # the sign is the board's
    assert fact.top_volts == 5.0


def test_nothing_is_guessed_past_the_last_point(tmp_path):
    assert read_bias_fact(_write(tmp_path, CURVE)).uf_at(5.01) is None


@pytest.mark.parametrize(
    ("points", "says"),
    [
        ("[[0, 10.0]]", "points = "),
        ("[[1, 10.0], [3.3, 4.0]]", "starts at 0 V"),
        ("[[0, 10.0], [3.3, 4.0], [3.3, 3.0]]", "must rise"),
        ("[[0, 10.0], [3.3, 0]]", "above 0"),
        ('[[0, "10"], [3.3, 4.0]]', "points = "),
        ("[[0, 10.0, 1], [3.3, 4.0]]", "points = "),
    ],
)
def test_a_curve_written_wrong_is_refused(tmp_path, points, says):
    text = CURVE.replace("[[0, 10.0], [3.3, 4.0], [5.0, 2.5]]", points)
    with pytest.raises(ForgeError, match=says):
        read_bias_fact(_write(tmp_path, text))


@pytest.mark.parametrize("key", ["manufacturer", "mpn", "source", "verified_on"])
def test_a_curve_says_where_it_came_from(tmp_path, key):
    text = "\n".join(line for line in CURVE.splitlines() if not line.startswith(key))
    with pytest.raises(ForgeError, match=f"needs {key}"):
        read_bias_fact(_write(tmp_path, text))


def test_a_curve_is_filed_under_its_own_part(tmp_path):
    with pytest.raises(ForgeError, match="name it ACME__CAP106.toml"):
        read_bias_fact(_write(tmp_path, CURVE, name="ACME__CAP107.toml"))


def test_a_repo_curve_filed_by_lcsc_number_is_still_read(tmp_path):
    old = CURVE.replace('manufacturer = "ACME"\n', "")
    fact = read_bias_fact(_write(tmp_path, old, name="C1525.toml"))
    assert fact.ident.legacy and fact.ident.lcsc == "C1525"
    assert fact.ident.stem == "C1525"


def test_a_repo_s_curve_stands_in_for_the_shipped_one(tmp_path):
    folder = tmp_path / "kforge.facts" / "bias"
    folder.mkdir(parents=True)
    _write(folder, CURVE)
    assert load_bias_facts(tmp_path)[PartKey("ACME", "CAP106")].ident.lcsc == "C1525"
