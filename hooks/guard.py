"""PreToolUse guard for the kicad-forge Claude Code plugin.

Refuses three edits that have cost real boards, before the tool runs:

- text edits of a .kicad_pcb (board files change only through pcbnew),
  by the Edit and Write tools or by an obvious shell edit: sed -i, perl -i,
  awk -i inplace, a > or >> redirect, or tee. A script that opens the file
  itself is not caught.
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
import os
import re
import shlex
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


# Shell operators that end one command and start the next.
_SEPARATORS = {";", "&&", "||", "|", "&", "|&"}
_REDIRECTS = {">", ">>", ">|", "&>", "&>>"}


def _commands(command: str) -> list:
    """The simple commands in a shell line, each as its list of words."""
    out = []
    for line in command.splitlines():
        try:
            lex = shlex.shlex(line, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            words = list(lex)
        except ValueError:  # unbalanced quotes: fall back to plain words
            words = line.split()
        current: list = []
        for w in words:
            if w in _SEPARATORS:
                out.append(current)
                current = []
            else:
                current.append(w)
        out.append(current)
    commands = (_strip_prefix(c) for c in out)
    return [c for c in commands if c]


def _strip_prefix(words: list) -> list:
    """The command itself, past `VAR=x`, sudo, env or command before it."""
    i = 0
    while i < len(words) and (
        words[i] in ("sudo", "env", "command") or re.match(r"^\w+=", words[i])
    ):
        i += 1
    return words[i:]


def _in_place(words: list) -> bool:
    """sed -i, perl -pi or awk -i inplace: the command rewrites its files."""
    name = os.path.basename(words[0])
    flags = [w for w in words[1:] if w.startswith("-") and not w.startswith("--")]
    if name in ("sed", "gsed", "perl"):
        return "--in-place" in words or any("i" in f[1:] for f in flags)
    if name in ("awk", "gawk"):
        return any(a == "-i" and b == "inplace" for a, b in zip(words, words[1:]))  # noqa: RUF007 - 3.9
    return False


def _shell_writes_board(command: str) -> bool:
    for words in _commands(command):
        boards = [w for w in words if w.endswith(".kicad_pcb")]
        if not boards:
            continue
        redirected = any(
            w in _REDIRECTS and nxt.endswith(".kicad_pcb")
            for w, nxt in zip(words, words[1:])  # noqa: RUF007 - pairwise is 3.10
        )
        if redirected or _in_place(words) or os.path.basename(words[0]) == "tee":
            return True
    return False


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
        if _shell_writes_board(command):
            return PCB_TEXT_EDIT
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
