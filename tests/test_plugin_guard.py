"""The plugin's PreToolUse guard (hooks/guard.py) refuses the three edits
that the old hookify rules refused, and allows everything else."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / "hooks" / "guard.py"


def run_guard(payload) -> subprocess.CompletedProcess:
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(GUARD)],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def decision(tool: str, tool_input: dict) -> str | None:
    """'deny' with a reason, or None when the guard allows the call."""
    r = run_guard(
        {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
    )
    assert r.returncode == 0, r.stderr
    if not r.stdout.strip():
        return None
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecisionReason"]
    return out["permissionDecision"]


@pytest.mark.parametrize(
    "tool,tool_input",
    [
        (
            "Edit",
            {"file_path": "/b/main.kicad_pcb", "old_string": "a", "new_string": "b"},
        ),
        ("Write", {"file_path": "main.kicad_pcb", "content": "(kicad_pcb)"}),
        ("MultiEdit", {"file_path": "x/y.kicad_pcb", "edits": [{"new_string": "z"}]}),
    ],
)
def test_refuses_board_text_edits(tool, tool_input):
    assert decision(tool, tool_input) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "sed -i 's/(width 0.25)/(width 0.4)/' main.kicad_pcb",
        "sed -i '' -e 's/a/b/' pcb/main.kicad_pcb",
        "cd pcb && sed -i.bak s/a/b/ main.kicad_pcb",
        "sed -E -i 's/a/b/' main.kicad_pcb",
        "perl -pi -e 's/a/b/' main.kicad_pcb",
        "awk -i inplace '{print}' main.kicad_pcb",
        "cat fixed.txt > main.kicad_pcb",
        'echo "(via)" >> "my board.kicad_pcb"',
        "python3 rewrite.py < main.kicad_pcb | tee main.kicad_pcb",
        "ls\nsed -i s/a/b/ main.kicad_pcb",
        "LC_ALL=C sed -i s/a/b/ main.kicad_pcb",
        "sudo perl -pi -e s/a/b/ main.kicad_pcb",
    ],
)
def test_refuses_board_text_edits_from_the_shell(command):
    """The same edit made with a shell command instead of the Edit tool:
    an agent refused one way reaches for the other."""
    assert decision("Bash", {"command": command}) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "sed -n '1,20p' main.kicad_pcb",
        "grep -c '(via' main.kicad_pcb",
        "kforge board route --pcb main.kicad_pcb",
        "cp -f main.kicad_pcb backup.kicad_pcb",
        "kicad-cli pcb drc main.kicad_pcb > drc.txt",
        "sed -i s/a/b/ notes.md && kforge gate --stage layout --pcb main.kicad_pcb",
        "git checkout -- main.kicad_pcb",
        "python3 widen.py main.kicad_pcb",
        "perl -ne 'print if /via/' main.kicad_pcb",
    ],
)
def test_allows_shell_commands_that_only_read_or_go_through_pcbnew(command):
    assert decision("Bash", {"command": command}) is None


def test_allows_editing_other_files():
    assert (
        decision("Edit", {"file_path": "notes.md", "new_string": "kicad_pcb"}) is None
    )
    assert decision("Write", {"file_path": "main.kicad_pcb.md", "content": "x"}) is None


def test_refuses_gerber_export_without_layers():
    cmd = "kicad-cli pcb export gerbers -o out/ main.kicad_pcb"
    assert decision("Bash", {"command": cmd}) == "deny"


def test_allows_gerber_export_with_layers_and_other_commands():
    cmd = "kicad-cli pcb export gerbers --layers F.Cu,B.Cu -o out/ main.kicad_pcb"
    assert decision("Bash", {"command": cmd}) is None
    assert (
        decision("Bash", {"command": "kicad-cli pcb export drill main.kicad_pcb"})
        is None
    )
    assert decision("Bash", {"command": "ls"}) is None


def test_refuses_value_change_without_lcsc():
    edit = {"file_path": "s.kicad_sch", "new_string": '(property "Value" "10k"'}
    assert decision("Edit", edit) == "deny"
    multi = {
        "file_path": "s.kicad_sch",
        "edits": [{"new_string": '(property "Value" "10k"'}, {"new_string": "x"}],
    }
    assert decision("MultiEdit", multi) == "deny"


def test_allows_value_change_with_lcsc_or_a_library_symbol():
    with_lcsc = '(property "Value" "10k")\n(property "LCSC" "C25744")'
    assert (
        decision("Edit", {"file_path": "s.kicad_sch", "new_string": with_lcsc}) is None
    )
    lib_symbol = '(symbol "R" (pin_names (offset 0)) (property "Value" "R")'
    assert (
        decision("Edit", {"file_path": "s.kicad_sch", "new_string": lib_symbol}) is None
    )


def test_ignores_tools_it_does_not_guard():
    assert decision("Read", {"file_path": "main.kicad_pcb"}) is None


@pytest.mark.parametrize("stdin", ["", "not json", "[]", '{"tool_input": "x"}'])
def test_unreadable_input_fails_open(stdin):
    """A broken guard must not block every tool call in the session."""
    r = run_guard(stdin)
    assert r.returncode in (0, 1)
    assert "deny" not in r.stdout


def test_hooks_json_runs_the_guard_on_guarded_tools():
    config = json.loads((ROOT / "hooks" / "hooks.json").read_text())
    (entry,) = config["hooks"]["PreToolUse"]
    assert set(entry["matcher"].split("|")) == {"Bash", "Edit", "Write", "MultiEdit"}
    (hook,) = entry["hooks"]
    assert "${CLAUDE_PLUGIN_ROOT}/hooks/guard.py" in hook["command"]
