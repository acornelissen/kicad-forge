"""PreToolUse guard for the kicad-forge Claude Code plugin.

Refuses three edits that have cost real boards, before the tool runs:

- text edits of a .kicad_pcb (board files change only through pcbnew)
- `kicad-cli pcb export gerbers` without an explicit --layers list
- a schematic Value change that leaves the LCSC part number behind

Claude Code passes the tool call as JSON on stdin. To refuse it, this prints
a PreToolUse "deny" decision with the reason, which Claude reads. Anything
else, including input it cannot parse, is allowed: a guard that crashes must
not lock up every tool call in the session.

Standard library only, and Python 3.9 or later, so it runs under whatever
`python3` is on PATH without kforge installed.
"""

from __future__ import annotations

import json
import re
import sys

GERBER_EXPORT = re.compile(r"kicad-cli\s+pcb\s+export\s+gerbers")

PCB_TEXT_EDIT = (
    "Blocked: text-editing a .kicad_pcb.\n\n"
    "A malformed board file can silently drop objects, and nothing downstream"
    " notices. Change the board through kforge's board commands (kforge board"
    " sync, place, route, ...) or a pcbnew script, then run"
    " `kforge gate --stage layout`."
)

EXPORT_LAYERS = (
    "Blocked: gerber export without --layers.\n\n"
    "`kicad-cli pcb export gerbers` plots every enabled layer when --layers is"
    " absent, so the fab package depends on GUI state. Name every layer, or use"
    " `kforge board fab`. `kforge gate --stage fab` (FAB-LAYERS) checks the same"
    " thing."
)

VALUE_PARITY = (
    "Blocked: changing a Value without touching the LCSC part number in the"
    " same edit.\n\n"
    "A value change that leaves the part number behind is how IDEN45 shipped"
    " 4.22R resistors described as 60 mA parts. Update Value, LCSC and MPN"
    " together, then run `kforge gate --stage sch` (SCH-PARITY). If the edit"
    " does not change the part, include the existing LCSC field in the edit.\n\n"
    "Not affected: adding a library symbol to lib_symbols. Its definition"
    " carries a (pin_names ...) child, which a placed instance never does."
)


def _new_text(tool: str, tool_input: dict) -> str:
    if tool == "Write":
        return str(tool_input.get("content", ""))
    if tool == "Edit":
        return str(tool_input.get("new_string", ""))
    if tool == "MultiEdit":
        edits = tool_input.get("edits") or []
        return " ".join(
            str(e.get("new_string", "")) for e in edits if isinstance(e, dict)
        )
    return ""


def check(tool: str, tool_input: dict) -> str | None:
    """The reason to refuse this tool call, or None to allow it."""
    if tool == "Bash":
        command = str(tool_input.get("command", ""))
        if GERBER_EXPORT.search(command) and "--layers" not in command:
            return EXPORT_LAYERS
        return None

    if tool not in ("Write", "Edit", "MultiEdit"):
        return None
    path = str(tool_input.get("file_path", ""))
    if path.endswith(".kicad_pcb"):
        return PCB_TEXT_EDIT
    if path.endswith(".kicad_sch"):
        text = _new_text(tool, tool_input)
        if (
            '(property "Value"' in text
            and "LCSC" not in text
            and "pin_names" not in text
        ):
            return VALUE_PARITY
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
        tool = event.get("tool_name", "")
        tool_input = event.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            return 0
        reason = check(tool, tool_input)
    except Exception as e:  # noqa: BLE001 - fail open, see the module docstring
        print(
            f"kicad-forge guard: skipped, could not read the tool call ({e})",
            file=sys.stderr,
        )
        return 1
    if reason:
        decision = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
        print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
