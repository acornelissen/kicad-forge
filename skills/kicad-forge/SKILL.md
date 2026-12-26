---
name: kicad-forge
description: Drive KiCad board work through kforge - gates, facts, sourcing, schematic render, board sync, routing and fab packages. Use when working in a board repo on schematics (.kicad_sch), SKiDL netlists, layouts (.kicad_pcb), fab packages, part sourcing, or CPL rotations. Run the right gate after every change; read failures as evidence, not noise.
---

# kicad-forge

kicad-forge is the project; `kforge` is its command. You and kforge work
as a pair: you write the circuit, choose parts and decide placements;
kforge does the KiCad work headlessly and checks the result. Its files
in a board repo are `kforge.toml` (config), `kforge.facts/` (the repo's
own part facts) and `kforge.overrides.toml` (recorded overrides).

kforge approves or refuses; it never reports severity. A gate returns
pass, fail, or n/a, with evidence and the origin of the check - every
check exists because a bug shipped or nearly shipped.

**Status: work in progress.** kforge is the authority for hardware work, and
it is still growing. Treat gaps as expected and close them as you go (see
"Improving kforge" below).

## Start here

`kforge next` (add `--json` to parse it) reads the repo and says, for
each board, which stages are done, which one is next, the commands that
take it and the gate that checks it. Run it when you open a board repo,
after a break, and whenever you are unsure what comes next. It only
reads files, so it is always safe. It shows where the board is, not
whether it is right: the gate it names decides that.

The ladder is brief, golden, circuit, schematic, board, placement,
routing, fab. The first stage not done is the next one and nothing after
it is shown. A Brief in `decisions.md` that is still the starter's, or a
golden netlist or schematic `kforge.toml` names that is not there, holds
a board at that stage however far its files have got. A board with no
`decisions.md` or no golden netlist at all is not sent back: the stage
reads done and says the file is absent.

## Starting a board

`kforge new <folder> [--name NAME] [--fab jlcpcb|pcbway|nextpcb]` writes a
starter repo into a new or empty folder: a SKiDL circuit
(`circuits/board.py`, a power LED), `outline.dxf`, `place.toml`,
`kforge.toml`, a `.kicad_pro` holding the house's design rules,
`decisions.md`, and `mise.toml` with a task per step (`setup`, `capture`,
`board`, `route`, `fab`). It only writes files. The starter passes every
gate as written, so build it once end to end before changing it
(`mise run capture`, `board`, `route`, `fab`): a failure after that is
from your change, not the setup. `kforge next` says `brief` throughout,
because the starter's Brief is not yet the user's.

Then make it the user's board, in this order: write what it must do in
`decisions.md`, state the connections in `golden.yaml`, replace the
circuit, redraw the outline, place the anchor parts. The `.kicad_pro` rules are the house's floor where that is
stricter than KiCad's default, for a 2-layer 1 oz board; after a change
of stackup or house, `kforge board rules` raises them to the new floor.

## Where each stage is explained

This file is the core: what kforge is, how a gate run reads, and how to
accept a finding. The work of each stage is in a reference beside it.
**Read the reference before you start that stage**, and the field notes
for it, which hold what real boards taught:

| When you are about to | Read | And the notes in |
| --- | --- | --- |
| write a brief, choose parts, write part facts, the golden netlist or the circuit | `references/idea-to-schematic.md` | `references/notes-parts.md`, `references/notes-kicad.md` |
| draw the schematic, or edit one | `references/schematic.md` | `references/notes-kicad.md` |
| build the board, set its rules, place parts | `references/board.md` | `references/notes-kicad.md` |
| route | `references/routing.md` | `references/notes-routing.md` |
| measure a rotation, check stock, write the fab package, compare two revisions | `references/fab.md` | `references/notes-fab.md` |

## From an idea to a schematic

Read `references/idea-to-schematic.md` before the first part is chosen.
It takes the front of the pipeline one stage at a time, each ending in a
check:

1. **The brief** in `decisions.md`. Check: `kforge decisions lint`.
2. **Blocks and the power tree,** as decisions. Check: the person's read.
3. **Parts,** from the datasheet, with a Manufacturer, MPN and LCSC number each, and
   a requirements fact in `kforge.facts/parts/` for every IC. Check:
   `kforge source search`, and prefer parts in `kforge facts show
   rotations`.
