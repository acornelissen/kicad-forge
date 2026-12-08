"""FAB-LAYERS: a gerbers export without --layers plots whatever happens to
be enabled.

Origin: `kicad-cli pcb export gerbers` silently plots every ENABLED layer
if `--layers` is omitted - so a fab package's contents become a function of
whatever layers happened to be enabled in someone's local KiCad session,
not a reproducible, reviewable list. This gate scans a repo's task/script
files (and, if the caller passed one, the actual export command it is
about to run) for `kicad-cli pcb export ... gerbers` invocations missing
`--layers`.

Zero invocations found anywhere is NA, not pass and not fail: 1a doesn't
perform exports itself, so "nothing to check yet" is honest, not a
loophole. 1b makes kforge the exporter, at which point this gate always has
something concrete to check.

An export kforge can SEE but cannot PARSE is a finding, not NA. The two
states look identical from the outside and are not: "you have no export"
is nothing to check, while "I could not read your export" is an unchecked
export. ICARUS's 2026-08-23 field report caught both halves of that
distinction on one real mise task, written the way a real one is written:

  - `--layers` carrying eleven layers does not fit readably on one line,
    so it sits after a shell backslash. Matching each raw line in
    isolation put the flag on a line the matcher never associated with
    the invocation, and the gate failed a correct command.
  - The task calls `"$KICAD_CLI"`, because mise pins the exact binary
    rather than trusting PATH. Requiring a literal `kicad-cli` made the
    invocation invisible, so the gate read NA - and would have read NA
    just the same had the command carried no `--layers` at all. The check
    whose entire purpose is stopping a wrong layer set reaching a fab was
    silent on the repo it was pointed at.
"""

from __future__ import annotations

import re
from pathlib import Path

from kforge.gates.base import Context, Finding, finish, na

EXPORT_CMD_KEY = "export_cmd"  # ctx.extra(EXPORT_CMD_KEY): the --export-cmd passthrough

# The binary is whatever stands in the command position: kicad-cli itself
# (with or without a path in front of it), or a shell variable or command
# substitution holding it. Pinning the binary that way is good practice, not
# a reason to stop checking - but a variable is only a BINARY where a command
# stands, and so is the literal name. `mycmd --msg "kicad-cli pcb export
# gerbers"` runs no export, and neither does anything else that merely
# carries the words as an argument.
_BINARY_TOKEN = (
    r"""(?:["']?(?:[\w.~/-]*/)?kicad-cli["']?"""
    r"""|["']?\$\{\w+\}["']?|["']?\$\w+["']?|\$\([^)]*\)|`[^`]*`)"""
)
_EXPORT_HEAD_RE = re.compile(
    rf"^{_BINARY_TOKEN}\s+pcb\s+export\s+(gerbers|drill|pos)\b"
)
# Anything that plots gerbers, however it is invoked. What this matches and
# _EXPORT_HEAD_RE doesn't is an export kforge can see but cannot attribute.
_ANY_GERBERS_RE = re.compile(r"pcb\s+export\s+gerbers")
# A completed quoted span is data the command was handed, not command
# structure. Text inside one names an export; it does not run one.
_QUOTED_RE = re.compile(r"\"[^\"]*\"|'[^']*'")

# Commands that print or search text rather than run it, for the unquoted
# case a quote-aware read cannot catch: `echo $MSG pcb export gerbers`.
_PRINTERS = frozenset(
    {"echo", "printf", "grep", "rg", "ag", "sed", "awk", "cat", "head", "tail"}
)
# What can stand in front of a command without being one.
_PREFIXES = frozenset({"sudo", "env", "exec", "time", "command", "nohup"})
_ASSIGNMENT_RE = re.compile(r"^\s*[\w.\[\]-]+\s*=\s*\[?\s*")
_ENV_RE = re.compile(r"^\w+=\S*\s+")
_GLOBS = (
    "mise.toml",
    ".mise.toml",
    ".mise/tasks/**/*",
    "scripts/**/*.sh",
    "*.sh",
    "Makefile",
)


