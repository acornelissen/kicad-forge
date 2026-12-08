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
golden netlist `kforge.toml` names that is not there, holds a board at
that stage however far its files have got. A board with no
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

## From an idea to a schematic

Read `references/idea-to-schematic.md` before the first part is chosen.
It takes the front of the pipeline one stage at a time, each ending in a
check:

1. **The brief** in `decisions.md`. Check: `kforge decisions lint`.
2. **Blocks and the power tree,** as decisions. Check: the person's read.
3. **Parts,** from the datasheet, with an LCSC number and MPN each, and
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
  hand. See "SKiDL circuits" in the field notes before writing any.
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

## Facts

Measured properties of PARTS (rotations, land patterns) live in kforge's
facts store with provenance. Volatile numbers (stock, price) are never
stored - SRC-LIVE re-fetches at gate time.

- Look up: `kforge facts show rotations`
- Measure a rotation: `kforge facts verify-rotation U3`. Add `--record`
  to write what it measured as the part's fact: angle, origin, footprint
  and where each pad sits. Nothing is pasted.
- A rotation holds on the footprint it was measured on and no other. A
  part moved to another footprint is measured again; a fact for the old
  one fails FAB-ROT, and so does one for a footprint of the same name
  whose pads sit elsewhere. KiCad's own chip footprints (`Resistor_SMD`,
  `Capacitor_SMD`, `Inductor_SMD`) need no fact; a project footprint with
  the same name does.
- Rotations key on LCSC number, never package name: two SOT-23-6 parts
  measure ninety degrees apart (C205990 = 270, C58756 = 180).

## Sourcing

`kforge source search "4.7uF 50V X7R 1206"` or `kforge source search C132170 --json`.
Is it in JLCPCB's catalogue, how many on the shelf, Basic or Extended.
Print with the date; re-run before ordering.

## Schematic text editing

Allowed, and validated by SCH-SUBUNIT. The one rule: parent is
`(symbol "Lib:Name")`, sub-units are `(symbol "Name_0_1")` with no
library prefix. Prefixed sub-units fail to load with no diagnostic; a
bare parent loads with silent pin loss - and ERC still passes. ERC
passing does not prove connectivity: SCH-NETCHECK asserts the netlist.

## Drawing the schematic from the circuit

`kforge sch render --circuit circuits/board.py --out sch/ [--sym-lib
NAME=PATH] [--build build/]` runs a SKiDL circuit and draws what it
describes. The script runs with kforge's own Python (install
`kicad-forge[skidl]`) in a new empty folder, so SKiDL's log files never
land in the repo, and `KICAD10_SYMBOL_DIR` is set for it when nothing
else has. End the script with a plain `generate_netlist()`: it leaves
`<script>.net` in that folder, and the one netlist there is what gets
drawn. A file name of your own puts the netlist where kforge cannot see
it, and the render refuses. A script that exits non-zero (an open-pin
check, say) stops the render. `--build` keeps the netlist and SKiDL's
log; without it neither is kept. Have a netlist already? Use
`--netlist board.net` in place of `--circuit`.

Either way it draws .kicad_sch files: one sheet per sheet
path, each pin on a short stub ending in a label, unused pins flagged
no-connect. It then exports the drawing's netlist with kicad-cli and
refuses unless connectivity and net names match the input. The output is
generated: change the circuit and re-render; kforge will not overwrite a
sheet it did not draw. A sheet you rename or drop in the circuit is
cleaned up: render deletes the sheets an earlier render of the same
netlist drew and this one does not, and names each. It never deletes a
hand-drawn sheet, or one drawn from a different netlist. A `power:PWR_FLAG` part is drawn as a flag and left
out of the round trip; any other power symbol is refused.

## Building a board from the schematic

