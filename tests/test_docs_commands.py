"""Every `kforge ...` command the docs show is one kforge has.

The skill is what an agent reads to drive kforge, and the README is what a
person copies from. A command that was renamed, or a flag that never
existed, is found there by someone in the middle of a board. This reads
each command out of the docs and checks its subcommand and its flags
against the real parser. It does not run anything.
"""

import argparse
import re
from pathlib import Path

import pytest

from kforge.cli import build_parser
from tests.typing_helpers import must

ROOT = Path(__file__).resolve().parent.parent
DOCS = sorted(
    [
        ROOT / "README.md",
        ROOT / "CONTRIBUTING.md",
        *(ROOT / "docs").glob("*.md"),
        *(ROOT / "skills").rglob("*.md"),
        *(ROOT / "examples").rglob("*.md"),
        *(ROOT / "kforge" / "scaffold" / "files").glob("*.tmpl"),
        ROOT / "examples" / "qwiic-power" / "mise.toml",
        *(ROOT / ".github" / "workflows").glob("*.yml"),
        *(ROOT / "examples" / "qwiic-power" / ".github" / "workflows").glob("*.yml"),
    ]
)

_SPAN = re.compile(r"`([^`\n]+(?:\n[^`\n]+)*)`")
_FENCE = re.compile(r"^```.*?$(.*?)^```", re.DOTALL | re.MULTILINE)
_COMMAND = re.compile(r"(?<![\w./:-])kforge[ \t]+([^\n|;&`]*)")


def _commands(text: str, prose: bool = True):
    """Each `kforge ...` as its words. In prose that is every one in a code
    span or a fenced block; a config file or a script is commands
    throughout."""
    if prose:
        chunks = [m.group(1) for m in _FENCE.finditer(text)]
        # A span wrapped over a line end is still one command.
        chunks += [
            " ".join(m.group(1).split()) for m in _SPAN.finditer(_FENCE.sub("", text))
        ]
    else:
        chunks = [text]
    for chunk in chunks:
        # A command carried over a line end with a backslash is one command.
        for m in _COMMAND.finditer(re.sub(r"\\\n\s*", " ", chunk)):
            line = m.group(1).split(" #")[0]  # a trailing comment
            # Optional parts are written in brackets.
            words = re.sub(r"[\[\]()\"']", " ", line).split()
            if words:
                yield words


def _is_prose(doc: Path) -> bool:
    return doc.name.endswith((".md", ".md.tmpl"))


def _children(parser: argparse.ArgumentParser) -> dict:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def _flags(parser: argparse.ArgumentParser) -> set[str]:
    return {s for a in parser._actions for s in a.option_strings}


def _check(words: list[str]) -> str | None:
    """What is wrong with this command, or None."""
    parser = build_parser()
    path = ["kforge"]
    i = 0
    while i < len(words) and words[i] in _children(parser):
        parser = _children(parser)[words[i]]
        path.append(words[i])
        i += 1
    rest = words[i:]
    # A word where a subcommand must be: it has to be one. A placeholder
    # (<group>, ..., GROUP) stands for any of them.
    if _children(parser) and rest and re.fullmatch(r"[a-z][a-z-]*", rest[0]):
        return f"`{' '.join(path)}` has no subcommand `{rest[0]}`"
    if _children(parser) and rest and not rest[0].startswith("-"):
        return None  # a placeholder: which command's options is not known
    known = _flags(parser)
    for word in rest:
        flag = re.match(r"--[a-z][a-z0-9-]*", word)
        if word.startswith("--") and flag and flag.group(0) not in known:
            return f"`{' '.join(path)}` has no option `{flag.group(0)}`"
    return None


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_every_command_a_doc_shows_exists(doc):
    wrong = []
    prose = _is_prose(doc)
    top = _children(build_parser())
    for words in _commands(doc.read_text(), prose):
        # A config file or script also says "kforge" in its comments and
        # descriptions, where the next word is English. Only a line that
        # starts like a command is read as one there.
        if not prose and words[0] not in top and not words[0].startswith("-"):
            continue
        problem = _check(words)
        if problem:
            wrong.append(f"{problem}   (in: kforge {' '.join(words)[:70]})")
    assert not wrong, "\n" + "\n".join(sorted(set(wrong)))


def test_the_check_itself_catches_a_wrong_command_and_a_wrong_flag():
    assert _check(["gate", "--stage", "fab"]) is None
    assert _check(["board", "sync", "--sch", "a", "--pcb", "b"]) is None
    assert "no subcommand `parts`" not in (_check(["facts", "show", "parts"]) or "")
    assert "no subcommand `frobnicate`" in must(_check(["board", "frobnicate"]))
    assert "no option `--nope`" in must(_check(["board", "sync", "--nope"]))
    assert "no subcommand `version`" in must(_check(["version"]))
    # Placeholders stand for a subcommand and are not checked as one.
    assert _check(["board", "<command>", "--pcb", "x"]) is None


def test_commands_are_found_in_spans_and_fences():
    text = "Run `kforge gate --stage sch` then:\n```sh\nkforge board sync --sch a \\\n  --pcb b\n```\n"
    found = [" ".join(w) for w in _commands(text)]
    assert found == ["board sync --sch a --pcb b", "gate --stage sch"]
    # Not commands: a file name, a task name, a path.
    assert (
        list(_commands("`kforge.toml` `kforge:gate-fab:main` `.venv/bin/kforge`")) == []
    )


# --- the skill covers kforge, and its files hang together

SKILL = ROOT / "skills" / "kicad-forge"


def _leaves(parser, path=()):
    children = _children(parser)
    if not children:
        yield path
    for name, sub in children.items():
        yield from _leaves(sub, (*path, name))


def _named(text: str) -> set[tuple[str, ...]]:
    """The commands a text shows, each as its subcommand path. Only a
    command written in full counts: `stitch` after `kforge board fanout`
    names nothing."""
    seen = set()
    for words in _commands(text):
        parser, path = build_parser(), []
        for word in words:
            word = word.rstrip(",.:")
            if word not in _children(parser):
                break
            parser = _children(parser)[word]
            path.append(word)
        seen.add(tuple(path))
    return seen


def test_the_skill_names_every_command():
    """A command the skill does not mention is one an agent will not use,
    or will guess at. Eight were missing before this test existed."""
    text = "\n".join(p.read_text() for p in sorted(SKILL.rglob("*.md")))
    named = _named(text)
    missing = [
        " ".join(leaf) for leaf in sorted(_leaves(build_parser())) if leaf not in named
    ]
    assert not missing, f"not in the skill: {missing}"


def test_the_core_names_every_reference_and_every_one_named_exists():
    core = (SKILL / "SKILL.md").read_text()
    named = set(re.findall(r"`(?:references/)?([a-z-]+\.md)`", core))
    have = {p.name for p in (SKILL / "references").glob("*.md")}
    assert named - {"decisions.md"} <= have, sorted(named - have)
    assert have <= named, f"no pointer in the core to: {sorted(have - named)}"


def test_the_references_name_only_files_that_exist():
    have = {p.name for p in (SKILL / "references").glob("*.md")}
    for path in sorted((SKILL / "references").glob("*.md")):
        for name in re.findall(r"`((?:notes-)?[a-z-]+\.md)`", path.read_text()):
            if name.startswith("notes-") or name in have:
                assert name in have, f"{path.name} points at {name}"


def test_the_core_stays_short():
    """It is read whole every time the skill loads; the detail is in the
    references, read when their stage comes."""
    assert len((SKILL / "SKILL.md").read_text().splitlines()) <= 300