def _is_comment(line: str) -> bool:
    """A `#` comment, in every file type this gate scans - shell, Makefile
    and TOML all use it. Comments are skipped rather than matched: prose
    about an export is not an export. Both directions of that bit me in
    review - a comment saying "--layers is mandatory" and ending in a
    backslash lent its flag to the command below it, and a comment merely
    mentioning `pcb export gerbers` failed the gate outright."""
    return line.lstrip().startswith("#")


def _continues(line: str) -> bool:
    """A trailing shell line-continuation. An ODD number of backslashes
    continues; an even number is escaped backslashes ending an argument."""
    return (len(line) - len(line.rstrip("\\"))) % 2 == 1


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """(1-based number of the line it starts on, joined text) for every
    logical line, with shell backslash continuations folded into the line
    they continue - so a flag on the far side of a continuation still
    belongs to the command it was written for."""
    out: list[tuple[int, str]] = []
    start: int | None = None
    parts: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if _is_comment(stripped):
            # Never a continuation, never folded into the command below it.
            continue
        if start is None:
            start = lineno
        if _continues(stripped):
            parts.append(stripped.rstrip("\\").strip())
            continue
        parts.append(stripped)
        out.append((start, " ".join(p for p in parts if p)))
        parts, start = [], None
    if parts and start is not None:
        out.append((start, " ".join(p for p in parts if p)))
    return out


def _commands(line: str) -> list[str]:
    """One logical line can hold several commands. Splitting on the shell's
    separators keeps a layered export from vouching for an unlayered one
    that happens to share a line with it - the mirror image of the bug that
    folding continuations fixes."""
    return re.split(r"&&|\|\||[;|]", line)


def _repo_lines(repo: Path) -> list[tuple[str, int, str]]:
    """(relative file path, 1-based line number, logical line) for every
    logical line in the repo's task/script files that plots gerbers, drill
    or position data - whether or not kforge can identify the binary."""
    seen: set[Path] = set()
    out = []
    for pattern in _GLOBS:
        for path in sorted(repo.glob(pattern)):
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            try:
                text = path.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            for lineno, line in _logical_lines(text):
                for cmd in _commands(line):
                    if _talks_about_gerbers(cmd):
                        continue
                    if _export_match(cmd) or _mentions_gerbers(cmd):
                        out.append((str(path.relative_to(repo)), lineno, cmd.strip()))
    return out


def _unwrap(cmd: str) -> str:
    """A whole command written as one quoted value - `run = "kicad-cli ..."`
    in a TOML task - with the wrapping quotes removed.

    Only ever called on the right-hand side of an assignment, and that
    restriction is load-bearing. A bare command can open AND close with a
    quote without being wrapped in one: `"$KICAD_CLI" pcb export gerbers
    ... "$pcb"` does. Stripping the outer pair there shifts every quote in
    the command onto the wrong neighbour, and the quote-aware read below
    then swallows the export whole - which is how a first cut at this
    silently dropped IDEN45's real gerbers plot.
    """
    if len(cmd) > 1 and cmd[0] in "\"'" and cmd[-1] == cmd[0]:
        return cmd[1:-1]
    return cmd


def _head(cmd: str) -> str:
    """A command with everything that can stand in front of it removed: a
    `run =` assignment and its quoting, leading env assignments, and
    wrappers like `sudo` or `env`. What is left starts with the command
    being run - the only place any of these tokens is a binary rather than
    an argument."""
    m = _ASSIGNMENT_RE.match(cmd)
    cmd = _unwrap(cmd[m.end() :].strip()) if m else cmd.strip()
    while True:
        stripped = _ENV_RE.sub("", cmd)
        word = stripped.split(" ", 1)[0]
        if word in _PREFIXES:
            stripped = stripped[len(word) :].lstrip()
        if stripped == cmd:
            return cmd
        cmd = stripped


def _first_word(cmd: str) -> str:
    return cmd.split(" ", 1)[0].strip("\"'").rsplit("/", 1)[-1]


def _export_match(cmd: str):
    """The `kicad-cli pcb export <sub>` this command RUNS, or None. Anchored
    at the command position, so the words carried as an argument to
    something else - `mycmd --msg "kicad-cli pcb export gerbers"` - are not
    read as an export."""
    return _EXPORT_HEAD_RE.match(_head(cmd))


