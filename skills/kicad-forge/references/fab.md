# Fab package, facts, sourcing and reports

The package a fab house is sent, the measured facts it depends on, live
stock, and the reports that compare or show a board. Notes from real
orders are in `notes-fab.md`: read them before plotting or ordering.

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
`board fab` also prints, and writes to `assembly.md`, an assembly block for
the order form: SMT parts per side, factory through-hole parts and joints
(`through-hole assembly: none` when every plated hole is on a part outside
the BOM, DNP or unplaced), and those hand-wired holes listed apart.
NextPCB's (`fab = "nextpcb"`) has the same BOM under NextPCB's column names,
also as bom.xlsx and cpl.xlsx; a part with no Manufacturer field takes its
maker from LCSC when LCSC's part number for its code is its MPN, and any
still unknown is printed. Its CPL is as NextPCB's own KiCad plugin writes
it: KiCad's angle on top, 180 minus it on the bottom; NextPCB calls the rotation reference only and checks
it; dyad.ink Rev A's NextPCB assembly confirmed it, with no part placed
rotated or offset (2026-11-03). FAB-ROT is NA for both. A board with laser microvias, blind or buried vias
is held to the house's `[hdi]` process by FAB-DFM automatically, and fails
at a house that declares none.

Beside those files it writes `kforge.package.json`: the SHA-256 of the
board file the package was written from, the kforge that wrote it, the
house and kforge.toml settings it was written for (`layers`,
`silkscreen`, the stiffener keys), the SHA-256 of the KiCad project and,
for JLCPCB, of the repo's own rotation facts, and the SHA-256 of each
file. It is not uploaded. The package is written into a staging folder
and moved in whole; a board, project, setting or fact that changes while
it is written refuses the run and leaves the last package as it was.

**FAB-PACKAGE** reads the record at the fab gate. A folder is a package
when it holds the record or any file `board fab` writes, so a package
with its gerbers deleted fails, it is not n/a. It refuses a package
written from another state of the board or its inputs
(`stale:<folder>`), one with a file changed or gone since
(`changed:<folder>`), one written for another house than kforge.toml
names (`house:<folder>`), one whose record is from before kforge kept the
house and settings (`legacy:<folder>`), one with no record at all
(`no-record:<folder>`), and each BOM, CPL, zip or plot in the folder the
record does not list (`leftover:<folder>/<file>`). Writing the package
again fixes each, and is always safe. A second package kept for another
house on purpose (`--fab pcbway --out fab/pcbway`) is accepted on its
`house:` key; written again, it is told to keep its `--fab`. `kforge next`
says the same at the fab stage. A package kept as the record of an order
already placed is accepted with that reason, or moved out of the repo's
board folders. Write the package on order day, after the last change, and
upload it only when the fab gate has passed since.

A JLCPCB package is also `stale:` when a rotation fact kforge ships was
corrected after it was written: the finding names each part and both
placements.

FAB-PACKAGE reads the placement files other tools wrote as well: any CSV
under the board's folder with the columns Designator, Mid X, Mid Y, Layer
and Rotation, on a board whose house is JLCPCB. `placement:<file>` names
each part more than 0.15 mm, or any angle, from where kforge puts it, and
each part missing or extra. A file measured from another origin is
compared in its own frame, with a note that its Gerbers must share it.
Do not assume kforge is the one that is right: look at both drawings
(`kforge facts verify-rotation REF`), then correct the file or the fact.
Old packages kept as the record of an order are accepted with that reason.

One folder, one board's package. `board fab` refuses a folder whose
`kforge.package.json` names another board, or cannot be read, unless
given `--force`. `kforge next` sends a board alone in its folder to
`fab/`, and each of several boards that share a folder to
`fab/<board>/`.

## Facts

Measured properties of PARTS (rotations, land patterns) live in kforge's
facts store with provenance. Volatile numbers (stock, price) are never
stored - SRC-LIVE re-fetches at gate time.

- Look up: `kforge facts show rotations`
- Measure a rotation: `kforge facts verify-rotation U3`. Add `--record`
  to write what it measured as the part's fact: angle, origin, footprint
  and where each pad sits. Nothing is pasted. When it prints `origin NOT
  KNOWN`, the two ways it finds EasyEDA's origin disagree: check where
  each footprint puts its origin on the body and pass `--origin DX,DY`.
- On a part with two pads, the pads' centres fit at 0 and at 180 alike.
  Where the board's symbol and EasyEDA's both name the anode and cathode
  (A, K, +, -; C beside an A), `verify-rotation` pairs the pads by those
  roles and says so; otherwise it pairs them by number. Either way it
  compares the paired pads' sizes, and a pairing whose lands clearly
  disagree (a large pad on a small one) is INCONCLUSIVE: the footprint
  does not fit the part, and the part needs a footprint drawn for it.
  Where both footprints draw a polarity dot and they mark different pads,
  it is INCONCLUSIVE too and names the angle that puts the dots together:
  check the datasheet's mark and record that angle by hand.
