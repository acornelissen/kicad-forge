# Project instructions for AI agents

Context for coding agents working on kicad-forge itself. To use kforge on
a board, read the README and `skills/kicad-forge/SKILL.md` instead.

## Project goal

kicad-forge is a shared toolset for KiCad board repos: a pipeline from an
idea to a fab package, used by an agent and a person together. It is not
tooling for any one project's boards, and that shapes real decisions:

- Facts key on an LCSC part number, which is the same everywhere.
- Generators that work from a datasheet take its dimensions as parameters.
- A check must work on any board, not only the one that motivated it.
- Code, comments and docs should read well to someone who has never seen
  the boards kforge was built on.

## Naming boards

The boards kforge was proven on (IDEN45, ICARUS, Diptynch, MRBP) are the
case studies, and naming them in provenance, gate origin lines, facts and
field notes is fine. Never hardcode a path on someone's machine, never
name a board, repo or organisation that is not public, and never cite an
issue in a tracker the reader cannot open: say what the issue established.
`tests/test_repo_hygiene.py` holds the tree to this.

## Build and test

```sh
mise install && uv sync             # Python 3.13, uv, Java 25, dependencies
uv run pytest -q -m "not kicad and not corpus and not icarus_corpus"   # seconds
uv run pytest -q                    # everything this machine can run
uv run ruff check . && uv run ruff format --check .
```

Tests marked `kicad` need KiCad 10 and skip without it. Tests marked
`corpus` and `icarus_corpus` run against real board repos named by
`KFORGE_CORPUS` and `KFORGE_ICARUS_CORPUS`, and skip when those are not
set: a test may depend on such a board, but must skip, not fail, without
it. See `tests/conftest.py` and CONTRIBUTING.md.

## Conventions

- A bug fix starts with a test that fails because of the bug.
- When a test fails, fix the code. Change a test only when the intended
  behaviour changed, and say so in the commit.
- A gate reports `pass`, `fail` or `na`. A gate that could not check
  refuses; it never passes and is never `na`.
- A finding's key names the thing the defect belongs to, so an accepted
  finding keeps matching when unrelated findings come and go.
- `kforge/board/_swig39.py` runs inside KiCad's own Python, which is 3.9 on
  macOS. Keep it to Python 3.9 syntax.
- A new fact carries its source: the datasheet and page, or the
  measurement. CONTRIBUTING.md has the provenance rule.
- kforge never calls a language model. The agent drives kforge; kforge
  checks the work.
- Conventional commits, with a body that says why.
- In shell commands, pass the flag that stops a prompt (`cp -f`, `mv -f`,
  `rm -f`): an interactive alias will hang an agent.
