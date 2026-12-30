# Field notes: KiCad's files, headless editing and SKiDL

Lessons from real board work. Where a gate or a command now covers one,
the note names it; the rest kforge does not enforce yet. Read
before editing a KiCad file by any means, writing a SKiDL circuit or
running KiCad in CI.

## KiCad file gotchas

- **A category set to "ignore" reports nothing.** PCB-ARMED refuses any DRC
  category a gate owns that the project sets to ignore, and SCH-ERC any ERC
  check, except the few KiCad 10 itself leaves off in a new project
  (`missing_courtyard`, `track_not_centered_on_via`; in ERC
  `single_global_label`, `four_way_junction`, `simulation_model_issue`,
  `footprint_filter`). A project first made in an older KiCad can carry
  `pth_inside_courtyard` and `npth_inside_courtyard` as ignore: 9 of 17
  projects checked did (2026-12-06). Set them to warning in Board Setup, or
  accept each with a reason.

- **Design rules live in the `.kicad_pro`, not the `.kicad_pcb`.**
  `pcbnew.LoadBoard()` on a copied board without its project file silently
  uses KiCad defaults (0.000 mm clearance, 0.250 mm hole clearance) with the
  geometry intact. One board's hole-clearance count went from 3006 to 3864.
  Run rule checks in place, or copy the `.kicad_pro` alongside, and refuse to
  run when a constraint reads 0. kforge does both: PCB-ARMED refuses a
  board whose minimums read zero, and a `--dry-run` copies the project
  file with the board.
- **What the Specctra DSN export keeps** (KiCad 10.0.3, a board loaded from
  disk with its `.kicad_pro`, checked 2026-10-01): every net class with its
  clearance, width and via, and a structure rule at Default's clearance.
  What it drops: copper-to-edge clearance (`min_copper_edge_clearance` 0.5 in
  the project, nothing in the DSN), so Freerouting will run copper to the
  edge and only DRC catches it. A board built in memory with no project
  file exports KiCad's defaults instead; patch the DSN text (via padstack,
  clearance) for that case.