- `UNPAIRED PADS` means a pad only one footprint numbers (a mounting tab),
  or a locating hole, lands on nothing at the angle the numbered pads gave, so that angle may
  be backwards. It names the pads, and the angle that lands all of them
  when there is one. Check which pad numbers change places, look at the
  part in JLCPCB's preview, and record it with `add-rotation`.
- A fact can record that a part fits its footprint at no angle
  (`incompatible = "why"`, as C49435764 on LED_PLCC_2835). FAB-ROT fails
  such a part with that reason, and `board fab` refuses it.
- A rotation holds on the footprint it was measured on and no other. A
  part moved to another footprint is measured again; a fact for the old
  one fails FAB-ROT, and so does one for a footprint of the same name
  whose pads sit elsewhere. KiCad's own chip footprints (`Resistor_SMD`,
  `Capacitor_SMD`, `Inductor_SMD`) need no fact; a project footprint with
  the same name does.
- Rotations key on LCSC number, never package name: two SOT-23-6 parts
  measure ninety degrees apart (C205990 = 270, C58756 = 180).
- Which parts still need one: `kforge facts coverage --pcb board.kicad_pcb`
  prints how many of the board's placed parts have a measured rotation
  and names the rest.
- A rotation measured some other way (a fab's own assembly preview, a
  first article) goes in with `kforge facts add-rotation C25804
  --rotation 90 --measured-by "who and how" --residual 0.02 --footprint
  LIB:NAME`. Prefer `verify-rotation --record`, which measures and writes
  in one step.
- A land pattern read from a datasheet drawing: `kforge facts add-land
  MPN --footprint LIB:NAME --pad X,Y,SX,SY ... --source "datasheet, page"`,
  one `--pad` for each pad. For a two-pad chip part, `kforge facts
  generate-land` derives the pads from the datasheet's dimensions and
  writes them only if its own check passes. FAB-LAND holds the board's
  footprint to the fact.
- What each part's datasheet asks for around it: `kforge facts show
  parts`. `kforge facts show lands` and `kforge facts show fab` list the
  land patterns and each fab house's limits.
- Facts written from a board repo go to its own `kforge.facts/`, which
  overlays what kforge ships.

## Sourcing

`kforge source search "4.7uF 50V X7R 1206"` or `kforge source search C132170 --json`.
Is it in JLCPCB's catalogue, how many on the shelf, Basic or Extended.
Print with the date; re-run before ordering.

JLCPCB charges a loading fee for each unique Extended part. Before the
quote, `kforge source basic-alt --pcb board.kicad_pcb` lists each Extended
chip resistor and ceramic capacitor on the board with the Basic part of the
same package and value, or else the nearest Basic value below and above
with the change in per cent. A capacitor's alternative is rated for at
least its voltage, and both dielectrics are shown. Whether the circuit
takes the new value is yours to judge; it changes nothing.

## Reports and comparing revisions

These read boards and write nothing into them.

- `kforge bom diff old.kicad_pcb new.kicad_pcb` lists the parts added,
  removed and changed between two revisions of a board, or says there
  are none. Use it before re-ordering a board that "only had a small
  change".
- `kforge bom html [board.kicad_pcb] [--out bom.html]` writes one
  self-contained page: the BOM table beside front and back views of the
  board, linked, so pointing at a line shows where its parts sit. It
  needs no network and opens from a file. It is for the person
  assembling or checking a board by hand.
- `kforge board diff old.kicad_pcb new.kicad_pcb [--layers F.Cu,B.Cu]
  [--out board-diff]` plots both revisions and writes a picture for each
  layer with what changed, and prints the changed area of each in mm2.
  A layer at 0.00 mm2 did not change. Use it to show the person what a
  routing or placement step did.
- `kforge ampacity check --net VBUS --source J1 --steady 2 --fault 4`
  measures the copper a net really has around its source connector:
  it sweeps circles out from the source, finds the narrowest total
  cross-section on the way, and prints the current that carries at the
  temperature rise (`--dt`, kelvin) with the margin over the steady and
  fault currents given. KiCad's own width check is pairwise and cannot
  add up several paths in parallel. The sweep stops at the net's
  farthest pad. Read "ampacity" in `notes-routing.md` before trusting a
  low figure. To hold a net to its current at every layout and fab gate,
  declare it in kforge.toml instead (`[nets.VBUS] amps = 2, source =
  "J1"`): PCB-AMPACITY runs the same sweep.
