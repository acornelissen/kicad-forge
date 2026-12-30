# Field notes: fab output, flex tails and enclosures

Lessons from real board work. Where a gate or a command now covers one,
the note names it; the rest kforge does not enforce yet. Read
before plotting, ordering, drawing a flex tail or fitting a board to a
case.

## Fab output and verification

- **Check tented via clearances against both mask layers.** A clean
  DRC and an empty via-in-pad report still left only 0.055 mm between a
  drill rim and a nearby solder mask opening. Measure from each via centre
  to the nearest opening on each face and subtract the drill radius.
  Include mask graphics and footprint overrides. Compare with the project's
  chosen margin and confirm tenting with the fabricator. PCB-VIAPAD now
  does this: it reports the thinnest web on each face, and with
  `[board] via_mask_margin_mm` set, fails a web under it (key
  `mask_web:<x>,<y>:<F|B>`).

- **Count factory through-hole joints after BOM and placement exclusions.**
  A power board had nine plated holes in four wire groups, all for hand
  wiring after delivery. An order summary based on drills alone asked for
  factory through-hole assembly even though every placed part was SMT.
  Apply DNP and placement filters before counting joints (`board fab`'s
  assembly block does, and lists the other holes as hand-wired). Check each
  board's via treatment separately when a project has several PCBs.

- **`kicad-cli sch export bom --group-by` writes ranges.** A grouped line's
  Reference field reads `LED1-LED149` or `SW1-SW3`, not a comma list, so
  counting commas costs one LED where there are 149. Expand `X1-Xn` before
  pricing, or check each line against the `${QUANTITY}` field (2026-11-03).
- **At JLCPCB, a hole under 0.3 mm can quadruple a small 4-layer order.**
  Any drill under 0.3 mm, 0.25/0.45 vias and the 0.2 mm holes in KiCad's
  stock `_ThermalVias` lands alike, makes JLCPCB require the 4-wire Kelvin
  test: GBP 8.56 -> 33.44 a board on a 38 x 24 mm 4-layer quote
  (2026-10-17). Design to their 0.3/0.45 standard via, set the net classes'
  `via_drill` and `min_through_hole_diameter` to 0.3 so DRC refuses anything
  smaller, and copy any `_ThermalVias` land with its drills opened to 0.3
  (the 0.5 pads keep a 0.1 ring). FAB-DFM now refuses a 4-layer JLCPCB
  board with a plated hole under 0.3 mm, as the cost cliff `kelvin_test`,
  unless it is accepted. On a routed board, `kforge board fixvias`
  resizes every via to the Default class without moving copper when the pad
  stays 0.45 (92 vias, none moved). The ring is then 0.075: lower
  `min_via_annular_width` to match.
- **Swapping a footprint orphans its rotation fact.**
  Changing a part's footprint id (a copy of a stock land with larger
  thermal-via drills, see above) makes `kforge board sync` replace it.
  `kforge board fab` then refused the CPL ("rotation facts for another
  footprint") because a rotation fact holds only on the footprint it was
  measured on: re-measure and record with `kforge facts verify-rotation
  REF --record`. The replaced footprint also came back with its
  stock reference label on silk, 7 PCB-SILK overlaps that `labels` had long
  since cleared; sync now keeps a replaced part's label where it was, so
  `kforge board labels` is only needed again when the new footprint is a
  different shape. (MRBP v3, 2026-10-17.)
- **Cutting a JLCPCB PCBA quote.** Each unique Extended part costs a loading
  fee, and plain passives are the easy ones to move to Basic: check every
  BOM line's `componentLibraryType` (`kforge source search Cxxx --json`:
  "base" or "expand") before ordering, not only the ICs. **Only swap a
  value the circuit leaves free.** On one board a 1.8k (C25871, Extended)
  was replaceable by a Basic 2.2k (C25879). The same pass swapped a 27R
  USB series resistor (C25100) for a Basic 22R (C25092), where the RP2350
  datasheet requires 27R; the board was ordered that way before
  SCH-DATASHEET could say so. It refuses that now, wherever a part's fact
  states the value (MRBP v3; corrected 2026-12-09: this note used to
  recommend that swap).
  ENIG is not required for a 0.4 mm QFN at JLCPCB; set the finish with
  `kforge board stackup --finish "HAL lead-free"` so the job file and
  FAB-STACKUP agree with the order form.