4. **The golden netlist** in `golden.yaml`, written from the datasheets
   before the circuit and never copied from it. Check: SCH-GOLDEN.
5. **The circuit** in SKiDL. Check: `kforge sch render --circuit`, then
   `kforge gate --stage sch`.
6. **A review** of each IC against its datasheet. Check: SCH-DATASHEET
   holds the circuit to each part's fact; the reference lists what a
   netlist cannot show and stays yours.

Do not skip ahead. The gates prove the circuit is the one described;
only stages 1 to 4 make the description right.

## The tools behind each stage

kforge is glue and checks. Use each tool for what it is good at, through
kforge, and do not work around it:

- **SKiDL** holds the circuit. Change the circuit in its Python source
  and re-render; never hand-edit a generated sheet or write a netlist by
  hand. See "SKiDL circuits" in `references/notes-kicad.md` before
  writing any.
- **KiCad** owns the files. `kicad-cli` runs ERC, DRC and every export;
  KiCad's Python (`pcbnew`) makes every board edit. kforge calls both.
- **Freerouting** routes. `kforge board route` runs it headless; kforge's
  `fanout` prepares tight parts for it and `stitch`, `fixvias`, `widen`
  and `clean` finish what it leaves.
- **JLCPCB, LCSC and EasyEDA** are the source for stock, price and the
  footprints rotations are measured against.

`kforge doctor` lists which of these are installed and what each missing
one blocks.

## The workflow

1. **After schematic edits:** `kforge gate --stage sch`
2. **After placement or routing:** `kforge gate --stage layout`
3. **Before ordering anything:** `kforge gate --stage fab`

