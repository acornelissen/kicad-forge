# Contributing

Thanks for helping. kforge exists to stop real boards from going wrong,
so the bar for a change is evidence: a board it would have saved, a
datasheet it follows, a test that proves it.

## License

kicad-forge is under the GNU General Public License v3.0 or later (see
[LICENSE](LICENSE)). By opening a pull request you agree that your
contribution is licensed under the same terms.

## Set up

```sh
mise install && uv sync
mise run test:fast   # seconds: no KiCad, no reference boards
mise run test        # everything this machine can run, skips listed
mise run lint
mise run types       # the type checker, over the package and the tests; any diagnostic fails
```

Tests marked `kicad` need `kicad-cli`. Tests that also run a board step
or a script of their own through KiCad's Python are marked `pcbnew` too
(always together with `kicad`): they skip where no Python can import
`pcbnew`, as on KiCad 11, which dropped that module. CI runs
`-m "kicad and not pcbnew"` against KiCad 11 as a compatibility report. Tests
marked `corpus` or `icarus_corpus` run against the reference boards and
skip unless `KFORGE_CORPUS` (an IDEN45 checkout) and
`KFORGE_ICARUS_CORPUS` (an ICARUS checkout) say where those are. Put them
in an untracked `mise.local.toml`.

The [public dyad.ink tests](docs/dyadink.md#run-the-regression-tests) use
two pinned checkouts in CI. Locally they skip without `KFORGE_DYADINK_A`
or `KFORGE_DYADINK_B`. An explicitly configured but missing checkout fails.
Tests marked `reference` run every gate on the Rev B checkout with KiCad,
and compare the verdicts with a reviewed snapshot ([how](docs/dyadink.md#run-every-gate-on-rev-b)).

## Changes to code

- **Bug fixes start with a failing test** that reproduces the bug, then
  the fix.
- **Tests assert the intended behaviour,** not whatever the code happens
  to do. When a test fails, fix the code. Change a test only when the
  intended behaviour has changed, and say so in the commit.
- **Say it in the changelog.** Anything someone using kforge would
  notice gets a line under **Unreleased** in `CHANGELOG.md`, in the same
  commit.
- **Keep it general.** Key a fact on what it is about: manufacturer and
  MPN for what a datasheet says, LCSC number for how EasyEDA draws a part.
  Take dimensions as parameters. Never hardcode a local path or one
  board's numbers.
- **Board files are changed through pcbnew or KiCad's own tools,** never
  by text substitution in a `.kicad_pcb`. Only `kforge/board/` may
  import pcbnew; a test enforces this.
- **New commands go into the skill in the same change,** and so do
  renamed options. `tests/test_docs_commands.py` checks every `kforge`
  command the docs show against the parser, and that the skill names every
  command.
- Commits follow [Conventional Commits](https://www.conventionalcommits.org/):
  `<type>(<scope>): <subject>`, imperative mood, with a body that says
  why.

## New gates

A gate approves or refuses: pass, fail or n/a, with evidence. There is
no "warning" level. Each gate carries an origin line naming the bug that
shipped, or nearly shipped, and made it necessary. A proposed gate
without one is a field note, not a gate.

A datasheet requirement counts as an origin too: it is somebody else's
bug, written down before you repeat it. SCH-DATASHEET works this way, and
each of its findings cites the datasheet and page its rule comes from.

## Facts

Facts are the riskiest contribution. A wrong rotation or land pattern
costs someone a board, and nothing downstream will catch it, because
the gates trust the facts. Every fact needs provenance a reviewer can
check.

Each kind of fact and the fields it must give, with how to word its
source: [docs/facts.md](docs/facts.md#writing-a-fact).

A part, body, plug, DC-bias or mating fact names the part it is about by
manufacturer and MPN, and both have a source too. The manufacturer is the
one on the cited datasheet. The MPN is the orderable number from the
datasheet's ordering information, or from a distributor's listing of the
`lcsc` (or `digikey`, `mouser`) number the fact carries; where the two
differ, say which in a comment. A distributor number goes in only after looking the part up
under it. A new maker gets a token in `kforge/facts/manufacturers.toml`,
and each alias there is a name the maker uses or a distributor's
catalogue gives it.

A reviewer checks a new fact against its source before merge: the
rotation measured again, the land compared with the cited figure, or each
requirement read on the cited page. A fact confirmed by an assembled
board is worth noting in the pull request.

## Field notes

The `notes-*.md` files in `skills/kicad-forge/references/` record
gotchas that no check enforces yet, by topic; `field-notes.md` beside
them says which file holds what. Each note gives the symptom, the cause,
the fix, a concrete measured example and the date. When a check comes to
cover a note, shorten the note to a pointer at the check.

## Conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md). It
says how to report a problem privately.

## Issues

Use the issue templates: a gate that passed something wrong or refused
something right, a field note, a new fact, or a plain bug. Include the
kforge version (`kforge --version`) and the KiCad version.

## Security

See [SECURITY.md](SECURITY.md). Don't report vulnerabilities in public
issues.