- **Never plot from stored board settings or the GUI dialog.** Plot-setting
  drift caused two of six blockers in one review: drill marks on every layer
  including the profile, and a stale `subtractmaskfromsilk` that would have
  put silk on 517 pads. `kforge board fab` spells out every flag itself,
  FAB-LAYERS refuses a gerber export in a task file that names no layers,
  and FAB-PACKAGE refuses a package the board, its house or its settings
  moved on from. For any plot kforge does not make, spell out every flag
  in a task that lives in git, and never use `--board-plot-params`.
- **A severity-filtered DRC lies.** KiCad's most expensive checks
  (`silk_over_copper`, `silk_overlap`, `footprint_symbol_*` parity) are
  warnings. A board "passed" with 199 silk-over-copper violations. Run
  full-severity checks (`kforge gate --stage layout` / `fab`) before believing
  a board is clean.
- **A clean DRC can mean an unarmed rule set.** One DRC passed with a 3.3 V
  rail that had zero vias, because `min_connection` was 0.0. PCB-ARMED now
  refuses a board whose minimums read zero or whose checks are set to
  ignore, and `kforge board rules` sets them to the fab house's floor.
- **Obstacle models miss categories.** A free-space scan that checks
  courtyards, pads and silk but not tracks will place a part on a signal.
- **Analyzer caches lie.** Cached `analysis/` runs have handed review agents
  data for the wrong board. Re-derive from raw files, or run analyzers in an
  isolated directory.
- **Export STEP with `kforge board step`, not bare kicad-cli.** Without
  `--subst-models` KiCad drops every part whose footprint names a .wrl (89 of
  107 on one board), and it ignores a model's scale in the footprint. The
  command passes the flag, refuses a scaled model, and fails if any modelled
  part has no body in the STEP. It also measures each body that has a body
  fact (`kforge/facts/bodies/`, or the repo's own `kforge.facts/bodies/`)
  from the face its part is mounted on, and refuses one more than 0.15 mm
  off. KiCad 10 mounts parts 0.085 mm beyond the bare laminate on each
  side, not on the board's nominal faces, so measure from where the parts
  sit, not from the board's thickness.
- **KiCad 10.0.3's macOS bundle lacks many stock 3D models** (2026-10-15,
  MRBP v3). `kforge board step` refused six parts whose stock footprints name
  a `${KICAD10_3DMODEL_DIR}` .step that is not in the 3.1 GB bundle:
  QFN-60-1EP_7x7mm_P0.4mm_EP3.4x3.4mm, VQFN-16-1EP_3x3mm_P0.5mm_EP1.6x1.6mm,
  TDFN-8-1EP_2x2mm_P0.5mm_EP0.8x1.2mm, Texas_X2SON-4_1x1mm_P0.65mm,
  USB_C_Receptacle_HRO_TYPE-C-31-M-12 and JST_PH_S2B-PH-SM4-TB.
  `kforge board sync` now prints a note naming each fitted part's model
  that is not on the machine, and `kforge board step` checks them all
  before it exports. Fetch missing ones (kicad-packages3D, or the maker's
  model) into the board's own library. It is a note and not a gate: KiCad's
  Docker image has no 3D library at all, and `kforge doctor` says whether
  this machine has one. A model path's variables are resolved from the
  environment, then KiCad's Configure Paths (its `kicad_common.json`, the
  newest version's), so a model under easyeda2kicad's `${EASYEDA2KICAD}`
  is checked too; one under a variable neither names is left to KiCad.
- **kicad-packages3D no longer holds generic QFN/DFN models** (checked
  2026-10-15 on master, dev, v5, v6 and tags 5.1.12-10.0.7): fetching the
  missing ones from KiCad does not work. EasyEDA (easyeda2kicad --3d) has
  them, with caveats: its STEP origin is not the footprint origin (USB-C
  and JST-PH needed rotate/offset), its generic QFN-16 3x3 is 0.76 mm tall
  where TI's RGT is 0.80-1.00, and its files are CRLF (git normalises them,
  so record hashes after commit). Verify bbox, seat, pad coverage and pin 1
  per model before trusting a board STEP (MRBP v3 pcb/scripts/check_models.py).
