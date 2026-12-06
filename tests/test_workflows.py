"""The reusable gate workflow other repos call.

It runs with the calling repo's token and is handed values the caller
chose. These hold it to the least it needs.
"""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / ".github" / "workflows" / "gate.yml"


def _workflow() -> dict:
    return yaml.safe_load(GATE.read_text())


def _steps() -> list[dict]:
    return _workflow()["jobs"]["gate"]["steps"]


def test_the_token_can_only_read():
    assert _workflow()["permissions"] == {"contents": "read"}


def test_no_checkout_leaves_the_token_on_disk():
    checkouts = [s for s in _steps() if "actions/checkout" in s.get("uses", "")]
    assert len(checkouts) == 2
    for step in checkouts:
        assert step["with"]["persist-credentials"] is False, step["name"]


def test_no_input_is_pasted_into_a_shell_script():
    """`${{ inputs.x }}` inside run: is replaced before the shell reads the
    script, so a value holding `; rm -rf` runs. Inputs go through env."""
    for step in _steps():
        assert "${{" not in step.get("run", ""), step.get("name")


def test_every_action_is_pinned_to_a_commit():
    for step in _steps():
        uses = step.get("uses")
        if uses:
            ref = uses.split("@", 1)[1]
            assert len(ref) == 40 and set(ref) <= set("0123456789abcdef"), uses


# --- the documented way to call it names the release this tree is


def _pins(text: str) -> set[str]:
    called = re.findall(r"workflows/gate\.yml@(\S+)", text)
    installed = re.findall(r"kforge-ref: (\S+)", text)
    return set(called) | set(installed)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        ".github/workflows/gate.yml",
        "examples/qwiic-power/.github/workflows/kforge-gate.yml",
    ],
)
def test_every_documented_call_pins_this_release(path):
    """A caller pinned to `main` gets whatever landed today; one pinned to a
    tag that is not this tree's version is copying a stale example. The
    workflow ref and the kforge it installs must also be the same release."""
    from kforge import __version__

    header = (ROOT / path).read_text().split("\non:\n  workflow_call", 1)[0]
    assert _pins(header) == {f"v{__version__}"}


def test_a_new_board_pins_the_release_that_made_it(tmp_path):
    from kforge import __version__
    from kforge.scaffold import new_board

    new_board(tmp_path / "blinky")
    made = (tmp_path / "blinky/.github/workflows/kforge-gate.yml").read_text()
    assert _pins(made) == {f"v{__version__}"}
    assert made.count(f"gate.yml@v{__version__}") == made.count("kforge-ref:") == 3
