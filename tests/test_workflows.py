"""The reusable gate workflow other repos call.

It runs with the calling repo's token and is handed values the caller
chose. These hold it to the least it needs.
"""

from pathlib import Path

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