- **The fab picks the panel, so read it off the working Gerbers.** NextPCB
  panelised dyad.ink main (2026-10-17) 1-up with 5 mm rails V-cut onto both
  long edges and the short edges routed free. Side switches on a long edge
  (EVQP7, knob 3.55 mm from the back of a 2.9 mm body) stood 0.10 mm over
  the V-cut while their pads were 0.75 mm in. FAB-PANEL measured pads only
  then; it now refuses any courtyard past the board edge (`overhang:REF`)
  with no setting needed, and with `[board.panel] edge_keepout_mm` declared
  it holds pads and courtyards that far in. It cannot know which edges the
  fab will put rails on: before approving, find them in the working
  Gerbers and check the parts along those edges.
- **A tab with mouse bites has a least width.** JLCPCB asks for 5 mm (4 mm
  without holes). dyad.ink Rev B's rails and ICARUS's coupon panel were
  both drawn at 3 mm, and KiCad's own MouseBites_5x0.50mm_P1.00mm_Tab3.0mm
  footprint is named for a 3 mm tab too. FAB-TABS measures each tab at its
  narrowest, but only on the board it is given: when a script adds the
  rails just for plotting, run `kforge gate --stage fab --pcb` on that
  copy as well.
- **A card or plug needs its path kept clear.** dyad.ink main was ordered
  with an 0603 in front of its microSD socket. The card rides about
  0.62 mm above the board over the tail row, so the part blocked it, and
  DRC, courtyards and every gate passed. PCB-MATING now fails a socket,
  FPC or USB part with no rule area refusing footprints in its path (a
  mating fact in `mating/`, or KiCad's own connector libraries). Draw it
  in the footprint; DRC then enforces it.
  Start the area at the front of the part's own pads: Freerouting's DSN
  export reads the area as a wire keepout too and can't reach pads inside
  it.
- **Reviewing a fab's working Gerbers (Genesis CAM).** Diff each layer
  against what you uploaded, on board only; the netlist compare they send
  doesn't see removed copper that wasn't a connection. gerbonara refuses
  their files until you rewrite aperture macro primitive 22 (lower-left
  rectangle) as 21 with the centre at lower-left plus half the size, and
  turn `%SRX1Y1I0J0*%` into `%SR*%` (or drop it when it is the only SR).
  Their `.drl` is a Gerber of flashes, not Excellon, in inches. Expected
  changes, none a defect: PTH drills +0.10 mm and vias +0.05 (vias in tight
  spots keep their size), isolated inner pads removed, 0.6 mm relief holes
  in notch corners, copper and tooling holes on the rails, mask and paste
  drawn over cutouts.
- `kicad-cli jobset run` exists, but `.kicad_jobset` has no published schema
  and is GUI-authored. Use explicit flags unless a GUI-made jobset is
  committed.
- **`verify-rotation` matches by pad number, so renumbered contacts read as a bad fit.**
  CK KMR221GLFS (C72443): EasyEDA numbers the four contacts 1-4 and adds pad 5, a ground
  pin; KiCad's KMR2 land numbers them 1,1,2,2 and has no ground pad. It reports NO GOOD
  FIT at any angle though the contacts land correctly at 0 with a 0.36 mm origin offset.
  Compare `component_pads()` by hand before believing "wrong part" (2026-11-08).
- **Two numbered pads fit both ways round, with no residual.**
  A side switch (C139802) has two terminals and two mounting tabs. The project
  footprint left the tabs unnumbered, so `verify-rotation` fitted the terminals
  alone, gave 0 with a 0.0 mm residual, and the button would have been soldered
  facing into the board. FAB-ROT passed. JLCPCB's preview showed it (2026-12-29);
  the angle is 180. Since 2026-12-30 `verify-rotation` checks the pads the
  numbers left out by where they land, and gives no angle (`UNPAIRED PADS`) when
  one lands on nothing. Facts recorded before then were not checked this way:
  measure again any part with tabs or a locating post, and look at every edge
  part in the preview before paying. kforge's own fact for the Cherry MX
  C49234237 was wrong this way until then: 180 by pin number, 0 by its post.
- **A switch's bussed terminals don't each need a via.** A 4-pad tact switch numbered 1,1,2,2 is
  joined inside. Setting the footprint's `SetDuplicatePadNumbersAreJumpers(True)` makes KiCad's
  connectivity and DRC accept one route per pair, which took a stuck via out of a KMR2 pad
  (2026-11-08). Reloading the footprint from the library drops the flag.
- **A polarised two-pad part can measure right and place backwards.**
  `verify-rotation` matches pads by number, so it is only as good as the
  two libraries agreeing on which pad is 1. MRBP v3's RP2350 VREG inductor
  (C42411119): our pad 1 is Abracon's dot, EasyEDA draws the dot (silk and
  document layers) on its pad 2. It measured 0 with a clean fit and would
  have put the dot on VREG_LX. The tell in JLCPCB's preview is its pink
  polarity dot opposite the board's silk dot (2026-10-19). Since 2026-12-09,
  `verify-rotation` compares the dots: where both footprints draw a small
  circle on silk or fab (EasyEDA: silk or document layer) and they mark
  different pads, it gives no angle and says which one puts the dots
  together. It reads dots only. A diode's bar or an LED's chamfer is not
  read, so for those still check which pad EasyEDA marks, not just the fit.
  Check the symbol pin functions and the manufacturer's underside drawing
  before using the angle. C440449 and C440448 label pin 1 anode and pin 2
  cathode in EasyEDA. KiCad LED_PLCC_2835 labels them K1 and A2. Matching
  numbers gives 180° with a 0.009 mm residual and reverses the diode.
  Matching functions gives 0°. C49435764 also numbers the anode 1, but its
  large terminal is the anode. Turning it to fix polarity leaves that terminal
  on the small land. Check both pad widths before changing a rotation.
  Check dated 2026-12-26. Since then `verify-rotation` pairs pads by role
  where both symbols name anode and cathode, and refuses a pairing whose
  pad sizes clearly disagree; the shipped facts for these three were
  corrected. Where EasyEDA's symbol numbers its pins without names (C475394
  names them 1 and 2) it still pairs by number, and only the pad sizes are
  checked: confirm the polarity from the datasheet.

