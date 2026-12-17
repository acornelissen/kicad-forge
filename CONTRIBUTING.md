# Contributing

Thanks for helping. kforge exists to stop real boards from going wrong,
so the bar for a change is evidence: a board it would have saved, a
datasheet it follows, a test that proves it.

## License and the CLA

kicad-forge is free for noncommercial use and sold for commercial use
(see the README's License section). To keep that possible, every pull
request needs agreement to the [Contributor License Agreement](CLA.md):
you keep your copyright and grant the maintainer the right to license
your contribution under either license. Tick the box in the pull request
template to agree.

## Set up

```sh
mise install && uv sync
mise run test:fast   # seconds: no KiCad, no reference boards
mise run test        # everything this machine can run, skips listed
mise run lint
mise run types       # the type checker's report; not a gate yet
```

Tests marked `kicad` need `kicad-cli` and KiCad's bundled Python. Tests
marked `corpus` or `icarus_corpus` run against the reference boards and
skip unless `KFORGE_CORPUS` (an IDEN45 checkout) and
`KFORGE_ICARUS_CORPUS` (an ICARUS checkout) say where those are. Put them
in an untracked `mise.local.toml`.

## Changes to code

- **Bug fixes start with a failing test** that reproduces the bug, then
  the fix.
- **Tests assert the intended behaviour,** not whatever the code happens
  to do. When a test fails, fix the code. Change a test only when the
  intended behaviour has changed, and say so in the commit.
- **Say it in the changelog.** Anything someone using kforge would
  notice gets a line under **Unreleased** in `CHANGELOG.md`, in the same
  commit.
- **Keep it general.** Key on LCSC part numbers and datasheet facts.
  Take dimensions as parameters. Never hardcode a local path or one
  board's numbers.
- **Board files are changed through pcbnew or KiCad's own tools,** never
  by text substitution in a `.kicad_pcb`. Only `kforge/board/` may
  import pcbnew; a test enforces this.
- Commits follow [Conventional Commits](https://www.conventionalcommits.org/):
  `<type>(<scope>): <subject>`, imperative mood, with a body that says
  why.

## New gates

A gate approves or refuses: pass, fail or n/a, with evidence. There is
no "warning" level. Each gate carries an origin line naming the bug that
shipped, or nearly shipped, and made it necessary. A proposed gate
without one is a field note, not a gate.

One gate has a different kind of origin. SCH-DATASHEET checks a circuit
against rules read out of datasheets, and each of its findings cites the
datasheet and page the rule comes from. A datasheet requirement is an
origin too: it is somebody else's bug, written down before you repeat it.

## Facts

Facts are the riskiest contribution. A wrong rotation or land pattern
costs someone a board, and nothing downstream will catch it, because
the gates trust the facts. Every fact needs provenance a reviewer can
check.

**Rotations** (`kforge/facts/rotations/<LCSC>__<footprint>.toml`, one
file per part and footprint) must give:

- `measured_by`: the method, for example `kforge facts verify-rotation`
- `residual_mm`: how far EasyEDA's pads sat from the footprint's at the
  recorded angle
- `footprint`: the footprint it was measured on
- `pads`: where each of that footprint's pads sits, so the fact is not
  used on another drawing that shares the name
- `verified_on`: the date

`kforge facts verify-rotation REF --record` writes all of these from a
board. Facts recorded before `pads` existed are matched by name alone;
re-measure one when you have a board with the part on it.

A rotation holds on the footprint it was measured on and no other: two
footprints for one part can be drawn a quarter turn apart, and each then
measures a different angle. kforge refuses a fact on any other footprint,
so record the one the measurement used. KiCad's own two-pad chip
footprints (`Resistor_SMD`, `Capacitor_SMD`, `Inductor_SMD`) need no
fact; the same name in a project library does.

**Land patterns** (`kforge/facts/lands/`) must give:

- `source`: the datasheet, its revision, and the page or figure, for
  example `XINGLIGHT XL-0201UWC datasheet p.9, recommended soldering
  pattern`
- `verified_on`: the date

**Bodies** (`kforge/facts/bodies/<LCSC>.toml`) must give:

- `height_above_mm`: the body's top above the face it is mounted on, and
  `height_below_mm` when it reaches into or through the board (a
  mid-mount or through-hole part). Where the drawing gives a range, take
  the middle; where it gives only a maximum, take that
- `source`: the datasheet or drawing, its revision, the page and the view,
  for example `TI BQ25180 datasheet SLUSE99C, p.52, YBG0008-C01 package
  outline: 0.5 MAX`
- `verified_on`: the date

**Plugs** (`kforge/facts/plugs/<LCSC>.toml`) must give:

- `footprint`: the footprint its positions are measured in. A plug fact
  is refused on a part drawn by any other
- `kind`: `turns` for a plug that turns on its post (a U.FL), with
  `axis_mm`, the post's place from the centre of the part's body in the
  footprint's frame (x right, y down), and `reach_mm`, how far the mated
  plug reaches from it; or `fixed` for a plug that goes in one way, with
  `side`, the side of the body it comes out of (`+x`, `-x`, `+y`, `-y`),
  `length_mm` past that side and `width_mm` across it
- `height_mm`: the mated plug's top above the face the part is mounted on,
  and `base_mm` where it starts, when that is above the face (a plug on a
  module). Take the maximum a drawing gives, not the nominal
- `source`: every drawing the numbers come from, with its page: a plug on
  a module takes the module's drawing for where the receptacle is and the
  connector maker's for the mated plug
- `verified_on`: the date

**Part requirements** (`kforge/facts/parts/<LCSC>.toml`) must give:

- `source`: the datasheet and its revision, for example `TI TPS7A02
  datasheet SBVS277C (July 2019, revised September 2022)`
- `verified_on`: the date
- for each `[[require]]` rule, a `why` that says what the datasheet asks
  and where: the section, table or figure, and the page

A rule states only what the datasheet requires. "A capacitor of 1 uF or
larger is required" is a rule; "decoupling is good practice" is not, and
neither is a value the datasheet only recommends or shows in its typical
circuit. The TPS7A02's datasheet recommends an input capacitor and says in
as many words that one is not required, so its fact has no rule for it.
Name pins by
the package's own numbers where the part comes in several packages, since
the fact is for one LCSC number and so one package.

A reviewer checks a new fact against its source before merge: the
rotation re-measured, the land compared with the cited figure, or each
requirement read on the cited page. A fact
confirmed by an assembled board is worth noting in the pull request.

Where the datasheet gives a minimum after DC-bias derating ("effective
capacitance"), the cap rule carries it as `effective_uf`, beside the
nominal `min_uf` (the same number when the datasheet gives only the
effective one). Say "effective" in the `why`.

**DC-bias curves** (`kforge/facts/bias/<LCSC>.toml`) must give:

- `mpn` and `source`: the manufacturer's own data for that exact part
  number, with where to find it again (a product page's URL, a
  characteristic file), its test conditions and the date it was fetched
- `verified_on`: the date
- `points`: (volts, uF) from 0 V, read from numeric data where the
  manufacturer publishes it. Say so when a value was read off a plot.
  Never fill a curve from a similar part or a rule of thumb.

**Mating facts** (`kforge/facts/mating/<LCSC>.toml`) must give:

- `mpn` and `source`: the datasheet or drawing that shows what goes into
  the part, and the page or sheet
- `what`: what goes in, as a finding names it ("a microSD card")
- `verified_on`: the date

Volatile data (stock, price, lead time) is never stored as a fact.

## Field notes

The `notes-*.md` files in `skills/kicad-forge/references/` record
gotchas that no check enforces yet, by topic; `field-notes.md` beside
them says which file holds what. Each note gives the symptom, the cause,
the fix, a concrete measured example and the date. When a check comes to cover a
note, shorten the note to a pointer at the check.

A new command, or a renamed option, goes into the skill in the same
change: `tests/test_docs_commands.py` checks every `kforge` command the
docs show against the real parser, and that the skill names every
command.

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