- **Reported, not reproduced here** (eda-mcp's `dsn_rules.py`, 2026-09-19):
  Freerouting 2.0.1 cannot name a class with an underscore in a
  clearance pair, and KiCad exports Default as `kicad_default`; a via rule
  is expected even when net classes declare none. kforge runs Freerouting
  2.4.1; check these before relying on class-pair clearances.

- **A unitless value voids the whole `.kicad_dru`, silently** (KiCad 10.0.3,
  2026-10-15, MRBP v3). A custom rule written `(constraint clearance (min
  0.1))` instead of `0.1mm` made KiCad drop every rule in the file with no
  message; a 0.3 mm test rule changed nothing until written `0.3mm`. Always
  give units, and prove a new rule bites by tightening it once and watching
  DRC change.
- **A pour depends on the files beside the board, and on the KiCad that
  made it** (KiCad 10.0.8, 2026-12-07, MRBP v3 and T45 v6). A copy of a
  board without its `.kicad_pro` and `.kicad_dru` pours differently: MRBP's
  board alone in a scratch folder read 135 to 430 changed pixels a layer
  against a fresh pour, and 0 with both files beside it. Copy all three, and
  rename them together. Separately, a board poured by an earlier 10.0 and
  re-poured on 10.0.8 differs by a few scattered single pixels on copper
  that has not moved; PCB-ZONEFILL sets those aside, and a re-pour on the
  current KiCad takes them to zero.
- **KiCad compares a board only with a schematic of its own name** (KiCad
  10.0.8, 2026-12-07, dyad.ink's hinge flex: one schematic, five boards of
  different lengths). `kicad-cli pcb drc --schematic-parity` looks for
  `<board>.kicad_sch` beside the board. When it is not there it prints
  "Failed to fetch schematic netlist for parity tests", exits 0 and writes
  an empty `schematic_parity` list, which reads as a clean comparison.
  Copying the board, the schematic under the board's name, its sheets and
  the project into an empty folder is enough for the comparison to run: it
  needs no library tables. PCB-PARITY does this when the run names a
  schematic that is not the board's namesake.

- **A `.kicad_dru` rule can replace a pile of re-keyed accepts, but not
  for copper that touches the edge.** KiCad 10.0.3, dyad.ink Rev B main,
  2026-12-13: a mid-mount USB-C in a notch drew 24 copper_edge_clearance
  findings, and its fanout stubs' keys changed on every route. `(constraint
  edge_clearance (min 0mm))` cleared the stubs and a shell pad 0.34 from
  the edge, but the 13 pads that touch it (0.000) are flagged whatever the
  rule says; they stay accepted, and their keys hold once the rule is in
  (the description loses its constraint text). Type the condition, `(A.Type
  == 'Pad' && A.memberOfFootprint('J1')) || (A.Type == 'Track' &&
  A.intersectsCourtyard('J1'))`: KiCad evaluates the pair both ways round,
  so a bare `A.intersectsCourtyard` also matches an Edge.Cuts segment
  through the courtyard and exempts all copper along it. Refill after any
  rule change: a fill made under the looser rule shows up as new
  zone-to-edge findings. For a never-fitted pogo landing, `(constraint
  zone_connection solid)` ends its starved-thermal findings.

## KiCad 10 headless editing

The toolchain kforge drives: a SKiDL circuit drawn by `kforge sch render`
(a sheet is edited as text only in the cases `schematic.md` lists),
headless SWIG `pcbnew` for boards, the Freerouting CLI for routing, and
`kicad-cli` for ERC, DRC and export. The KiCad GUI is for the person to
look and to review, not for the agent to work in. The notes below are for
anyone writing a script of their own against these tools; kforge's own
commands already do what they say.

- **kicad-mcp is retired** (2026-09-13). Don't reach for it; use the
  toolchain above.
- **Don't use the IPC API (`kipy`) yet.** In KiCad 9 and 10 it only talks to
  a running GUI and cannot plot or export. Revisit at KiCad 11.
- **pcbnew needs a `wx.App`.** Use KiCad's bundled Python
  (`/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/3.9/bin/python3`)
  and create `wx.App(False)` before `pcbnew.LoadBoard()`. Without it, or with
  a wrong path, `LoadBoard` returns `None` instead of raising: always assert it.
- `board.Zones()` returns a plain tuple in KiCad 10: use `len()`, not
  `.GetCount()`.
- Prefer pcbnew over text surgery for anything structural (footprints, vias,
  nets, zone refills). It manages UUIDs and net bookkeeping. Never text-edit a
  `.kicad_pcb` at all (hook-enforced).
- `pcbnew`'s `SetField()` creates **visible** text on F.SilkS. One board
  shipped 84 LCSC numbers printed across its pads this way, and kforge's own
  `board sync` put 466 (LCSC, MPN, SKiDL line and tag) on dyad.ink's main
  board. Hide each field after setting it; sync now does. KiCad's DRC names
  no item for these (`silk_overlap` with an empty item list), so hiding the
  Reference fields looks like it changes nothing: list every field with
  `fp.GetFields()`, not just Reference and Value.

### pcbnew SWIG under KiCad 10 (`kforge/board/_swig39.py`)

- **The zone filler segfaults on a board built in memory.** It reads
  net-class clearances from the project, which only a board loaded from
  disk carries. Save, then pour in a fresh process.
- **Take things off with `Delete(item)`, not `Remove(item)`.** `Remove`
  hands the item to Python, and once Python frees it, later pcbnew calls in
  that process can return an opaque `SwigPyObject`: a second `LoadBoard`,
  `FootprintLoad`, a footprint's `GraphicalItems()`. The error shows up far
  from its cause. If you must use `Remove`, keep the item in a list until
  the script ends. An earlier note here blamed the second `LoadBoard`; three
  loads in one process work when nothing was removed (10.0.9, 2026-12-30).
- **Teardown can segfault** after everything is saved, when the board has
  filled zones. End the script with `os._exit(0)`. It skips Python's
  stdout flush, so `print` output piped to another process is lost and a
  successful run looks silent: flush stdout first. One silent run was
  re-run on its own output and only a safety assertion stopped it deleting
  what it had just added.
- **Replace zones with `board.Delete(z)`, not `Remove`**: removed zones left
  the next fill crashing.
- **No stackup API.** `GetStackupDescriptor()` is an unwrapped
  `SwigPyObject`. `kforge board stackup --finish ENIG --copper-oz 1` sets
  both instead: kforge's one text edit of a board file, checked by reading
  it back through kicad-cli. It creates a stackup only for 2 copper layers.
  On a multilayer board that already has one, `--inner-copper-oz 0.5
  --dielectric 1=0.1 --dielectric 2=0.475 --dielectric 3=0.1` sets inner
  copper and each named dielectric; thinner copper with no dielectric
  named makes a thinner board, never a guessed core. `kforge board sync
  --copper-layers 4` writes no stackup: set cores and prepregs once in
  Board Setup.
- `pcbnew.LSET.AllCuMask(n)` for the copper layers; `LSET & LSET` is not
  supported.
- The `assert "traits" failed ... create wxApp` line on stderr is noise.
- **`pcbnew.SaveBoard` rewrites the `.kicad_pro` beside the board** with
  KiCad's current defaults (on ICARUS rev-b, `"td_enabled": false` in each
  teardrop block and the meta version), even when only a footprint field
  changed. Check `git status` after a script and restore the project file
  unless you meant to change it.
- **`ZONE.GetLayerName()` can name the wrong layer.** On KiCad 10 it said
  F.Cu for a pour on In2.Cu alone, which made a gap on F.Cu look filled.
  Ask the board instead: `board.GetLayerName(zone.GetLayer())`, or
  `zone.GetLayerSet().Seq()` for a pour on several layers.

### KiCad in CI (`ghcr.io/kicad/kicad`)

- **Run the container as root** (`options: --user root`). The image runs as a
  non-root `kicad` user, the runner mounts the workspace owned by root, and
  `actions/checkout` fails with EACCES on `/__w/_temp` before any KiCad step.
- **Write the global library tables yourself.** A fresh install has no
  usable `sym-lib-table` or `fp-lib-table` until the GUI first runs, and the
  templates in `/usr/share/kicad` only chain to others through variables a
  job does not set. ERC then reports every KiCad library symbol as
  `lib_symbol_issues` and every footprint as `footprint_link_issues`. Write
  `$HOME/.config/kicad/10.0/sym-lib-table` (`11.0` on KiCad 11) and `fp-lib-table` naming every
  `.kicad_sym` and `.pretty` under `/usr/share/kicad` (223 and 155 in the
  10.0 image, 2026-09-24). A project's own libraries also need a
  `.kicad_pro` beside the schematic, or its tables are never read.

- **KiCad 10 keeps a local history per project** in `.history/`, itself a
  git repository. Saving a board (pcbnew or `kforge board sync`) creates it,
  and `git add` of the project folder then fails. Ignore `.history/`.

### KiCad 11 (checked on 11.0.0-rc1, 2026-12-19)

- **A board saved by KiCad 11 places a footprint differently.** It writes
  `(transform (translate X Y) (rotate R) (scale 1 1))` where KiCad 10
  wrote `(at X Y R)`; the side stays in `(layer ...)`, so a part on the
  back still reads `(scale 1 1)`. A reader that knows only `(at ...)` puts
  every part at (0, 0), unturned, and PCB-OUTLINE, PCB-BODY, PCB-ESCAPE and
  FAB-PANEL then fail every part. kforge reads both, and refuses a
  footprint scaled any other way. Pads keep `(at ...)`.
- **A footprint file saved by KiCad 11 is wrapped:** `(kicad_footprint_lib
  (version 20261031) (generator ...) (generator_version "11.0") (footprint
  "NAME" ...))`, the version on the wrapper, not the footprint. KiCad 11
  reads the bare `(footprint ...)` too (its own stock library ships bare);
  KiCad 10 cannot load the wrapped file ("Unable to load library"), nor a
  bare one stamped newer than its own 20260206 (10.0.9). `kicad-cli fp
  upgrade` on 11 writes the wrapper, so `kforge lib footprint` and `kforge
  lib courtyard` write the footprint bare at version 20260206 or older;
  that opens in 10 and 11 both.
- **KiCad 11 renamed `min_text_thickness` to `min_silk_line_width`** in the
  `.kicad_pro` (design settings schema 4) and the `text_thickness` DRC
  check to `line_width`, which now holds silk lines as well as text.
  Opening a KiCad 10 project carries the value across. A minimum raised to
  a house's 0.15 mm floor then flags every 0.12 mm silk line in KiCad's own
  footprints: 37 `line_width` findings, one key per footprint, on the
  worked example, which KiCad 10 passed. Written under the old name into a
  project KiCad 11 has saved, the rule is ignored. `kforge board rules`
  now puts a house's floor in a `.kicad_dru` rule, `(layer "?.Silkscreen")
  (condition "A.Type != 'Graphic'") (constraint text_thickness ...)`,
  which holds text, text boxes and dimensions but not drawn shapes, on
  10.0.9 and 11.0.0-rc1 alike (11 reads `text_thickness` as `line_width`).
- **DRC report:** each violation gains `pos` and `layer`, KiCad lists a
  pair's items in another order, and a clearance description reads
  `(netclass 'Default' clearance 0.2000 mm; ...)` for KiCad 10's
  `( clearance 0.2000 mm; ...)`. A finding key digests that text, so an
  accepted clearance finding must be accepted again on 11. Twelve DRC
  categories are new (`copper_outside_board`, `hole_aspect_ratio`, five
  microvia checks, three net-chain checks, `footprint_scaled_with_pads`,
  `via_stitch_overlap`) and `zones_intersect` is gone; the table in
  `kforge/gates/drc_types.py` names an owner for each.
- **A bare-parent symbol vanishes whole.** KiCad 10 keeps the part in the
  netlist on a placeholder net (`Net-(U99-Pad??)`) with none of its pins;
  KiCad 11 drops it from the netlist altogether. ERC passes on both.
  SCH-SUBUNIT catches it before either.
- **Library variables and settings.** KiCad 11 sets `KICAD11_SYMBOL_DIR`,
  `KICAD11_FOOTPRINT_DIR` and `KICAD11_3DMODEL_DIR`, and keeps its tables in
  `~/.config/kicad/11.0`. kforge reads either KiCad's variables, preferring
  the installed KiCad's. SKiDL 3.0 knows no KiCad 11 tool; its KICAD10 tool
  still writes a netlist kforge reads, with `KICAD10_SYMBOL_DIR` pointed at
  11's symbols.
- **KiCad 11's container has no pcbnew**, so board commands cannot run in
  it. Its headless `kicad-cli api-server` answers kicad-python 0.9.3's
  `get_board()` and `save_as()` only when started with the `.kicad_pcb`;
  given the `.kicad_pro` it has no handler for either.

### SKiDL circuits

SKiDL (MIT) is a sound way to write a circuit, and kforge draws it
(`kforge sch render --circuit board.py`), because SKiDL's own schematic
output is not usable. Both 2.3 and 3.0 work: a 74-part board's netlist
came out the same under each, part for part and net for net, and drew
byte-identical schematics (MRBP v3, SKiDL 2.3.0 and 3.0.0, 2026-12-09).
The one difference is the order the sheets are listed in the netlist's
header, which nothing reads.

- **Let kforge run the circuit.** SKiDL writes `.log`, `.erc` and
  `_sklib.py` files into the working folder and warns about every KiCad
  version whose symbol variable is unset. `--circuit` runs it in an empty
  folder with `KICAD10_SYMBOL_DIR` set, which is what each board repo's
  own capture script used to do by hand (2026-12-06).

- **Don't use `generate_schematic()`.** On a 40-part sheet its router gave up
  after 10 minutes (`RoutingFailure`). With every net stubbed it finished in
  20 s, but crammed everything into one corner with text overlapping pins.
- **Tag every part** (`Part(..., tag=ref)`). Untagged parts get a random tag
  each run, so generated output changes on every build.
- `NC` and `default_circuit` live in `builtins`, not the `skidl` module.
- `pin.is_connected()` is False for a pin marked NC; check `NC in pin.nets`
  to tell a deliberate NC from a forgotten pin.
- SKiDL's netlist carries no `pinfunction`, so nothing can match its pins by
  datasheet name. The netlist kicad-cli exports from the rendered sheet does.
- **Net names are not identity.** Two `Net("SPI_SCLK")` calls make
  `SPI_SCLK` and `SPI_SCLK_1`. Create each board net once and pass the object
  to every sheet function that uses it.
- **Power flags.** A net fed only through a passive (a 0 ohm link, a
  connector) or with no driver at all (GND) fails ERC's
  `power_pin_not_driven`. Add `Part("power", "PWR_FLAG")` with a `#FLG` ref;
  `kforge sch render` draws it and drops it from the round trip, since KiCad
  leaves it out of the exported netlist. SKiDL logs "No footprint" for it;
  `kforge sch render` leaves that line out, with SKiDL's other lines that
  say nothing about the circuit (fp-lib-table, a tag warning from Python's
  import machinery). The log `--out` keeps has them all.