## FPC tails and their connectors

- **Cycle a hinged cable before committing to a connector.** On dyad.ink
  Rev A the flex walked out even after a stiffener change. Rev B tries
  FH34D tab locks. Its 30 signal positions sit between two grounded locks,
  with two additional grounded mounting pads. Mirror the signal positions
  only. Check notch clearance separately from stiffener coverage. The
  [22.6 mm trial](https://github.com/acornelissen/dyad.ink/blob/main/docs/rev-b-order.md)
  leaves 0.12 mm from finger copper to a notch against a 0.30 mm supplier
  rule. Confirm the exception with the shop and measure retention in the
  working hinge before a batch order (2026-12-23).

- **Place an FPC connector from the tail's length, not from where it fits.**
  A tail folded back under its display has a fixed length, so the
  connector's distance from the fold sets how far the loop sticks out:
  (tail - pi x bend radius - connector depth) / 2. A rough placement put a
  memory LCD's connector 4.75 mm inside the display edge against a 13.63 mm
  tail (Sharp LD-29205C Fig. 14-1), pushing a 3.7 mm loop over a row of
  1206 capacitors (dyad.ink, 2026-10-06). On that drawing the side
  view's "4.5" is the stiffener length, not the tail: read every tail
  dimension off a high-resolution render, and to scale against a known width.

- **Every gate passing says nothing about whether an FPC reaches its
  connector.** A board passed the fab gate with four panel FPC connectors
  13 mm short of where their tails end, one 1.4 mm off its tail's centre
  line, and no path for the fold through the board (dyad.ink, 2026-09-27).
  Check three things in the mechanical model before layout: the tail's end
  after its fold (length from the glass minus the bend's arc), the tail's
  centre line, and a notch or slot where the fold passes the board.
- **An FH34SRJ (back-flip) takes the FPC on its retention-tab side**, away
  from the signal leads (Hirose FH34 catalogue p6, p18). Two hinge
  connectors "facing each other" were both placed opening away from the
  flex because the lead row was read as the opening.
- **A 180 degree fold about an axis along the glass edge keeps each
  contact's x.** Seen from the other side of the board, pin 1 swaps sides;
  that mirror, not the fold, is what the pin-1 check has to get right.
- **No parts under a tail** on the component side (Hirose FH34 p18). `kforge
  board sync --parts-keepout LAYER` makes each closed loop a footprint-only
  rule area, so copper can still run underneath.
- **KiCad cannot store a single-layer board.** `SetCopperLayerCount(1)`
  reloads as 2 (KiCad 10.0.3), so a single-layer flex is a two-layer board
  with B.Cu empty. Say so in kforge.toml, `[boards.<name>] layers = 1`, with
  `fab = "jlcpcb-flex"` and the `stiffener_layer` it is drawn on: `kforge
  board fab` then plots only the front and the stiffener, and FAB-FLEX fails
  copper on B.Cu or a stiffener that is missing or not filled.
- **Say what the stiffener is, not only where.** The drawing gives its
  shape; the order also needs its side, material and thickness. Declare
  `stiffener_side = "B"`, `stiffener_material = "PI"` and
  `stiffener_thickness_mm = 0.2` beside `stiffener_layer`. FAB-FLEX fails
  a flex board without them, or with a material or thickness the house does
  not list (`kforge facts show fab` lists them), and `kforge board fab`
  writes them into the job file's stiffener entry.
- **Draw the stiffener in the contact-end footprint**, filled, on a user
  layer. It belongs with the connector's spec (FH34: 2.5 mm from the tip),
  and JLCPCB reads it as filled polygons on a gerber layer of its own.
- **Size the stiffener from the stack under the contacts, not the finished
  thickness.** JLCPCB's 0.11 mm single-layer flex includes 0.05 mm of
  coverlay, which is cut away over the gold fingers, so the contacts stand
  on 0.06 mm. "0.11 + 0.20 stiffener = 0.31" was really 0.26, under an
  FH34SRJ's 0.27 minimum (dyad.ink, 2026-10-06). JLCPCB's own
  capabilities page (0.225) and PI calculator (0.25) disagree for 0.3 mm, and
  neither says whether the stiffener figure includes its adhesive: ask.
- **A single-layer flex cannot be autorouted.** Freerouting joins a
  multi-pin net (GND on four fingers) as a tree and leaves it open. Give
  each conductor its own net on the flex and draw it with `kforge board join`.

## Enclosure fit

- **A fit check against the board's STEP sees each receptacle, never the
  plug in it or the cable leaving it.** A printed case passed every
  clearance test against `kforge board step`'s parts, then had no room for
  the antenna's U.FL plug on the module, no path for its 150 mm cable, and
  too little for the cell's plug and leads (dyad.ink,
  2026-11-04). `kforge board step` now adds each mated plug that has a
  plug fact (`kforge/facts/plugs/`) as a solid named `<ref> mated plug`,
  so a check that reads every solid keeps clear of it. A part without one
  gets nothing: write its fact from the connector maker's mated drawing
  (U.FL with 1.13 mm cable: 2.5 mm max high, 4 mm reach, Hirose U.FL
  catalogue p2). The plug is all it adds. Route each cable to where it
  goes yourself, with its length budget: a cable's datasheet length runs
  from connector to the far part's edge, and its exit point along that
  edge may not be dimensioned at all (Kyocera AVX W3).

### Check same-net spacing on the finished copper

A clean clearance report can hide a thin slot between tracks on the same
net. [JLCPCB](https://jlcpcb.com/capabilities/pcb-capabilities) lists
0.25 mm for same-net track spacing. Two parallel power tracks 0.7925 mm
apart on centre, 0.40 and 0.80 mm wide, left only 0.1925 mm between
edges. Widening the short branch to 1.05 mm made them overlap by
0.1325 mm. Check the plotted union including pads and pours before
changing a route. Refill and run clearance checks again. FAB-DFM now
measures it on a board whose fab profile publishes the figure (JLCPCB):
each gap between two tracks of one net narrower than the house allows is
a `same_net_gap:<net>@<x>,<y>` finding, unless the net's pads or pour
fill it, the two tracks are joined right beside it, as at a bend, or its
two sides are two pads of one part: tracks onto adjacent pins of a
fine-pitch part leave only the footprint's own pad gap, which the house
etches between pads of different nets too.