def _talks_about_gerbers(cmd: str) -> bool:
    """Names a gerbers plot without running one. Two ways to tell: the words
    sit inside a completed quoted span, where they are data the command was
    handed; or the command is one that prints or searches text rather than
    running it."""
    head = _head(cmd)
    if not _ANY_GERBERS_RE.search(head):
        return False
    if _first_word(head) in _PRINTERS:
        return True
    return not _ANY_GERBERS_RE.search(_QUOTED_RE.sub(" ", head))


def _unreadable(cmd: str) -> bool:
    """A gerbers export whose binary kforge cannot identify. Its --layers
    cannot be vouched for either way."""
    return _mentions_gerbers(cmd) and _export_match(cmd) is None


def _mentions_gerbers(cmd: str) -> bool:
    return bool(_ANY_GERBERS_RE.search(_head(cmd)))


# -l or --layers as a flag of its own, never a piece of a path or of
# another word, then its value: a quoted string, or a bare word.
_LAYERS_FLAG = re.compile(
    r"""(?<![\w/.=-])(?:-l|--layers)(?:=|\s+|$)
        (?P<value>"[^"]*"|'[^']*'|[^\s"']*)""",
    re.VERBOSE,
)


def _layers_named(cmd: str) -> str | None:
    """What the command gives -l or --layers, or None when it has neither.
    The line comes from any file a repo keeps its export in (a shell script,
    a TOML string, a YAML step), so it is not split as a shell would: the
    flag is found as a word of its own and its value read after it. An
    empty value, or another flag where the value should be, is returned as
    "": to kicad-cli that means every enabled layer."""
    m = _LAYERS_FLAG.search(cmd)
    if m is None:
        return None
    value = m["value"].strip("\"'")
    return "" if value.startswith("-") else value


def _plots_gerbers(cmd: str) -> bool:
    """Does this command plot gerbers - read from the subcommand it names,
    never from the word appearing somewhere on the line. `pcb export drill
    --output "$out/gerbers"` is a correct drill export into an ordinarily
    named directory, and a substring test failed IDEN45's repo over it
    while calling a drill command a "gerbers export"."""
    m = _export_match(cmd)
    return bool(m) and m.group(1) == "gerbers"


class FabLayers:
    id = "FAB-LAYERS"
    what = "each gerber export names its layers, whatever a KiCad session has enabled"
    stages = frozenset({"fab"})
    origin = "kicad-cli plots every enabled layer without --layers"

    def run(self, ctx: Context):
        candidates: list[tuple[str, str]] = []  # (key, line)

        export_cmd = ctx.extra(EXPORT_CMD_KEY)
        if export_cmd is not None:
            # Folded and split the same way a repo file is: a command pasted
            # in with continuations must not read differently from the same
            # command sitting in a task file.
            for _, line in _logical_lines(export_cmd):
                for cmd in _commands(line):
                    if _talks_about_gerbers(cmd):
                        continue
                    if _export_match(cmd) or _mentions_gerbers(cmd):
                        candidates.append(("cmd", cmd.strip()))

        for file, lineno, line in _repo_lines(ctx.repo):
            candidates.append((f"{file}:{lineno}", line))

        if not candidates:
            return na(self, "no export invocation found; pass one with --export-cmd")

        findings = []
        unreadable = 0
        for key, line in candidates:
            if _unreadable(line):
                unreadable += 1
                findings.append(
                    Finding(
                        key=key,
                        detail=(
                            "kforge cannot tell which binary runs this gerbers "
                            "export, so it cannot prove --layers is present. "
                            "Invoke it as kicad-cli or through a shell "
                            "variable holding it, or hand the command to "
                            f"--export-cmd: {line}"
                        ),
                    )
                )
            elif _plots_gerbers(line):
                named = _layers_named(line)
                if named is None:
                    findings.append(
                        Finding(
                            key=key,
                            detail=f"gerbers export with no --layers: {line}",
                        )
                    )
                elif not named.strip():
                    findings.append(
                        Finding(
                            key=key,
                            detail=(
                                "gerbers export with --layers but no layers "
                                "named, which plots every enabled layer: "
                                f"{line}"
                            ),
                        )
                    )

        readable = len(candidates) - unreadable
        evidence = f"{readable} export invocation(s) found"
        if unreadable:
            evidence += f", {unreadable} kforge could not read"
        return finish(self, ctx, findings, evidence)