Exit 0 = SHIPPABLE. Exit 1 = NOT SHIPPABLE, findings listed with keys.
Exit 2 = the command could not run as asked (a missing file, a folder
that is not there, a bad argument): read the `error:` line on stderr, it
is not a verdict on the board. `kforge gate --stage layout --list` names
the stage's gates and what each checks. A
finding that repeats word for word is one line with its count, and a gate
shows its first 20 different findings and counts the rest: `--all` prints
every one. A finding KiCad's DRC located ends with where it is, `at (x, y)
mm`: millimetres on the page, as the board editor's status bar shows them,
and the position of the first item KiCad names. A repeated finding lists
its first four places. A `note:` line under a gate's findings says once
what applies to several of them.

Add `--json` to read a run instead of scraping it: one document with
`shippable`, and for each gate its `status`, `evidence`, `findings` and
`accepted` (each a `key` and a `detail`, and an `at` list of `[x, y]`
when the place is known), `notes` when it has any, plus `not_applied` and
`warnings`. The exit code is the same. `kforge doctor --json` lists each
check as `ok`, `fail` or `miss`.

## Reading a failure

NA means the check does not apply to this board (no zones, no flex
process, a setting the repo has not declared). The line above the verdict
names every NA gate: read it, because an NA you did not expect is often a
missing `kforge.toml` setting. A gate that could not look at all, because
`kicad-cli` would not run or a file it was told to read is missing, fails
with the key `unchecked`; fix the tool or the file, it cannot be accepted
away. A gate that checked most things and could not reach one keys that
one `unchecked:<thing>`: SRC-LIVE reports `unchecked:C25804` when the
stock lookup for that part failed. It cannot be accepted either; run the
gate again. A stage with no schematic or board to check prints no verdict.

Each finding has a key (a ref, a net, a rule name) and a detail line.
The detail names the fix - FAB-ROT failures contain the exact command
that produces the missing fact. The origin line names the shipped bug
that motivated the check; take it seriously.

## Overriding

You can always ship. You can never ship quietly.

    kforge gate --stage fab --accept FAB-LAND=R7 \
        --because "measured against datasheet rev C, fig 8"

writes a dated entry to kforge.overrides.toml. Repeat `--accept` to record
several findings that share one reason in a single run. Overrides are
per-finding (gate + key), reasoned, and travel with the board repo in git. Never
blanket-accept a whole gate; the facts store rots that way.

A key names one thing, so an accept covers that thing and no more:
`FAB-DFM=min_text_height@0.8` is that rule at that value (a worse value
later is a new finding), `PCB-PLANE=In2.Cu:stray:SWCLK` is that net on
that plane, `PCB-VIAPAD=ring:U3:14` is that pad. Copy the key from the
finding's own line, in square brackets.

## Every command

One line each; the reference named has the detail. `kforge <command>
--help` lists the options, and every option has help text.

| Command | What it does | Detail in |
| --- | --- | --- |
| `kforge next` | where each board is and what comes next | above |
| `kforge new` | write a starter board repo | above |
| `kforge doctor` | which tools are installed and what a missing one blocks | above |
| `kforge gate` | run a stage's gates; `--list`, `--json`, `--accept` | above |
| `kforge harness sync` | rewrite the generated block of the repo's CLAUDE.md and mise tasks | below |
| `kforge decisions lint` | check the decision log's numbering and open questions | `idea-to-schematic.md` |
| `kforge source search` | live stock, price and Basic or Extended at JLCPCB | `fab.md` |
| `kforge source basic-alt` | the board's Extended resistors and capacitors a Basic part could replace | `fab.md` |
| `kforge facts show` | list rotations, lands, parts or fab-house limits | `fab.md` |
| `kforge facts verify-rotation` | measure a part's placement rotation; `--record` writes it | `fab.md` |
| `kforge facts coverage` | which of a board's parts have a measured rotation | `fab.md` |
| `kforge facts add-rotation`, `add-land`, `generate-land` | record a rotation or a land pattern | `fab.md` |
| `kforge lib pins`, `lib footprint`, `lib courtyard` | build the repo's own symbols and footprints | `idea-to-schematic.md`, `notes-parts.md` |
| `kforge sch render` | run the SKiDL circuit and draw the schematic | `schematic.md` |
| `kforge board sync` | build or update the board from the schematic | `board.md` |
| `kforge board stackup` | set finish, copper weight and dielectrics | `board.md` |
| `kforge board rules` | raise design rules to the fab house's floor | `board.md` |
| `kforge board place` | pack two-pad parts beside the pins they serve | `board.md` |
| `kforge board route` | autoroute with Freerouting | `routing.md` |
| `kforge board fanout`, `stitch`, `join`, `fixvias`, `widen`, `clean`, `unroute` | prepare for the router and finish after it; each takes `--dry-run` | `routing.md` |
| `kforge board labels` | place reference labels clear of pads and the edge | `notes-fab.md` |
| `kforge board step` | write the fitted board as STEP, holding each body to its body fact and adding each mated plug from its plug fact | `notes-fab.md` |
| `kforge board fab` | write the fab house's package | `fab.md` |
| `kforge board diff`, `kforge bom diff` | what changed between two revisions | `fab.md` |
| `kforge bom html` | one page with the BOM beside the board | `fab.md` |
| `kforge ampacity check` | the current a net's real copper carries from its source | `fab.md` |

## After upgrading kforge

`kforge harness sync` rewrites the block kforge keeps in the repo's
`CLAUDE.md` and its `kforge:*` tasks in `mise.toml`, between their
markers, and leaves everything outside them alone. HARNESS-SYNC fails
the fab gate while the block is from another version than the kforge
that is running. Run it after every upgrade, then run the gates: a new
version can refuse what the last one passed.

## Hard rules (the plugin's hook enforces these)

- Never text-edit a `.kicad_pcb`.
- Never `kicad-cli pcb export gerbers` without `--layers`.
- Never change a Value without LCSC/MPN in the same edit.

## Field notes

Hard-won lessons kforge does not enforce yet: datasheet hosts,
untrustworthy EasyEDA footprints, bottom-side reflection, rules living in
`.kicad_pro`, headless KiCad 10 editing, routing and fab output. They are
kept by topic in `references/notes-parts.md`, `notes-kicad.md`,
`notes-routing.md` and `notes-fab.md`; `references/field-notes.md` says
which to read when. Read the one for the stage before you start it.

## Improving kforge

Every hardware session should leave kforge a little better.

- **New gotcha?** Add it to the notes file for its topic
  (`references/notes-*.md`): the symptom, the cause, the fix, and a
  concrete measured example.
- **A mistake a check could catch?** Open an issue on the kicad-forge repo
  proposing a gate or command. A gate beats a note.
- **A note now enforced?** Shorten it to a pointer at the gate.
- **Something here was wrong?** Fix it at once and date the correction.
- Keep it general: key on manufacturer and MPN, LCSC numbers and
  datasheet facts, never on one board repo's private paths or names.