`kforge board sync --sch root.kicad_sch --pcb board.kicad_pcb [--outline
board.dxf --layer OUTLINE=Edge.Cuts --layer KEEPOUT=User.1 ...] [--place
place.toml] [--copper-layers 4 --thickness 0.8]` is the headless "Update
PCB from Schematic": it adds, replaces and removes footprints, sets every
pad's net (KiCad's unconnected-(...) nets included, so its parity check is
clean), and copies each part's fields. With `--sch` it also links each
footprint to its schematic symbol, as KiCad's own update does, so
cross-probing works and Update PCB from Schematic in KiCad matches the
parts it finds. A netlist passed with `--netlist` links them only if
KiCad wrote it: SKiDL's cannot say which drawn symbol a part is, and a
footprint keeps the link it has. Parts keep their positions unless
the placement file names them. A footprint locked in KiCad is never moved:
a placement that would move one stops the sync before anything is written
(unlock it, or take it out of the file), a replaced footprint keeps its
lock, and `board place` packs around a locked part as an anchor. The DXF (LINE, ARC and CIRCLE only, in millimetres;
one that declares inches is scaled, any other unit or a tilted entity is
refused) is redrawn onto the mapped layers each run, and placements are written in the
DXF's own frame, mm with y up: `[place.U1] x = 12.0, y = 8.5, rot = 90,
side = "F"`. That frame is stored as the board's aux origin. Stackup
options apply only when the board is created. `--refresh` reloads every
footprint from its library in place; use it after a library fix instead of
deleting the board, which would lose what only the board holds (its
stackup, which pcbnew's Python API cannot set). This is the only board
mutation kforge performs, through `kforge/board/_swig39.py` under KiCad's
bundled Python.

`kforge board sync` also pours planes and blocks copper: `--zone GND=In1.Cu`
fills a net over the whole outline on one layer (or several: `GND=F.Cu,B.Cu`), and `--keepout DXF_LAYER`
makes that layer's extent a no-copper rule area on every copper layer. Both
are named `kforge:...` and replaced on each sync. `--power-layer In1.Cu` types
a plane layer as power, which the Specctra export marks `(type power)`: without
it Freerouting routes signals across the planes and cuts them into islands.

`kforge board rules --pcb board.kicad_pcb [--fab HOUSE] [--dry-run]` raises
every design rule in the board's `.kicad_pro` that is under the fab
house's floor up to it, for the board's own layer count and copper
weight, and never loosens one: a stricter minimum someone chose stays.
KiCad's own defaults leave `min_clearance` and `min_connection` at zero,
which switches those checks off, so a board made outside `kforge new`
needs this before its DRC means anything. Run it after `board stackup`
(the floors depend on the copper weight) and again when the stackup or
the house changes; PCB-ARMED and FAB-DFM name it when a rule is unset or
under the floor. Then run the layout gate: stricter rules can find
violations the old ones let through.

## Placing the main parts

kforge packs the two-pad parts (next section). The parts they are packed
around are placed by you and the person, in `place.toml`, in this order:

1. **What the mechanics fix.** Connectors, switches, LEDs, mounting holes
   and anything a case or a mating board locates go where the drawing
   puts them, before anything else. Take the positions from the
   mechanical source, not by eye, and ask for it if there is none.
2. **One group for each block.** Each schematic sheet or SKiDL module is
   a group: its IC, then the crystal, inductor or connector the IC's
   datasheet wants close. Put a group beside the block it talks to, and
   lay the power tree out in the order the current flows, so no rail
   doubles back across the board.
3. **Turn each IC for its routes.** The pins of a bus should face the
   part the bus goes to. A switching converter's inductor, input and
   output capacitors make its hot loop: keep that loop on one side with
   room for all three at the pins, before any other part takes the space.
4. **Leave room at every pin that needs a capacitor.** `kforge facts
   show parts` lists what each part's fact asks for, pin by pin. Each
   capacitor needs a spot within 3 mm of its pin; aim the packer at the
   pin with `board place --pin C9=U4:9`.

Then sync, pack the passives, and run `kforge gate --stage layout`
**before routing**. Read these and ignore the unrouted nets for now:

- **PCB-PLACE**: each capacitor a part fact asks for stands within 3 mm
  of the pin it serves, measured between the two pads' copper, edge to
  edge. Every request needs a capacitor of its own in reach, so four
  supply pins that each ask for 100 nF need four capacitors, each by its
  pin. A capacitor on the back under its pin counts. The finding names
  the nearest capacitor and how far off it is; its key ends in that
  distance in whole mm (`U4:8:cap@4mm`), so an accept for 4 mm does not
  cover the same pin at 15. `[board] cap_distance_mm` in `kforge.toml`
  sets another reach for a board. Move the capacitor; accept only with
  the reason it cannot be nearer.
- **PCB-DRC** for `courtyards_overlap` and parts in a keep-out,
  **PCB-OUTLINE** for anything off the board, **FAB-PANEL** for parts in
  the edge band.

Moving a part after routing costs its routes (`board unroute --net`), so
settle these first. kforge has no automatic placer for main parts.

## Packing passives

Place the anchors (ICs, connectors, crystals, anything with a reason to be
where it is) by hand in `place.toml` and sync, then
`kforge board place --pcb board.kicad_pcb --anchors place.toml --out
pack.toml [--side B] [--pin C9=U4:9 ...] [--first ANT ...]` packs every
other two-pad part at the legal spot and quarter-turn nearest the anchor
pins on its nets, and `kforge board sync ... --place place.toml --place
pack.toml` puts them there. Most constrained parts go first (a divider on
a lone FB pin before a rail's bulk caps); `--pin` aims a decoupling cap at
the one pin it serves on a rail with many; `--first` packs a chain such as
an RF match before anything takes its ground. Legal means inside the
outline by `--edge`, clear of courtyards and pads by `--gap`, and out of
footprint rule areas on that side (`sync --parts-keepout`); vias count
only on a side they reach. A keep-out that only steers the packer, such as
an LED field its parts must stay out of, goes in as `--keepout
outline.dxf:LAYER`: a rule area there would be a DRC rule too, and flag
every part already inside it. It knows no height zones: a tall part under a
cover is still yours to keep out with a rule area.

## Autorouting

`kforge board route --pcb board.kicad_pcb [--passes 20]` exports a Specctra
DSN, routes it with Freerouting 2.4 headless (Java 25: set KFORGE_JAVA, jar
from KFORGE_FREEROUTING_JAR or ~/.cache/kforge/freerouting-2.4.1.jar), imports
the session and refills the zones. It replaces all existing routing. Set
net classes (track width, clearance) in the .kicad_pro first: the router
takes widths from them. Review power loops and fine-pitch escapes by hand.

`kforge board fixvias --pcb board.kicad_pcb [--plane-net GND]` sizes every via
to the Default net class and moves any via in an SMD pad, or that DRC names in
a spacing finding, to the nearest spot clear of other copper whose hole clears
every SMD pad, re-joining its tracks. DRC decides which vias are wrong, never
kforge's own single clearance (that moved 83 good vias once). A stuck via on a
plane net is removed and re-stitched. Stitch also joins a stranded pad or track
end straight to nearby same-net copper before placing a new via.

`kforge board widen --pcb board.kicad_pcb --net VBAT --width 1.0` takes a
routed power net's tracks as wide as they fit, up to the width asked: each
track gets the widest 0.05 mm step that clears other nets, the edge and
no-track areas, and the stretch into each pad stays no wider than the pad.
KiCad's DRC has the last word (a track it flags steps down again), pours are
refilled, and it exits non-zero on any finding or lost connection left.

`kforge board clean --pcb board.kicad_pcb` deletes every via DRC reports as
dangling, locked fanout vias included (KiCad's own cleanup skips locked ones).
`kforge board route` also tells Freerouting `(control (via_at_smd off))`, which
KiCad's export leaves unset, so it no longer drops vias inside SMD pads.

`kforge board fanout --pcb board.kicad_pcb --ref U2 [--net VBUS] [--no-via]`
does before routing what a person does for a tight part: a thin locked stub
off each pad along its escape direction, ending in a via of its net class's
size, from the project file beside the board. Freerouting keeps locked
copper, `kforge board unroute` and `route --fresh` leave it.

Stitch and fanout hold everything they add to KiCad's own DRC: a via or
track a spacing finding lands on is taken out again and reported.

The commands that write into the board they are given (`stitch`,
`fanout`, `join`, `unroute`, `clean`, `fixvias`, `widen`, `labels`) each
print what they changed and take `--dry-run`: the whole run, KiCad's DRC
included, on a copy that is thrown away, so it reports what the real run
would do and the board is not written. Use it before `unroute` or `clean`
on a board with routing you would not want to redo. `unroute` prints what
it removed and what it left: plain `unroute` keeps locked copper,
`--all` takes it too, and `--net` takes that net's, locked or not.
A `--net`, `--ref`, `--from` or `--to` the board does not have is
refused before anything runs: net names are matched exactly, sheet path
included (`/power/VBUS`, not `VBUS`).

`kforge board stitch --pcb board.kicad_pcb --net GND --net 3V3` finishes what
a router leaves: routers treat a plane net as connected by its plane and
never drop the via. For every unconnected pad and track end KiCad's DRC
names on those nets, it places a via as near as it fits (clear of other
nets on every layer, the board edge and no-via rule areas) with a short
track, then a via in every outer pour island that has none, and refills.
It exits non-zero and names any target with no clear spot. DRC never names
a pad that is connected but far from the plane, such as a converter's ground
return reaching it through centimetres of pour: `--pad C13:2` gives such a
pad its own via beside it, and every other pad with that number too, such as
a U.FL's two ground pads (skipped if one is within `--have` mm), and
`--in-pad U1:41` puts a via at the centre of every pad with that number, an
exposed pad's thermal vias, on plugged and capped boards only.

## Fab package

`kforge board fab --pcb board.kicad_pcb --out fab/ [--fab pcbway]` writes
gerbers.zip, bom.csv and cpl.csv for the house kforge.toml's `fab` names
(JLCPCB when none). JLCPCB's CPL adds measured rotation facts, on both
sides: a bottom part's angle is 180 minus KiCad's plus the correction, as
kicad-jlcpcb-tools writes it, and its EasyEDA origin goes through the
reflection (checked to the micron against KiCad's own pads). No JLCPCB order
has confirmed the bottom angle yet, so check bottom parts in its assembly
preview. PCBWay's covers both sides at KiCad's own angle, exactly
as `kicad-cli pcb export pos` writes it, and its BOM is one line per MPN.
NextPCB's (`fab = "nextpcb"`) has the same BOM under NextPCB's column names,
also as bom.xlsx and cpl.xlsx; a part with no Manufacturer field takes its
maker from LCSC when LCSC's part number for its code is its MPN, and any
still unknown is printed. Its CPL is as NextPCB's own KiCad plugin writes
it: KiCad's angle on top, 180 minus it on the bottom; NextPCB calls the rotation reference only and checks
it; Diptynch Rev A's NextPCB assembly confirmed it, with no part placed
rotated or offset (2026-11-03). FAB-ROT is NA for both. A board with laser microvias, blind or buried vias
is held to the house's `[hdi]` process by FAB-DFM automatically, and fails
at a house that declares none.

## Hard rules (the plugin's hook enforces these)

- Never text-edit a `.kicad_pcb`.
- Never `kicad-cli pcb export gerbers` without `--layers`.
- Never change a Value without LCSC/MPN in the same edit.

## References

- `references/idea-to-schematic.md`: the stages before the board, each
  with its check.
- `references/field-notes.md`: see below.

## Field notes

Hard-won lessons kforge doesn't enforce yet: datasheet hosts, untrustworthy
EasyEDA footprints, bottom-side reflection, rules living in `.kicad_pro`,
headless KiCad 10 editing, fab output and routing. Read `references/field-notes.md` before
sourcing parts, trusting a footprint, deriving rotations, editing, routing or
plotting.

## Improving kforge

Every hardware session should leave kforge a little better.

- **New gotcha?** Add it to `references/field-notes.md`: the symptom, the
  cause, the fix, and a concrete measured example.
- **A mistake a check could catch?** Open an issue on the kicad-forge repo
  proposing a gate or command. A gate beats a note.
- **A note now enforced?** Shorten it to a pointer at the gate.
- **Something here was wrong?** Fix it at once and date the correction.
- Keep it general: key on LCSC numbers and datasheet facts, never on one
  board repo's private paths or names.