- **Primed pin numbers.** `part["1'"]` returns pin 1, not pin 1' (tactile
  switches such as Panasonic EVQP7 number their pads 1, 1', 2, 2'). Pick
  such pins from `part.pins` by exact `num`. An open-pin check before
  `generate_netlist` catches the miss.
- Every rendered part carries a `SKiDL Line` field (`parts.py:38`), so an
  edit to a shared parts module rewrites every sheet. It is cosmetic churn,
  not a connectivity change.
- **ESP32-S3 modules:** UART0 is named `TXD0`/`RXD0` (pins 37/36 on
  WROOM-1/1U), not IO43/IO44, and GND is three pins (1, 40, EPAD 41), so a
  golden netlist must list the module's GND by number. On R8 (octal PSRAM)
  parts, IO35 to IO37 are taken and must be NC.

### Schematic text edits

- Capture a baseline `kicad-cli sch erc` before editing so any new violation
  is provably yours. Count occurrences before and after (`grep -c`); an
  over-broad replace is the main failure mode.
- The `.kicad_pcb` carries its own `Value`/`LCSC` per footprint. Change both,
  or `--schematic-parity` DRC (correctly) complains. If a real part number
  can't be resolved, write a loud placeholder (`TBD-...`), never the old one.
- An earlier finding (2026-08-09) that new `lib_symbols` definitions can't be
  added by text at all predates the sub-unit naming rule SCH-SUBUNIT checks
  (2026-08-14). Treat it as superseded. If a splice still fails with
  SCH-SUBUNIT clean, record the case here. The fallback: place one instance
  of the symbol in the GUI and save, then text-edit from there.
