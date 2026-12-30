# Changelog

What changed in each release of kicad-forge, newest first. Each entry is
the release's own notes; the same text is on its
[GitHub release](https://github.com/acornelissen/kicad-forge/releases).
A change is added under **Unreleased** in the commit that makes it.

This is a 0.x project: gate names and file formats may still change
between minor versions, and an upgrade can refuse a board the last
version passed. After upgrading in a board repo, run `kforge harness
sync` and then the gates.

## Unreleased

## 0.12.0 (2026-12-30)

This can fail a board 0.11.0 passed: one with a JLCPCB part that has too
few on the shelf for a single board, or one that breaks a requirement of
the three parts that now have facts.

- **SRC-LIVE fails a JLCPCB part with less stock than one board needs.**
  With no `build_qty` set, any stock above zero passed. T45 6.2 passed with
  1 left of a discontinued LED it carries 4 of. Set `[board] build_qty` to
  judge the shelf for more than one board, as before. Nothing changes for a
  house that buys by MPN.

- **Facts for three parts.** Datasheet requirements for the ADM2587E
  isolated RS-485 transceiver, the 74HCT125PW buffer and the WS2812B-V6
  LED, and the LED's rotation.

- **PCB-PLACE no longer reports a pour island as having no via when a via's
  ring overlaps it.** It looked only at the via's centre. On T45 6.2 the
  copper round a pad ended 0.01 mm short of the centre of the via in that
  pad, so an island that was tied was reported as loose.

## 0.11.0 (2026-12-30)

FAB-PACKAGE can fail a board 0.10.0 passed: it now looks at where each part
is placed, in kforge's own packages and in files other tools wrote. If a
package has the switch C221676, write it again.

- **`[board.pour]` sets how `board sync` fills its zones.** Clearance,
  minimum width, thermal gap and spoke were fixed at 0.25 mm. ICARUS Rev B,
  routed at 0.10 mm, got ground copper in 24% of the ring round a QFN-60's
  exposed pad and needed a script of its own after every sync. The table
  sets each for every zone, `[board.pour.nets.NET]` for one net, and `solid`
  names pads joined whole. Without it nothing changes, except that a kforge
  zone whose minimum width was changed by hand in KiCad now goes back to the
  setting at the next sync, as its other settings already did. `board sync`
  takes `--repo` to find the file.

- **18 more shipped rotation facts name the pads they hold on.** Each was
  measured again on KiCad's library footprint, mounting tabs and locating
  holes included, and kept its angle and origin. A footprint of the same
  name drawn differently no longer takes the fact: FAB-ROT asks for a
  measurement on it.

- **FAB-PACKAGE fails a package placed by a rotation kforge has since
  corrected.** It noticed a change to the repo's own rotation facts, not to
  the ones kforge ships. A package 0.9.0 wrote with the Cherry MX switch
  C49234237 at 180 passed under 0.10.0, which has it at 0. The gate now
  compares a JLCPCB package's placements with where this kforge puts each
  part, and names those that differ. This can fail a package that passed:
  write it again, or accept it as the record of an order already placed.
- **FAB-PACKAGE reads JLCPCB placement files other tools wrote.** Any CSV
  under the board's folder with JLCPCB's columns is compared with where
  kforge places each part, and the parts that differ are named. IDEN45's
  own script wrote a file with ten parts off their centres, one by 7.5 mm,
  and every gate passed. Old packages kept beside a board can fail: accept
  each as the record of its order.
- **The C&K KMR2 switch C221676 was placed 2.05 mm off centre.** Its
  rotation fact had the wrong origin in every release up to 0.10.0. If a
  package `kforge board fab` wrote has this part, write it again.

## 0.10.0 (2026-12-30)

A new gate, FAB-TABS, and a corrected rotation: the Cherry MX switch
C49234237 was shipped half a turn round, so check any placement file that
has one. PCB-ESCAPE and PCB-VIAPAD now see all of a custom pad's copper.
These and FAB-TABS can fail a board 0.9.0 passed, and an accept for a
PCB-ESCAPE finding that was false goes stale. Rotations measured before
this release did not check mounting tabs or locating posts: measure again
any part that has them. After upgrading, run `kforge harness sync` and the
gates.

- **FAB-TABS: a snap-off tab is as wide as the fab house asks.** JLCPCB
  wants a tab with mouse bites at least 5 mm wide. dyad.ink Rev B's rails
  and ICARUS's coupon panel were drawn on 3 mm tabs, and no gate looked.
  This one, at layout and fab, finds each row of small unplated holes that
  sits on a neck of board and measures the neck off Edge.Cuts. Only the
  width can fail; the holes' size and spacing are printed, since JLCPCB
  only recommends them and its pages disagree on the spacing. It is n/a on
  a board with no such tab, or at a house whose figure is not recorded
  (only `jlcpcb` has one so far). Rails drawn only while the Gerbers are
  plotted are not in the board file: run the gate on the plotted copy with
  `--pcb`. This can fail a panel that passed.
- **`facts verify-rotation` checks the pads the numbers leave out.** It
  fitted only pads both footprints number. ICARUS Rev B's side switch
  (C139802) leaves its mounting tabs unnumbered, so the two terminals fitted
  at 0 with no residual, and the button would have been soldered facing into
  the board. Pads left out of the fit are now checked by where they land.
  When one meets no pad, no angle is given or recorded; the message names
  the pads, and the angle at which all of them land if there is one.
  EasyEDA's locating holes are held to the footprint's the same way.
- **The shipped rotation for the Cherry MX switch C49234237 is 0, not
  180.** It had been measured by pin number, and EasyEDA numbers the two
  pins the other way round from KiCad. At 180 the pins fit and the centre
  post stands 7.7 mm from its hole. A placement file made with the old
  fact turns this switch by half a turn: check any package that has one.
- **`facts verify-rotation` fits a part's lands, not copper drawn under the
  same number.** A chip antenna whose strip is drawn as further pads 1, 2
  and 3 read as `NO GOOD FIT ... wrong part?`. Where a number repeats and
  only some of its pads carry paste, the fit now uses those.
- **PCB-ESCAPE sees all of a custom pad's copper.** It read only the
  anchor. ICARUS Rev B's chip antenna draws its strip as custom pads on
  0.2 mm anchors, so six pads the strip joins were called walled in, and
  another net's drawn copper would not have counted as a wall. A pad under
  its own net's drawn copper now passes; one that such copper seals in now
  fails, which can fail a board that passed.
- **PCB-VIAPAD measures from all of a custom pad's copper.** It saw only
  the anchor, 5 um across on dyad.ink's USB-C shell tabs, so a via inside
  the 0.9 x 1.4 mm tab would have passed. The mask web, the same-net gap
  check and the router's pads-near-the-edge check now use the whole pad
  too. This can fail a board that passed.
- **PCB-BODY measures a rounded corner, not the torus it is cut from.**
  ICARUS Rev B's L1, a 2.0 x 1.6 mm inductor with large fillets, read
  4.06 mm square and failed its courtyard. A toroidal face is now bounded
  by the patch its edges enclose, and by the whole torus only where they do
  not plainly enclose one. No body on three boards measures larger than
  before.

## 0.9.0 (2026-12-29)

A new gate, PCB-CUTOUT, and two fixes that can fail a board 0.8.2 passed:
PCB-PLACE now sees an exposed pad drawn as sub-pads, and a
`[boards.<name>]` table whose folder name two boards share is refused
instead of silently dropped. After upgrading, run `kforge harness sync`
and the gates.

- **PCB-CUTOUT: the board is cut away wherever a part's drawing says.**
  dyad.ink Rev B main's mid-mount USB-C notch left out the drawing's side
  and corner reliefs, and every gate passed it. A body fact can now carry
  the part's required cut-out, rects and circles placed from two of its
  pads (`cutout_frame`, `cutout_land`, `[[cutout]]`), and this gate, at
  layout and fab, fails when board is left inside any of them. The fact is
  bound to the land it was measured on: a footprint whose frame pads are
  drawn differently is refused. It needs no 3D model, and is n/a on a
  board with no part whose fact asks for a cut-out. The SHOU HAN
  TYPE-C 16PFS 2JCB0.8-H7.45 IPX8 (C3020051) body fact ships with its
  cut-out.

- **PCB-PLACE sees an exposed pad drawn as a grid of sub-pads.**
  ESP32-S3-WROOM-1U's ground pad is nine pads numbered 41, none marked as
  a heatsink pad and each too small to be taken for one, so the gate did
  not ask it for a via. Copper pads that share a number and a net and lie
  packed together are now judged as one pad, the box around them, and a
  via in a gap between them is in it. This can fail a board that passed:
  dyad.ink Rev B main did, until it gained the vias.

- **A second copy of a board no longer drops its settings silently.** A
  copy of `hardware/main` anywhere in the repo made `main` a name two
  boards share, so `[boards.main]` stopped applying and the board fell
  back to `[board]`'s fab house with no message. Folders git ignores are
  no longer counted as boards, and a `[boards.<name>]` table whose folder
  name several boards share is refused, with the path to name it by.

## 0.8.2 (2026-12-29)

A patch release: no gate's verdict changes. The root sheet's title
follows `--name`.

- **The root sheet is titled by `--name`.** `kforge sch render` took the
  root sheet's title from the netlist's file name, so an entry file named
  other than its board (`icarus_board.py` for the board `icarus`) put its
  own name in the title block. The title now follows `--name`, as the
  root sheet's file name already did. A board whose `--name` matches its
  netlist's name re-renders byte for byte; `kforge sch render --check`
  fails any other until it is re-rendered.
- **Field note: a mid-mount connector's board notch.** The parts notes
  say to cut the reliefs the maker's drawing shows around the notch, not
  only its width and depth, and how to read them from a vector PDF.

## 0.8.1 (2026-12-28)

A patch release: no gate's verdict changes. `kforge sch render --check`
says whether a board's committed sheets are still what its circuit draws.

- **`kforge sch render --check`.** Renders the circuit in memory and
  compares it with the sheets in `--out`, writing nothing: it exits 1 and
  names each sheet that differs in any byte, is missing, or is one the
  circuit no longer has. A comment added to a SKiDL module shifts every
  `SKiDL Line` field below it, so a board's sheets can go stale with no
  change to its circuit; this catches that in a check task or CI. `kforge
  new` writes a `capture:check` mise task that runs it.

## 0.8.0 (2026-12-28)

SRC-LIVE asks DigiKey as well as Mouser for a house buying by MPN, and a
part listed at either passes, so a board 0.7.0 failed for a part Mouser
does not carry can pass. A part now fails as obsolete only when every
distributor listing it says so, and the evidence names the distributor
beside each shelf and lifecycle stage.

- **SRC-LIVE asks DigiKey as well as Mouser.** With your DigiKey API
  application's credentials in `DIGIKEY_CLIENT_ID` and
  `DIGIKEY_CLIENT_SECRET`, an MPN-buying board's parts are looked up in
  DigiKey's Product Information API (v4) too. Every distributor with
  credentials set is asked, and a part listed under the board's
  manufacturer at any of them passes, so a board 0.7.0 failed for a part
  Mouser does not carry can pass. `obsolete:<MPN>` now fails only when
  every distributor listing the part says Obsolete; one that still sells
  it leaves the other's Obsolete in the evidence. A distributor that
  cannot be asked leaves unchecked only the parts the others do not
  settle. The credentials and the token they buy are read from the
  environment only, kept in memory, and kept out of every message. The
  evidence now names the distributor beside each shelf and lifecycle
  stage ("lifecycle, not failed: X (Mouser: End of Life)").

## 0.7.0 (2026-12-28)

SRC-LIVE now checks a board's parts more deeply, so it can refuse a
board 0.6.0 passed: a house buying by MPN has each part looked up at
Mouser when `MOUSER_API_KEY` is set, and `build_qty` checks LCSC stock
against the order rather than for any stock at all. FAB-DFM's same-net
check no longer fails the gap between two pads of one part.

- **SRC-LIVE checks Mouser for houses that buy by MPN.** With your Mouser
  Search API key in `MOUSER_API_KEY`, a NextPCB, PCBWay or other MPN-buying
  board fails SRC-LIVE on any MPN Mouser does not list under the board's
  manufacturer; a part Mouser lists with none on the shelf is named in the
  evidence, not failed, since such a house buys from many distributors.
  A part Mouser lists only as Obsolete fails under the key
  `obsolete:<MPN>`; End of Life and NRND are named in the evidence.
  The key is read from the environment only, sent in-process rather than
  through curl so no process list shows it, and kept out of every message.
  Without a key the gate says, as before, that stock was not checked.
- **SRC-LIVE checks stock against the build.** Set `build_qty` under
  `[board]` in kforge.toml, and a JLCPCB part fails when LCSC holds fewer
  than that many times the parts that carry it, not only when it holds
  none. For a house buying by MPN, a Mouser shelf that short is named in
  the evidence. Without `build_qty`, the evidence says stock was judged
  as any at all.
- **FAB-DFM no longer calls a part's own pad gap a same-net slot.** Two
  tracks onto adjacent pads of one net on a fine-pitch part, joined beyond
  the pads, failed as a `same_net_gap` across the 0.2 mm between the pads
  (MRBP's RP2040, pins 44 and 45). That gap is the footprint's, and the
  house etches it between pads of different nets too. Tracks wider than
  their pads, or pads of two different parts, are still checked.

## 0.6.0 (2026-12-27)

Datasheet facts are now keyed on manufacturer and MPN, which changes the
facts store's layout: the entry "Part, body, plug, DC-bias and
mating facts are keyed on manufacturer" says how to migrate a board
repo's own facts (old ones still load, with a warning). Two shipped LED
rotations were wrong: a board assembled at JLCPCB with C440448 or
C440449 on `LED_PLCC_2835` had those LEDs reversed. New checks can
refuse a board 0.5.3 passed: same-net track gaps (FAB-DFM, JLCPCB
boards) and, where a margin is set, the mask web around tented vias
(PCB-VIAPAD). kforge runs on KiCad 10; KiCad 11 is not supported yet.

- **PCB-VIAPAD measures the solder mask a tented via keeps.** A board
  with a clean DRC and no via in or touching a pad still had 0.055 mm of
  mask between a drill rim and a nearby opening. On each face a via is
  tented on, the gate now measures from the drill rim to the nearest mask
  opening: a pad's aperture grown by the pad's, footprint's or board's
  solder mask margin, a shape or zone on F.Mask or B.Mask, or an untented
  via. The evidence names the thinnest web on each face. Set `[board]
  via_mask_margin_mm` to the web your fab holds, and a web under it is a
  finding keyed `mask_web:<x>,<y>:<F|B>` on the via's centre (mm, to
  0.01). Unset, nothing is judged, and a board with no via in or near a
  pad stays n/a. A board whose setup declares its vias plugged and capped
  has no open hole for a thin web to expose: its webs are reported and
  not judged. The board reader now keeps pad, footprint and board mask
  margins, board and via tenting, and each drawing's line and width.

- **PCB-VIAPAD counts a via ring that exactly meets a pad's edge.** A
  0.35 mm via 0.175 mm from a pad's edge measured 0.17500000000000426 mm
  in floating point, so its ring was taken as clear and no `ring:`
  finding was raised, though a ring that only meets the pad was always
  meant to count. Gaps are now compared with a 1e-9 mm tolerance. A land
  with no copper layer, such as the paste-only windows a footprint splits
  an exposed pad's paste into, is no longer a pad a via sits in or
  reaches: on an IDEN45 timer board one raised `protection:U3:` for a
  via already inside the exposed pad. A mask-only land still counts as a
  mask opening for the web check.

- **`kforge board fab` prints an assembly block and writes it to
  `assembly.md` in the package.** SMT parts per side, the factory
  through-hole parts with their joint count, and the plated holes on no
  fitted part, as `through-hole assembly: none` or `3 parts, 14 joints
  (J1, J2, SW1)`. Only parts in the BOM, not DNP and placed count; plated
  holes for hand wiring no longer read as through-hole assembly. Unplated
  holes and vias are left out.

- **FAB-DFM measures the gap between two tracks of one net.** DRC holds
  only different nets apart, so two parallel power tracks 0.40 and
  0.80 mm wide, 0.7925 mm apart on centre, left 0.1925 mm of bare board
  between them and passed every check, under JLCPCB's published 0.25 mm
  same-net track spacing. Each such gap is now a finding keyed
  `same_net_gap:<net>@<x>,<y>` (mm at its narrowest, to 0.1 mm), naming
  the layer, both widths, the gap and the house's figure with its source.
  Tracks that touch or overlap have no gap; a gap the net's pads, vias or
  pour fill is none; and the notch inside a bend, where the two tracks
  are joined within (w1 + w2) / 2 + the limit, is not a slot. The figure
  is a new fab profile table, `min_same_net_spacing_mm`, with its own
  source; only `jlcpcb` has one, and on any other house the check is
  skipped and FAB-DFM's evidence says so. A JLCPCB board can now fail
  FAB-DFM where it passed: dyad.ink's half-b board has one gap, two 3V3
  tracks 0.21 mm apart that are not joined beside the gap.

- **`kforge facts verify-rotation --record` records a part that fits its
  footprint at no angle.** When the paired lands disagree, or both
  symbols name anode and cathode but no pairing of the pads fits, it
  writes an `incompatible` fact with the measured sizes and pin names as
  the reason, so FAB-ROT fails the part with it. Before, it printed the
  refusal and left the fact to hand-editing. Other refusals still record
  nothing.
- **`kforge board stitch --net GND` fills the exposed pads PCB-PLACE
  flags.** After a grid route PCB-PLACE failed two exposed ground pads
  with no via in them, and stitch, which looked only for stranded copper
  and pour islands, left them. It now puts a via of the pad's net at the
  centre of each exposed pad on a stitched net that has none, picking the
  pads with the gate's own rule so the two cannot disagree, and holds the
  via to KiCad's DRC like its others. A pad narrower than the via is
  reported, not filled. Like `--in-pad`, it fills them only on a board
  declared plugged and capped; on any other it lists each pad as
  unplaced ("needs plugged and capped vias; declare them in the board
  setup") and exits non-zero. The output names the filled ones ("in
  exposed pads: U1:11, U4:41").

- **`[board.grid_route] via_in_pad` means a part's exposed pads.** A
  part named there let the grid router put a via in any of its pads and
  lay via rings over the rest: on ICARUS's main board it dropped a via in
  an ordinary pin of the MCU and rings on three more, each a PCB-VIAPAD
  finding, and the extra freedom cost convergence. A part's name now
  means its exposed pads (heatsink-marked, or large and central, as
  PCB-PLACE finds them), `"U7:3"` names a single pad, and a part with no
  exposed pad is refused.

- **PCB-VIAPAD judges a round pad by its circle, not its bounding
  square.** A via whose centre sat in the corner of a round or oval pad's
  box, clear of its copper, was reported as a via inside the pad; a ring
  that reached such a pad from that corner went unreported. Both now
  measure to the pad's own outline. Found on a grid-routed ICARUS board,
  where a via 0.265 mm clear of a 1.5 mm test point failed the gate.

- **`facts verify-rotation` pairs a polarised part's pads by anode and
  cathode, and checks their sizes; three shipped LED facts corrected.**
  A two-pad part fits at 0 and at 180 alike once its pads are centred, so
  pairing EasyEDA's pads with the board's by number measured reversed LEDs
  as clean fits. Where both the board's symbol and EasyEDA's name the
  anode and cathode (A, K, +, -), the pads now pair by those roles; where
  either names none, by number as before. Either way the paired pads'
  sizes are compared, and a pairing whose lands clearly disagree is
  refused: the footprint does not fit the part. The board reader now keeps
  each pad's pin name (`Land.pin_function`) and the EasyEDA reader each
  pad's size and the symbol's pin names, from the same request.
  - C440448 and C440449 (TOGIALED 2835 LEDs) on `LED_SMD:LED_PLCC_2835`
    are now 0, not 180. **A board assembled at JLCPCB with the old facts
    had these LEDs placed reversed**: EasyEDA's pad 1 is their anode and
    KiCad's pad 1 the cathode. Check boards built with them, and rebuild
    the placement file. The old facts came from IDEN45's rotation table
    from before its v4.3, which found the same reversal.
  - C49435764 (HONGLITRONIC 2835 LED) fits `LED_PLCC_2835` at no angle:
    its large pad is the anode, the footprint's the cathode. Its fact is
    now `incompatible`, a new rotation fact field that FAB-ROT fails with
    its reason and `board fab` refuses (see docs/facts.md). Its old 180
    also placed it reversed.

- **`board route --engine grid`: a grid router for small, dense boards.**
  A negotiated-congestion router of kforge's own, grown on the ICARUS
  watch boards, where Freerouting took 40 minutes a pass round fixed
  matrix copper and connected nothing. It routes each net as a tree by A*
  over a raster of each layer, lets nets negotiate cells over the passes,
  rips up what is left in conflict, and ends with a strict endgame. It
  takes the outline from Edge.Cuts, widths, vias and clearances from the
  net classes and board rules, and its own settings from `[board.grid_route]`
  in `kforge.toml`: pitch, layers and their costs, nets held to layers or
  kept off vias, parts kept clear, via-in-pad parts and passes. Wide nets
  neck near their own pads. Every clearance radius is rounded up by a whole
  cell, so a track between cells never undercuts a rule, and a new via
  keeps hole-to-hole spacing from every hole, its own net's vias included.
  It refuses a board over about 50 x 50 mm at its 0.025 mm pitch, naming
  the size and cell count. Freerouting stays the default; KiCad's DRC, in
  the layout gates, still has the last word. Three options, off unless
  set: `microvias`, laser microvias between neighbouring layers parted by
  prepreg only, as the board's stackup says (written as KiCad microvias
  by both backends: `AddVia` takes a layer pair);
  `rf`, nets routed first on an empty board and then fixed, with a guard
  band kept clear on the layers next to them; and
  `only_nets_with_pads_on`, layers kept for the nets with a pad there.
  One net's search keeps its state in arrays over a window round the
  connection, not in dictionaries: on a 34 mm watch board a pass takes
  less than half the time and the router about a third of the memory.

- **Part, body, plug, DC-bias and mating facts are keyed on manufacturer
  and MPN.** They come from the manufacturer's own data, and the same
  component bought anywhere is the same component, so each is now filed
  as `<MAKER>__<MPN>.toml` (`TI__TPS7A0233PDQNR.toml`) and carries the
  numbers distributors sell it under as mappings: `lcsc`, and room for
  `digikey` and `mouser`. A board part finds its fact by its Manufacturer
  and MPN fields, or failing those by the LCSC number a fact carries, so
  boards that carry LCSC numbers only keep working. Fields that point at
  two different facts, or an LCSC number two facts carry, are refused:
  SCH-DATASHEET and PCB-MATING report `unchecked:<ref>`
  (`unchecked:bias:<ref>` for a capacitor's curve), which no override
  accepts. An MPN or Manufacturer that disagrees with the fact the LCSC
  number found is the new finding `identity:<ref>`
  (`identity:bias:<ref>`); the part is still checked against that fact,
  and the finding can be accepted with a reason. `kforge board step` stops
  on either. `kforge/facts/manufacturers.toml` lists the makers, the token
  each is filed under and the names a board may give it ("TI", "Texas
  Instruments", "TEXAS INSTRUMENTS"); a board repo adds names or makers in
  its own `kforge.facts/manufacturers.toml`. Rotation facts stay keyed on
  LCSC, since they measure EasyEDA's drawing of an LCSC part. Five shipped
  facts now name the orderable part number LCSC lists, where they named a
  family, another reel or another spelling: `SI1308EDL-T1-GE3` (was
  `Si1308EDL`), `nRF52833-QDAA-R` (was `NRF52833-QDAA-R7`), the
  RV-3032-C7's two grades, which were both `RV-3032-C7`, and the Molex
  microSD socket `1040310811` (was `104031-0811`). `kforge facts show`
  lists parts, bias curves and mating facts by maker and MPN.
  SCH-DATASHEET's `no-fact:` and `bias:` keys are unchanged for a part
  with an LCSC number; a repo fact that overrides a shipped one is now
  reported as `fact:<MAKER>__<MPN>` (`fact:bias:<MAKER>__<MPN>`) instead
  of by LCSC number.

  Migrating a board repo's own `kforge.facts/parts/`, `bodies/`, `plugs/`,
  `bias/` and `mating/`: a file still named `C<digits>.toml` is still
  read, found through its `lcsc` (and its `manufacturer` and `mpn`, where
  it gives them), and stands in for a shipped fact carrying that number as
  before; it is not checked against the board's MPN. `kforge gate` prints
  a `WARN` line for each one, with the name it should have. To move one, add
  `manufacturer = "..."` as the datasheet names the maker, make `mpn` the
  orderable part number, keep `lcsc`, and rename the file
  `<MAKER>__<MPN>.toml`, where `<MAKER>` is the maker's token in
  `kforge/facts/manufacturers.toml` (or its name with only letters and
  digits kept) and anything in the MPN other than letters, digits, `.`,
  `-` and `_` becomes `_`. A wrong name is refused with the name it should
  have. Once moved, an accept for `fact:<LCSC>` or `fact:bias:<LCSC>` in
  `kforge.overrides.toml` takes the new key. Repo rotation and land facts
  need no change.

- **An MPN is matched on its letters and digits, without case.** A board
  whose MPN is written in another case or punctuation than its fact's
  (LCSC writes Micro Crystal's `32.768kHz` and `32.768KHZ`, and lists
  Molex's `104031-0811` as `1040310811`) was counted by FAB-LAND as having
  no fact, and would have been an `identity:` doubt in SCH-DATASHEET and
  PCB-MATING. Part, body, plug, bias, mating and land lookups, the doubt
  check and FAB-LAND now all compare MPNs this way. Two facts of one maker
  (for lands, on one footprint) whose MPNs differ only in case or
  punctuation are refused at load, naming both files, and a repo's fact
  replaces the shipped one whatever the spelling. Stored MPNs and file
  names are unchanged.

- **Five more fab houses for the DFM checks.** `aisler` (ENIG, 2 to 8
  layers), `aisler-hasl` (2-layer HASL, whose rules are stricter),
  `eurocircuits` (STANDARD pool), `oshpark` (its 2, 4 and 6 layer
  services, each with its own rules) and `seeed` (Fusion, up to 6 layers),
  each quoted from the house's own pages. Eurocircuits measures holes by
  drill tool, so its hole-to-hole and annular ring are converted to
  finished holes. `kforge board fab` still writes packages only for
  JLCPCB, PCBWay and NextPCB.

- **verify-rotation will not record an origin it cannot settle.** It
  found EasyEDA's origin from the pads' average, which leans toward the
  side with more pads: on a SOT-23-3 drawn at +-1.14 mm by EasyEDA and
  +-1.05 mm by KiCad it was 0.03 mm off, though both sit on the body
  centre. It now also finds it from the middle of the pads' extent, and
  where the two differ by more than 0.01 mm it prints both and `--record`
  refuses unless `--origin DX,DY` gives it.

- **Paste-only apertures are not pads.** The rotation check matched a
  footprint on its pads with no copper too, so a footprint that splits its
  stencil into separate F.Paste openings (dyad.ink Rev B's U2 and U11) read
  as a different part. Those openings no longer count, and the ESP32-S3-WROOM-1
  and SSOP-10-1EP rotation facts drop the ones they listed.

- **New gate FAB-IMPEDANCE.** At the layout and fab stages it holds each
  KiCad 10 tuning profile's track widths to the fab calculator's for the
  layup `kforge.toml` names, within 0.01 mm. The widths are facts read off
  the calculator (`[[layup.trace]]` in the fab profile); a width with no
  fact refuses and names the calculator row to add. JLCPCB's standard 4-layer builds,
  JLC04161H-7628 (1.6 mm) and JLC04081H-3313 (0.8 mm), have their rows: 50
  ohm single-ended on every layer, and 90 and 100 ohm pairs at 5, 6 and 8
  mil spacing on both outer layers. The 0.8 mm 6-layer build,
  JLC06081H-2116, has 50 ohm single-ended on every layer and the pairs on
  L1, L3, L4 and L6. Its middle 7628 is now 0.2028 mm, the calculator's
  figure, where the order form gives 0.2104; FAB-STACKUP accepts either.

- **71 shared component records from dyad.ink.** Added 47 rotations
  remeasured against EasyEDA, 23 land patterns checked against manufacturer
  drawings and the Nexperia 74LVC1G17GM supply and input checks. Review
  local duplicates before upgrading a board that carries the same facts.

- **Public dyad.ink regression boards.** CI reads both revisions of the
  two rigid boards and the Rev B trial flex. The [walkthrough](docs/dyadink.md)
  shows how to repeat the checks without a private board repository.

- **`kforge board labels` decides in kforge.** Where each reference label
  goes is worked out from the board file as pcbnew worked it out, its
  stroke font and collision rounding included, and KiCad only sets each
  label. On KiCad 10 it writes the same bytes as before on the example,
  dyad.ink, MRBP, the ICARUS boards and two IDEN45 boards, in seconds
  where pcbnew took minutes on ICARUS's coupon board. What changed:
  - A label is checked in the board KiCad saved; a label not where kforge
    put it fails the step and leaves the board as it was.
  - What kforge cannot measure as KiCad does is refused, not guessed: a
    reference or silkscreen text in a font other than KiCad's own, text
    over several lines or knocked out, a Bezier curve or a rounded
    rectangle on the silkscreen, and a board of more than one outline.
  - It does not run on KiCad 11.0.0-rc1, whose API drops the angle of a
    footprint's text: labels says so and leaves the board as it was.

## 0.5.3 (2026-12-21)

The same code as 0.5.2, under the GNU General Public License v3.0 or
later. Releases 0.2.17 to 0.5.2 are withdrawn from PyPI: pin 0.5.3.
0.2.16 and earlier stay MIT.

## 0.5.2 (2026-12-21)

Upgrading from 0.5.1: no file format changes. `board route` and the
copper steps behave differently in ways a board repo may notice.
- `board route --net` no longer replaces a named net's locked copper:
  it stays, fixed for the router. Unlock it first to re-route it.
- `board route --net` leaves a named net that has nothing unconnected
  as it is. Run `board unroute --net` on it first to re-route it.
- `board route` may add short straight stubs to close pads the router
  left open, and names the pads it could not close. Review the diff.
- `widen`, `stitch`, `fanout` and `fixvias` refuse a board whose
  `.kicad_dru` has a `connection_width` rule.
- `fixvias` can take about three times as long on a large board: it
  now checks every via net and pour net for necks.

- `board route` closes a pad the router left open with one straight
  stub to the nearest point of a track of its own net, at the net class
  width, when the stub keeps every rule kforge checks and KiCad's DRC
  finds nothing new on it. No vias, no bends. The stub only closes a
  gap too narrow for another track: no longer than the pad's half-extent
  plus a class-width track with its clearance on both sides, plus the
  target track's half width. The output lists each closed pad, and names
  each pad it could not close, with the distance when it was over that
  cap, so you lay it by hand. Freerouting 2.4.1 cannot end a
  connection in the middle of an existing track: it lands at the
  track's middle, finds no contact there, and deletes the trace again
  on every pass. On MRBP that left R8:1 open below a locked hand route.
- `board route --net` leaves a named net with nothing unconnected as it
  is, held like any other net, and names it. When every named net is
  whole, the router does not run and the board is unchanged. It used to
  hand a whole net to the router anyway: on MRBP that took SDA's
  unlocked stubs away and left a pad open. To re-route a whole net,
  `board unroute --net` it first.
- `board route --net` keeps the named nets' locked tracks and vias where
  they are, fixed for the router, and re-routes only their unlocked
  copper. It used to take them away locked or not, so a hand route
  someone had locked went with it. To re-route locked copper, unlock it
  first.
- `board route` keeps copper the board's copper-to-edge clearance off
  the outline and every cutout. Freerouting had held its own 0.5 mm from
  the outline and only the default clearance from cutouts, so a board
  asking more than 0.5 mm could come back with copper_edge_clearance
  findings. On a board asking less (0.3 mm), the router now gets the extra
  room. `route` names each pad on a net that sits inside that clearance:
  the router cannot reach it. Fan those pads out first.
- `board route` runs Freerouting with its usage data off (`-da`). Its
  release check goes to a proxy on 127.0.0.1 that is not there. Nothing
  about the board leaves the machine.
- On KiCad 11, `board route` gives Freerouting the board's existing
  tracks and vias as KiCad 10 does: as routing it may move (11 marks them
  protected), with runs joined into paths and numbers to six figures. A
  zone with a hole becomes a plane with a window again. Before this, a
  route without `--fresh`, or with `--net`, could leave copper on 11 that
  it would have moved on 10.
- `board route` hands the router every locked track fixed, on both
  KiCads. KiCad's export joins a run of tracks into one path of the kind
  of its first track, so a locked track carrying on from an unlocked one
  went over as routing the router could move, and an unlocked track
  carrying on from a locked one went over fixed. On MRBP a plain route
  left three unlocked copies of locked tracks stacked on them. Such a
  path is now cut where the lock changes.
- `widen`, `stitch`, `fanout` and `fixvias` find necks (copper narrower
  than the board's minimum connection width) themselves, and give the
  same board every run. KiCad's DRC names a different few of the items
  near a neck from run to run, and the steps went by those: one ICARUS
  rev A widen in five kept a track a step narrower. Now:
  - A track or via a step is about to add that would graze its own net's
    copper into a neck (as a dyad.ink main join past J5:10's corner did)
    is passed over for the next spot or width.
  - After the refill, a new neck kforge finds takes out (or steps back)
    whatever was added within reach of it: the board's largest clearance,
    the thickest zone minimum or widest thermal gap, and twice the arc
    error. The 3 mm reach, tuned on two boards, is gone; any other
    finding takes out only the via or track it names. "New" is against
    the board before the step with its pours filled afresh.
    A neck whose two ends both lie on the copper's outline from before
    (to 2 nm, the rounding of two readings of one point) is not new: the
    copper there did not move, only where the fill's fracture bridge
    runs. On KiCad 11 a widen on ICARUS rev A had reported one such neck
    on GND, 0.6 mm from the nearest widened track.
  - `fixvias` moves a via any neck's finding could name (within the
    minimum of the neck), not the one this run's report happened to.
  - KiCad's report is the cross-check: a neck it reports that kforge's
    search could not have reported puts the board back and refuses.
    KiCad's own report varies where necks crowd (ICARUS rev A: one DRC
    run in twelve reports a different two of three), so any pair the
    search could report from any start counts.
  - A `.kicad_dru` with a `connection_width` rule is refused by these
    steps: kforge does not tell which minimum a neck falls under.
- kforge's neck search pairs a kink with the vertex KiCad's does where
  two lie at one point (a fracture joint), in KiCad's z-order. It missed
  one of three necks on ICARUS rev A's GND after a widen.

## 0.5.1 (2026-12-21)

Upgrading from 0.5.0: no file format changes, but several routing
commands now follow the board's own rules and net classes where they
used one fixed number.
- `--clearance` on `widen`, `fixvias`, `stitch` and `fanout` is now an
  optional floor on the clearances the board's rules give, and defaults
  to none. It used to replace them. Drop it unless you want a margin
  beyond the rules.
- Vias and tracks take their net class's size by default: `stitch` and
  `fanout` (vias and tracks), `fixvias` (a via grows to its own class's
  via, not Default's) and `join` (`--width`, was 0.25 mm). `fanout`'s
  `--width` was 0.15 mm. `stitch` tracks were 0.25 mm; `--track` sets
  one width for all of them.
- `stitch` and `fanout` refuse a net class with a 0 mm via or track, and
  `join` a 0 mm track, naming the net: set the size in Board Setup > Net
  Classes.
- `fanout` and `join` refuse a `--width` below the board's minimum track
  width (KiCad's 0.2 mm where the project sets none).
- PCB-ARMED now fails a net class with a 0 mm track width, keyed
  `netclass:<name>`. Set the width, or accept the finding. A class that
  sets no width inherits Default's and is not flagged.
- `widen` often picks a width one step (0.05 mm) wider, because a track
  may now sit as near other copper as DRC allows; a few come out a step
  narrower. Review the diff.

- **On KiCad 11 every board command but `board labels` now runs.**
  `widen`, `fixvias`, `stitch`, `fanout`, `join`, `sync` and `place` join
  `unroute`, `clean` and `route`, and `kforge doctor` lists them. Checked
  on 11.0.0-rc1 only; KiCad 10 stays fully supported, with the changes
  listed under Upgrading. kforge now decides these edits itself, from the board
  file and KiCad's own rules, and the backend only adds, moves or removes
  what it is told, so KiCad 10 and 11 run the same steps. `board place`
  needs no KiCad at all. `board labels` still needs KiCad 10's pcbnew.

- **`kforge board widen` follows KiCad's DRC and gives the same board each
  run.**
  - kforge works out the clearance KiCad's DRC applies between two items
    (board minimum, net classes, local pad, footprint and zone clearances,
    the custom rules it can evaluate) and whether new copper collides,
    with KiCad's own shapes and rounding. On 50,370 probe pairs across
    the example, dyad.ink, MRBP, ICARUS and IDEN45 boards it agrees with
    pcbnew to the nanometre. On 452 tracks set to the widest width it
    allows, DRC flags none for clearance.
  - A track may sit as near other copper as DRC passes. Over 47 runs,
    243 tracks came out wider than before, most by one step, up to 0.45
    mm on ICARUS (edge clearance 0.3 mm) and IDEN45's timer (clearances
    0); 1 came out a step narrower, where the old step had left a DRC
    finding. No run left a clearance finding the old step did not.
  - A hole keeps the board's hole clearance, a no-track rule area keeps
    the whole width of the track out (it kept only the centre line), and
    a footprint's own keepout counts.
  - `--clearance` is a floor on every clearance; KiCad's rules always
    apply.
  - A custom rule kforge cannot settle for a track counts as in the way,
    and one it cannot read is refused before anything is written.
  - Copper never touches another net's, even where the board's
    clearances are all 0 (IDEN45's timer).
  - A widen with nothing to change writes nothing.
  - KiCad 10's DRC names different items of one finding from run to run,
    so a widen could step back a different track each time. It now steps
    back every widened track within 3 mm of any item of a new spacing
    finding. The 3 mm is tuned, not guaranteed: 4 of 4 runs gave identical
    files on dyad.ink half-b and ICARUS rev A, where 1 mm and 2 mm did
    not; another board may need more. Some tracks come out a step
    narrower than a run that happened to name the nearest one.
  - When the refill cuts a connection, the widened tracks near what it cut
    off step back until the channel opens. On MRBP, VBUS at 0.8 and 1.0 mm
    cut a GND pad off its pour; that one track is now held at 0.5 mm and
    the pad stays connected.

- **`kforge board fixvias` follows the board's own rules.**
  - A via is held to the board's hole clearance, hole to hole, edge
    clearance, net classes, rule areas that forbid vias and the custom
    rules kforge can evaluate. The old step used a fixed 0.25 mm between
    holes: on ICARUS a2-main, whose setup asks 0.28 mm, it left a via
    0.2507 mm from another hole and DRC flagged it. A back-drilled or
    post-machined via or pad is refused.
  - `--clearance` defaults to none (see Upgrading).
  - A via grows to its own net class's via, as the help always said.
  - A via grown where it stands is checked as a new one is: if it would
    collide it moves like a crowded via, and if no spot is found it keeps
    its size and is reported. It used to grow unchecked.
  - A pad with no copper (a paste window over an exposed pad) no longer
    counts as an SMD pad a via sits in.
  - A via both resized and taken out on a plane net counts once.
  - `--plane-net` runs `stitch` afterwards, on KiCad 10 or 11.

- **`kforge board stitch` follows the board's rules and gives the same
  board each run.**
  - KiCad's DRC names either end of a missing connection, in any order,
    from run to run, so five runs on one board gave two boards. kforge
    now reads which copper of a net is joined as KiCad does (pads,
    tracks, vias and the saved pour fills), takes the cluster holding the
    most pour as the plane, and stitches every other cluster once: from
    its first pad or track end, then its others where that one is boxed
    in, and never by a track to copper of its own cluster. DRC only
    checks the reading: where it counts other missing connections, or
    calls two items apart that kforge finds joined, stitch refuses
    rather than guess.
  - On copies of the case-study boards with their plane nets' vias
    removed (12 cases), five runs gave one board on 11, where the old
    step gave two boards on 7 of the 9 it ran twice. ICARUS rev A gave
    two in three runs: KiCad's own `connection_width` finding on one via
    comes and goes between DRC runs. Fewer unconnected items on 7 (MRBP
    GND 4 to 0, dyad.ink main GND 201 to 193), the same on 5; no new
    spacing finding; fewer tracks, since a cluster is stitched once.
    More of the stubs left where vias were taken out stay dangling
    (ICARUS Rev A.2 display VLED 5 to 21 of 27).
  - A via spot is held to the board's net classes (the larger of the two
    nets'), hole clearance, hole to hole, edge clearance, rule areas and
    custom rules. The old step used one clearance, a fixed 0.5 mm edge
    and 0.25 mm between holes, and DRC took out what broke a rule it did
    not know. On those copies, of 563 vias and tracks, 434 are the same,
    108 that DRC took out of the old step's work are now placed and kept,
    18 are kept at another spot, and 3 are reported unplaced up front;
    no new DRC finding either way.
  - Each via and track takes its own net's class size. `--track` (new)
    gives one track width for every net; a class with a 0 mm via or track
    is refused (the old step drew 0 mm tracks on IDEN45's timer board).
    On the case-study boards the vias are unchanged and tracks follow
    their class (0.1 to 0.8 mm); unconnected counts are the same but for
    ICARUS rev B, where a 0.3 mm track no longer fits three joins a
    0.25 mm one did (289 to 290 unconnected).
  - A track end DRC names at a via of its own net is joined to the next
    nearest copper; the old step drew a track 1 nm long to that via.
  - After the edits, the check takes out every added via and track within
    3 mm of any item a new finding names (the reach `widen` uses), since
    DRC names different items from run to run. ICARUS rev A now stitches
    to the same bytes on 5 of 5 runs, at the cost of one more pour-island
    via taken out; MRBP and dyad.ink are unchanged.
  - A via or track that bridges a solder mask opening
    (`solder_mask_bridge`) is taken out again and reported, as one that
    breaks a clearance is. IDEN45's timer board, whose class via is 5 mm,
    kept one before.

- **`kforge board fanout` follows the board's rules.**
  - Each stub and via is held to the board's net classes, hole
    clearance, hole to hole, edge clearance and custom rules. The old
    step used one 0.2 mm clearance, counted touching as a hit, and left
    DRC to take out what broke a rule it did not know. At `--width 0.15`
    on the case-study boards' fine-pitch parts, routed: 134 vias became
    158 and DRC take-outs 13 became 5; with the tracks removed, 363
    became 465 and 18 became 4. Of 1,231 pads, 912 got the same stub,
    149 a stub at another spot, 145 a stub where the old step placed none
    or DRC took it out. Of 19 the old step placed and kept that are now
    left, 9 sit where a neighbour's new via went, 8 are on IDEN45's
    timer (Default class via 5 mm) and 2 are within a pour's own 0.25 mm
    clearance. No new DRC finding but the dangling vias a fanout leaves.
  - `--width` defaults to each net's class track width and `--clearance`
    to none; a 0 mm class track or via, and a `--width` under the board's
    minimum track width, are refused (see Upgrading). Every stub under
    the minimum had been a `track_width` finding.
  - A pad with no copper layer, such as a paste-only aperture, no longer
    counts as copper and no longer pushes a via off its spot.
  - A via or track that bridges a solder mask opening is taken out, as
    for stitch.

- **`kforge board join` follows the board's rules.** The leads still run
  along each part's own axis with its mirror pairing; on dyad.ink's seven
  hinge-flex boards the result is byte for byte the old one.
  - `--width` defaults to each net's class track width, and a class of
    0 mm or a width under the board's minimum is refused. On the dyad.ink
    boards the class widths are the widths their build passes.
  - The pours are refilled after the tracks go in. The old step saved the
    board with its earlier fill, so DRC found the new track inside
    another net's pour until the next refill (dyad.ink's antenna relay: 3
    clearance findings, now none).
  - A layer the board does not have is refused, naming it.

- **`kforge board sync` changes only what differs, and runs on KiCad 11.**
  It sends KiCad the edits that make the board what the netlist, the
  outline and the placements ask. On the example, dyad.ink and MRBP, the
  boards it writes on KiCad 10 carry the same content as before, fresh, on
  a re-sync and after a netlist change; new items get other ids.
  - A sync with nothing to change writes nothing. It used to redraw the
    outline and every kforge zone with new ids each time.
  - kforge's zones are redrawn only when they are not what the sync asks.
  - A plane, pour or keepout on a copper layer the board lacks is refused
    before anything is written. pcbnew had written such a board: MRBP's
    sync onto no board without `--copper-layers 4` made a 2-layer board
    with a zone on In2.Cu.
  - A drawing on a user layer a new board leaves off, such as User.5 to
    User.8, turns that layer on. dyad.ink's keepouts were in the file but
    did not show.
  - On KiCad 11, a new board's thickness and a plane layer's power type
    are written into the file before KiCad opens it (11.0's API sets
    neither) and read back after it saves; if KiCad did not keep them,
    the sync fails. Footprints come from KiCad's library tables, which
    must name every library the netlist uses.
  - The fields of every part a sync updates or reloads are read back from
    the saved board. If one moved, turned, changed layer or was hidden
    where the sync did not mean to, the board is put back as it was and
    the sync fails, naming the parts. KiCad 11.0.0-rc1 sets a footprint's
    text without its angle (fixed after rc1), so there a sync that
    updates a part on the back, or one with a field turned against it,
    fails: run it with KiCad 10 until a later KiCad 11.

- **`kforge board place` reads the board itself, so it runs on KiCad 11
  or with no KiCad at all.** It packs against the outline and holes, rule
  areas, vias, tracks, pads and courtyards that kforge now works out from
  the board file as pcbnew does. On the example, dyad.ink, MRBP, ICARUS
  and IDEN45 boards it reads the same geometry pcbnew gave (a round
  courtyard can come out 0.1 um apart) and writes the same placements.

- **Clearance checks match KiCad more closely.** These apply to `widen`,
  `fixvias`, `stitch` and `fanout`.
  - A custom `physical_clearance` rule is held whole. KiCad takes no
    epsilon off it, where kforge did, so a via or track could sit up to
    0.5 um inside such a rule and DRC flagged it, as on dyad.ink main,
    whose rule keeps a via 0.05 mm off every SMD pad.
  - Track arcs collide as KiCad 10 measures them. kforge took an arc's
    sweep from its midpoint and used the absolute sweep where KiCad uses
    the signed one; on a test board of arc tracks 32 of 752 answers
    differed from pcbnew's. They now match, which can change a width
    `widen` picks beside an arc.

- **PCB-ARMED fails a net class with a 0 mm track width.** A class
  written with a zero width routes tracks with no copper. The finding is
  keyed `netclass:<name>` and says to set the width in Board Setup > Net
  Classes. A class that sets no width inherits Default's, as KiCad does,
  and is not flagged. IDEN45's timer v5 Default class newly fails.

- **PCB-DRC says where a neck or a sliver is on KiCad 11 too.** kforge
  merges each net's copper (for `connection_width`) and each layer's
  copper (for `copper_sliver`) from the board file as KiCad's DRC does.
  The outlines match pcbnew's to within a nanometre, but kforge merges
  with Clipper and KiCad with Clipper2, so a neck KiCad finds where a
  hole's outline joins its outer edge can land elsewhere or not at all.
  On the IDEN45 timer and ICARUS rev A boards saved by 11.0.0-rc1, all 15
  findings get a place. Copper kforge does not draw as KiCad does (text
  and fields on copper, arcs and curves drawn on copper, a pad or via that
  drops unconnected layers, per-layer padstacks) is refused, and the
  finding is reported without a place. KiCad 10 still asks pcbnew, and a
  footprint's own zone now counts as copper of its net when it places a
  neck, as in KiCad's check.

- **A rule area inside a footprint is read where it is, on KiCad 11.**
  KiCad 11 writes a footprint's zones in the footprint's own frame; read
  as board points they sat near the board's origin, where PCB-ESCAPE took
  a footprint's no-track or no-via area to block pads it does not.

## 0.5.0 (2026-12-19)

Upgrading from 0.4: run `kforge board fab` again for each package (a
0.4.2 record fails FAB-PACKAGE as `legacy:`), run `kforge board rules`
again (the silk text floor moves into the board's `.kicad_dru`), and
re-accept any `via_diameter` finding under PCB-DRC.

- **A KiCad 11 preview, checked on 11.0.0-rc1 only.** KiCad 10 stays
  fully supported and runs every command as before. On KiCad 11 the
  gates, `kforge board fab`, `kforge next`, doctor, schematic render,
  `kforge lib` and the board commands `unroute`, `clean` and `route` run;
  the other board commands still need KiCad 10's pcbnew, which KiCad 11
  removes, and say so. Board commands on KiCad 11 go through its IPC API
  and a headless `kicad-cli api-server` with kicad-python 0.10, which is
  not on PyPI yet: install the commit in `.github/kicad-python.txt`. A
  route on KiCad 11 is as repeatable as on 10: the same run writes the
  same board. KiCad 11 is not supported until it is released and checked.
- **What changed to read and check KiCad 11's files:**
  - A board KiCad 11 saved places each footprint with `(transform
    (translate X Y) (rotate R) (scale 1 1))`, and kforge read every part
    of it at (0, 0). It reads both forms now, and refuses a footprint
    scaled other than 1 by 1.
  - A footprint file KiCad 11 saved is wrapped in `(kicad_footprint_lib
    ...)`, which FP-KLC and `kforge lib courtyard` refused as not a
    footprint. Both forms are read. `kforge lib footprint` and `kforge lib
    courtyard` write a bare `(footprint ...)`, with a wrapper's version and
    generator moved into it and a version newer than KiCad 10's (20260206)
    lowered to it, so the file opens in KiCad 10 and 11 both.
  - KiCad 11 renamed the project rule `min_text_thickness` to
    `min_silk_line_width` and holds every silk line to it, not only text.
    A house's legend floor is for characters, and KiCad's own footprints
    draw silk at 0.12 mm, so `kforge board rules` and `kforge new` now put
    the floor in the board's `.kicad_dru`, as a rule that holds silkscreen
    text only (`kforge: silkscreen text strokes`), on KiCad 10 and 11
    alike. On a KiCad 10 project, `board rules` moves `min_text_thickness`
    into that rule (never loosening it) and drops it from the project; a
    KiCad 11 project's `min_silk_line_width` is left as it is, with a note
    when it is above KiCad's 0.12 mm. FAB-DFM holds the text rule, and any
    later custom rule that lowers it, to the house's floor. Run `kforge
    board rules` again after upgrading.
  - DRC: `line_width`, KiCad 11's successor to `text_thickness`, is
    PCB-SILK's; it fell to PCB-DRC-OTHER. The other new categories have
    owners too (copper, hole, microvia and stitching checks in PCB-DRC,
    net chains deferred), as does `via_diameter`, which KiCad 10 also
    reports and kforge had not triaged. A `via_diameter` finding accepted
    under PCB-DRC-OTHER is now PCB-DRC's and needs accepting there.
  - `KICAD11_SYMBOL_DIR`, `KICAD11_FOOTPRINT_DIR` and
    `KICAD11_3DMODEL_DIR` are read beside KiCad 10's; with both set, the
    installed KiCad's win, and doctor names the installed KiCad's variable
    when a library is missing.
- **`kforge board route` decides in kforge and works on copies.** It reads
  the keep-outs it adds for the router (pads with a clearance of their
  own, each pour inset 0.6 mm) with kforge's own reader, the inset through
  Clipper (`pyclipper`, a new dependency). KiCad exports a prepared copy
  of the board and imports the session into another, which replaces the
  board only once kforge has finished with it. On KiCad 10 the router gets
  the same input as before on the example, dyad.ink and MRBP, and the
  boards it gives back carry the same copper; new tracks of a `--fresh` or
  `--net` route get other ids than before.
- **A bare plated pad with a clearance of its own no longer stops the
  router.** Its keep-out named all 32 copper layers KiCad can have, and
  Freerouting refuses the whole input over a layer the board does not
  have. It now names the board's own copper layers.
- **`kforge doctor` reports the board backend.** It names the KiCad
  version and how board commands run: on KiCad 10 through pcbnew; on
  KiCad 11 through its IPC API, asking for kicad-python when it is
  missing and naming the board commands that run there. A KiCad before
  10 is refused.
- **Pours are filled by kicad-cli, not pcbnew.** The last fill before a
  board step saves (`board sync`'s pours, `board route`'s session import,
  stitch, fanout, fixvias, widen, unroute, clean) now runs `kicad-cli pcb
  drc --refill-zones --save-board`, which KiCad 11 keeps, where its
  pcbnew Python bindings are gone. On fourteen real boards it saved the
  same bytes as pcbnew's filler.
- **A package from another kforge is warned of in the text output too.**
  `kforge gate` printed a note only beside findings it explained, so the
  FAB-PACKAGE note that a package was written by another kforge version
  showed in `--json` and vanished from the text when the gate passed. It is
  now a warning, printed as `warning:` whether the gate passes or fails,
  and under its gate's own `"warnings"` key in `--json` (it was in
  `"notes"`). Notes on accepted findings stay hidden.
- **Two boards in one folder no longer share a fab package.** `kforge
  next` told both `--out fab`, so the second package written replaced
  the first. A board alone in its folder still gets `fab/`; each of
  several boards that share a folder now gets `fab/<board>/`. `kforge
  board fab` refuses a folder whose `kforge.package.json` names another
  board, or cannot be read, unless given `--force`.
- **A schematic kforge.toml names and that is missing holds the board.**
  `kforge next` read it as a board with no schematic and walked it on to
  fab. It now stops at the circuit or schematic stage and says the file
  named is not there, and its render command uses the name given.
- **A schematic and board named together stay together.** With `[board]
  sch` and `pcb` in different folders, `kforge gate --pcb` (as `kforge
  next` prints it) and the per-board mise tasks looked for a schematic
  beside the board, found none, and gated the board as if it had none.
  They now take the schematic `[board]` names with it, and the gate
  refuses while that schematic is missing.
- **`[boards.<name>]` can pair a board's files.** A table may name a
  board's `sch` and `pcb`, so a repo of several boards pairs each one,
  and the table's name becomes the board's, ahead of its folder's: two
  boards in one folder take their own settings. A table that names one
  file alone, or two tables that name one file, are refused.
- **`board fab` writes every file of a package from one state of the
  board.** The BOM and CPL were read from the board before kicad-cli
  plotted it, and the record digested it after, so a save in between gave
  a BOM of one state beside gerbers of another under a record that
  vouched for both. The board, its KiCad project, the kforge.toml
  settings and the repo's rotation facts are now digested before and
  after, and a run that saw one change is refused. The package is
  written to a staging folder beside `--out` and moved in only once it is
  whole, so a refused or failed run leaves the last package as it was.
  Files of your own kept in the package folder are left alone.
- **FAB-PACKAGE fails a package written for another house or other
  settings.** Switching kforge.toml's `fab` from JLCPCB to PCBWay left the
  JLCPCB package passing. `kforge.package.json` now records the house,
  the kforge.toml settings `board fab` reads (`layers`, `silkscreen`, the
  stiffener keys) and digests of the KiCad project and, for JLCPCB, the
  repo's rotation facts. Another house is `house:<folder>`, which a
  second package kept for that house on purpose can accept; a changed
  setting, project or fact is `stale:<folder>`. A record written by 0.4.2
  or earlier says none of this and fails as `legacy:<folder>`: run `kforge
  board fab` again for each package.
- **FAB-PACKAGE finds a package by any of its files.** Deleting
  gerbers.zip made the gate n/a while the record, BOM and CPL stayed; it
  now fails, naming what is gone. A BOM, CPL, zip or plot in a package
  folder that its record does not list, such as a CPL from another
  house, fails as `leftover:<folder>/<file>`.

## 0.4.2 (2026-12-18)

- **PCB-BODY no longer measures a rounded body as larger than it is.**
  Reading a board STEP, kforge boxed each torus by its full radius on
  every axis, though along its own axis a torus reaches only its minor
  radius. A part with rounded edges, such as MRBP's USB-C shell, came out
  up to a millimetre longer than its solid and failed against a courtyard
  that covered it. Each torus is now boxed square to its own axis. `board
  step`'s body heights read the same boxes and may come out lower.
- **FAB-FLEX's description is a whole sentence.** It was cut to fit and
  ended "... kept to" in `kforge gate --list`.

## 0.4.1 (2026-12-18)

- **PCB-MATING sees a keep-out flush in front of a narrower opening.** It
  measured only from the courtyard's corners to the rule area's edges, so
  an area narrower than the courtyard, starting 0.02 mm in front of it,
  was more than 0.5 mm from every corner and did not count. It now
  measures edge to edge, both ways round. dyad.ink's FFC connectors
  failed on 0.4.0 with their cable paths drawn.

## 0.4.0 (2026-12-18)

- **PCB-ESCAPE reads the board's `.kicad_dru` clearance rules.** A rule
  that widens the clearance round a net could wall in a pad the gate
  passed at the net class's clearance; a rule that narrows it could free
  one the gate failed. A matching rule now stands in for the class, the
  last one in the file winning, as in KiCad. kforge reads NetName,
  NetClass, Type, Reference and memberOfFootprint conditions, which covers
  every rule on the boards it was proven on, and refuses a board with a
  clearance rule it cannot read.

- **FAB-STACKUP holds the board to the house's layup.** Name the build in
  kforge.toml (`[board.stackup] layup = "JLC04161H-7628"`) and each
  dielectric gap must be what the house lays: core or prepreg, its
  thickness within 0.01 mm, and its Er within 0.05, weighted across
  sublayers. The JLCPCB profile holds JLC04161H-7628, JLC04081H-3313 and
  JLC06081H-2116 with their Er by glass style. A board that names no layup
  is checked as before. On the case-study boards every gap's type and
  thickness matched and every Er failed: KiCad's default 4.5 is none of
  JLCPCB's.

- **PCB-BODY: every part's 3D body stays inside its courtyard.** New
  layout and fab gate. It exports the board's STEP, as `kforge board step`
  does, and fails each part whose body stands more than 0.01 mm past its
  courtyard, naming the side. Neither KiCad's DRC nor FP-KLC compared the
  two: an EasyEDA courtyard stopped 0.19 mm short of its connector, and one
  drawn by hand came out mirrored. A board with a 3D model this machine
  does not have is refused, not passed. The gate adds about 5 to 10
  seconds a board.
- **`kforge board sync --no-model REF`** leaves a part's 3D model out, for
  a stock footprint whose model KiCad's library does not ship. The worked
  example's USB-C receptacle (KiCad's HRO footprint) now carries none.

## 0.3.0 (2026-12-18)

- **SCH-DATASHEET reads `C_IN1` as a capacitor.** It took a reference's
  class to run up to its number, underscores included, so on a board that
  names parts `C_IN1` and `R_USBDM1` no capacitor or resistor counted and
  every decoupling, pull and series rule failed. The class now stops at
  the underscore, as it does at the number.
- **Part facts can say a pin must never float: `held = { to = "PIN" }`.**
  TPS7A02's EN pulldown disconnects once EN has been high, so a switch from
  VIN to EN with no pulldown left a built board's rail on after the switch
  opened. SCH-DATASHEET passes a held pin when another part drives its net
  (a pin typed output, bidirectional, tri-state or power) or a resistor
  runs from it to PIN's net, a supply or a driven net, and fails one only a
  switch or connector reaches. The shipped TPS7A02 fact (C2860046) now asks
  this of EN in place of `connected = true`.
- **FAB-FLEX checks what a flex board's stiffener is, and the job file
  records it.** The drawing said where the stiffener goes; its side,
  material and thickness were in no file kforge read. A flex board now
  declares `stiffener_side`, `stiffener_material` and
  `stiffener_thickness_mm` beside `stiffener_layer` in `[boards.<name>]`,
  and FAB-FLEX fails one that leaves them out or names a material or
  thickness its house does not list. The flex house facts list their
  stiffeners by material. **Upgrading:** a flex board that passed before
  fails until it declares the three keys.
- **`kforge source basic-alt` lists Extended passives a Basic part could
  replace.** JLCPCB charges a loading fee for each unique Extended part, and
  a board went to quote with a 27 ohm and a 1.8 kohm resistor as Extended
  where Basic 22 ohm and 2.2 kohm would have done. For each Extended chip
  resistor and ceramic capacitor in the BOM it prints the Basic part of the
  same package and value, or the nearest Basic value either side with the
  change in per cent; a capacitor's alternative is rated for at least its
  voltage. A report: it changes nothing, and fails only when a lookup does.
- **`kforge board place` keeps clear of a fine-pitch connector's escape.**
  On dyad.ink Rev B it packed a resistor 1.0 mm in front of a USB-C's
  0.5 mm pad row, and two pads could then be neither fanned out nor
  routed. A connector with pads at 0.5 mm pitch or finer now keeps
  `--escape` mm (default 1.5) clear in front of each wired pad; a part
  with a pad on that pad's net may still stand there. `--escape 0` packs
  as before.
- **`kforge board escape-report` counts the via sites round each
  fine-pitch part.** ICARUS Rev B's nRF had about one via site for each of
  its 32 signal nets and the router stalled there for hours. For each part
  at 0.5 mm pitch or finer it prints its signal nets, the vias of those
  nets already near it, and the free spots a via fits within 1 mm of its
  courtyard. A report, never a gate: a ratio that stalls one router can
  route on another.
- **PCB-DRC says where a copper sliver is.** KiCad's DRC reports
  copper_sliver with no item and no position, so dyad.ink main's was
  hunted down by hand in 2026-10 and recorded beside the wrong pad. kforge
  now runs KiCad 10's own sliver test (drc_test_provider_sliver_checker)
  on each layer's merged copper and gives each finding its place. On that
  board it names (43.23, 112.52) by NT1; a no-pour keep-out there clears
  the sliver, one at the pad first blamed does not.
- **PCB-ESCAPE fails a pad no router can connect.** A pad walled in by
  other nets' copper shows up only as "no path" on every router pass:
  ICARUS Rev B's router failed two sealed LED cathodes for 120 passes,
  about five hours. Each SMD pad its net's copper does not yet cover is
  traced on a 0.02 mm grid, at its net class's track, clearance and via;
  it fails when its free copper holds no via site and none of its net's
  copper. A rule area that forbids tracks or vias counts against it. On
  that board it names exactly the two cathodes, in 0.4 s.
- **PCB-MATING holds a socket, FPC or USB part to a parts keep-out.**
  dyad.ink main shipped with a capacitor in front of its microSD socket's
  opening, and every check passed: nothing on the board said where the
  card goes. A part with a mating fact (a new kind, in `mating/`, keyed
  by LCSC number) or on KiCad's own Connector_Card, Connector_USB or
  Connector_FFC-FPC footprints now needs a rule area that keeps
  footprints out, in its footprint or on the board touching its
  courtyard. A part across the board edge passes. kforge ships facts for
  Molex's 104031-0811 microSD socket (C585350) and Hirose's FH34SRJ
  6, 10, 24 and 30-way FPC connectors (C224194, C324723, C324726,
  C324727).
- **`kforge board stackup --type N=core|prepreg` sets a dielectric's
  type.** Only KiCad's Board Setup could, and dyad.ink's two 4-layer
  boards called the same build each way round. The type is read back
  from KiCad's IPC-2581 export, as Er is.
- **The RV-3032-C7 TA-QA (C5366550) has its part fact.** Only the TA-QC
  (C5127802) had one, so a board that moved to the automotive grade got
  `no-fact:C5366550` from SCH-DATASHEET. The Application Manual's rules
  hold for both grades (section 1.3, p8).
- **`kforge sch render --circuit` shows only what SKiDL says about the
  circuit.** A passing capture printed `ERROR: No footprint for
  PWR_FLAG/#FLG01`, fp-lib-table warnings, a tag warning from Python's
  import machinery and SKiDL's count of them, and a reader took them for
  errors. Those lines are left out; a real part with no footprint, and
  any line kforge does not know, is still shown. SKiDL's log keeps all.
- **`kforge board stitch` and `fixvias` find a via spot in a narrow
  pocket.** They tried 16 angles a ring, rings 0.1 mm apart, and stepped
  over a clear pocket about 0.2 by 0.14 mm beside a pad (`stitch --pad
  C2:2` on dyad.ink said no clear spot; a via fitted 0.3 mm off the pad's
  edge). Spots are now tried every 0.05 mm both ways. A long search with
  no spot to find takes about twice as long.
- **A part on KiCad's own chip footprint is not held to another land's
  rotation fact.** R30 (C17477) on `R_0805_2012Metric` failed FAB-ROT and
  `kforge board fab` because the shipped C17477 fact was measured on an
  inductor's `L_0805_2012Metric`. A listed chip footprint needs no fact,
  and one from another land now leaves it as if it had none.
- **PCB-AMPACITY holds a net to the current it carries.** A net declares
  it in kforge.toml beside its voltage (`[nets.VBAT] amps = 2.0, source =
  "J1"`, with optional `fault_amps`, `rise_k` and `load`), and the layout
  and fab stages sweep the net's copper from the source to the load, or
  without one to the net's farthest pad, as `kforge ampacity check` does. Before, a battery net routed at its net
  class's minimum width shipped: nothing ran the check.
- **The ampacity sweep measures thin tracks exactly.** It sampled each
  circle at a fixed 360 points, 0.35 mm apart 20 mm from the source, so a
  0.3 mm track fell between samples (0 A) or counted a whole sample's arc.
  It now works out where each circle crosses the net's tracks, pads and
  pours. `--samples` is accepted and ignored.
- **`kforge ampacity check` stops at the net's far end.** Swept past the
  farthest pad, its circles crossed nothing and reported a 0.00 A
  bottleneck there.
- **`kforge board fanout` names what blocks a pad.** A pad it could not
  fan out was listed as `not placed: J1:A6` and nothing more. It now names
  the copper that stopped it most often, as `not placed: J1:A6 (blocked
  by R1:2)`: a pad by reference and number, a via or track by its net, a
  pour, a rule area, or the board edge.
- **FP-KLC tests each pad against the courtyard's outline.** It tested
  pads against the courtyard's bounding box, so a notched courtyard whose
  edge runs through a pad passed, while `kforge lib courtyard` rewrote the
  same footprint (EasyEDA's FH34SRJ-24S, C324726). The gate now uses the
  fixer's test. It is stricter: a library footprint that passed before
  can fail now.

## 0.2.19 (2026-12-17)

- **Edge.Cuts drawn inside a footprint is a board edge.** A board whose
  outline, slot or cutout is a mechanical footprint had no outline as far
  as kforge could tell: PCB-OUTLINE went NA, and FAB-PANEL and the other
  edge-distance checks did not see those edges. They are now read with
  the board's own drawings, moved into the board frame like the
  footprint's pads.
- **PCB-OUTLINE fails a board with parts and no outline.** It reported
  NA, "nothing to check against", where it could not check and no house
  could cut the board. A board with neither parts nor outline is still NA.
- **A sheet placed more than once now counts each placement.** A
  schematic that draws one sheet file as several sheets (two channels
  drawn once) lost every placement's parts but one: kforge read each
  symbol's Reference property, which holds one placement's reference, not
  the per-placement references KiCad keeps in its instances. SCH-PARITY,
  SCH-DATASHEET and `kforge next` saw only one channel.

## 0.2.18 (2026-12-17)

- **SCH-DATASHEET derates capacitors for DC bias.** A cap rule can now
  carry `effective_uf`, the least that must be left at the net's DC
  voltage, and the six shipped facts whose datasheets state such a
  minimum now do (TPS63802, TPS7A02 in both voltages, nRF52833, BQ25180,
  TPS61023). The gate reads each capacitor's DC-bias curve, a new fact
  kind in `bias/` keyed by LCSC number, at the voltage the board declares
  for the net in `kforge.toml` (`[nets.NAME] volts = N`). Before, a 10 uF
  0402 counted as 10 uF against a 7 uF effective minimum whatever it kept.
  A capacitor with no curve, or a net with no declared voltage, is a
  finding (`bias:<LCSC>`, `volts:<net>`) only where the rule's verdict
  turns on it. **A board using one of these parts needs its nets'
  voltages declared** or it gets `volts:` findings.

## 0.2.17 (2026-12-16)

- **License:** kicad-forge is now under the GNU General Public License
  v3.0 or later. 0.2.16 and earlier stay MIT.
- **Tutorial:** `examples/qwiic-power/tutorial.md` rebuilds the example
  board with an agent, step by step, then breaks it on purpose to show
  what each gate refuses. The README now shows the board, the pipeline
  and the circuit as code.
- **Plugin guard:** a shell command that rewrites a `.kicad_pcb` is now
  refused like an Edit of one: `sed -i`, `perl -i`, `awk -i inplace`, a
  `>` or `>>` redirect, or `tee`. A script that opens the file itself is
  still not caught.
- **kforge new:** the starter's `board` task now packs two-pad passives
  with `kforge board place` (R1 is left to it), and its `route` task
  places reference labels with `kforge board labels`. A new board runs
  the same pipeline as the worked example.
- **Gate output:** an accepted override that settles two identical
  findings is listed once with its count, `key (x2)`, not twice.

## 0.2.16 (2026-12-14)

- **FAB-LAND ignores paste-only aperture pads.** A stencil opening drawn as
  its own unnumbered pad on F.Paste has no copper and is not part of the
  land: TI's square apertures on dyad.ink's DSBGAs doubled their pad count
  and failed the gate.

## 0.2.15 (2026-12-14)

A flex joined across an offset keeps its conductors' spacing at the bends.

- **`kforge board join` leads run straight out of each pad.** Each lead now
  leaves along its own part's axis nearest the other part, and only the
  middle run crosses any offset. Aimed at the other part's origin, the
  leads sloped with any offset between the two: on dyad.ink's Rev B hinge
  flex, a 1.5 mm jog tilted each lead 0.2 mm towards the flex's edge and
  brought neighbouring conductors to 0.18 mm at the bends.

## 0.2.14 (2026-12-14)

A re-route of a few nets keeps off the pours, and a part JLCPCB's catalogue has no record of no longer stops SRC-LIVE.

- **SRC-LIVE reports a part JLCPCB's catalogue has no record of, instead
  of crashing.** A search that finds nothing answers with a null list, and
  the gate stopped with a TypeError: Seiko CPH3225A, C6048128, whose part
  page JLCPCB lists but whose assembly catalogue does not.

- **A route of named nets keeps clear of the pours.** `kforge board route
  --net` dropped the outer pours from its copy before reading their
  outlines, so the router got no keep-out and cut a late net through them:
  on dyad.ink Rev B main, SPI_SCLK through the SYS and VBAT pours.

## 0.2.13 (2026-12-13)

Fanout that joins a pad to its pour, so a battery path comes out the same every route.

- **`kforge board fanout --to-pour` joins a pad to its own net's pour.** A
  short lead out of the pad, then straight to the nearest clear point
  inside the pour within `--reach` mm, with a via there when the pour is on
  another layer; locked, so the router keeps it. On dyad.ink Rev B main the
  router joined a charger's 0.4 mm-pitch SYS and VBAT balls, and the caps
  beside them, to their pours in some runs and not others; drawn this way
  they are the same every run, and SYS carries 2.1 to 2.2 A where it
  carried 0.8. A pad it cannot join is named with the reason.
- **Every piece of a pour reaches the router as a keep-out.** A pour with a
  narrow neck comes apart when inset by 0.6 mm, and only the first piece
  was kept clear of: the router cut a column of the SYS pour.

## 0.2.12 (2026-12-12)

Pours that the router joins: their own net reaches the edge.

- **The router's keep-out over a pour is inset 0.6 mm**, so the pour's own
  net can reach its edge. Over the whole pour it kept that net off too: on
  dyad.ink Rev B main the charger's VBAT ball and its capacitor were left
  unjoined to the VBAT pour. With the strip open, VBAT carries 3.5 A from
  the hinge connector and 2.6 A from the capacitor at a 10 K rise.

## 0.2.11 (2026-12-12)

0.2.10's release run failed before publishing; 0.2.11 is the same release
with one fix.

- **A pour with fewer than three points is refused before anything is
  read**, so it names the pour even where KiCad's libraries are absent.

## 0.2.10 (2026-12-12, not published)

Pours: a net's copper over an outline of its own, kept whole through routing.

- **`kforge board sync --pours FILE` draws a net's copper over an outline of
  its own.** `--zone` pours a net over the whole board; a battery path the
  router's tracks are too thin for needed copper only between a connector
  and a charger. Each `[[pour]]` table gives a net, its layers and an
  outline of points in the outline drawing's frame, as `place.toml`; sync
  draws it as `kforge:pour:NET` above the planes, pads joined solidly, and
  redraws it each run. On dyad.ink Rev B main, VBAT from the hinge
  connector carried 0.86 A at a 10 K rise against a 2 A peak as routed.
- **`kforge board route` keeps the router off each pour, and `stitch` and
  `fanout` keep other nets out of it.** Freerouting treats a pour as no
  obstacle: on dyad.ink Rev B main it ran other nets across the VBAT pour on
  F.Cu and cut it in three, and stitch then joined a ground pad to its via
  straight across it. Each `kforge:pour:` zone now goes to the router as a
  keep-out on its layers, so other nets take the other layers, and the
  placer behind stitch and fanout refuses another net's via or track in it.

## 0.2.9 (2026-12-11)

Courtyards tested against their outline, mated plugs and body heights in
`board step`, and rotation facts that ignore thermal vias.

- **`kforge lib courtyard` tests each pad against the courtyard's outline,
  not its bounding box.** A notched courtyard whose edge ran through a pad
  passed: EasyEDA's FH34SRJ-24S (C324726) cuts through the middle of both
  mounting tabs, and was left as it was. A pad must now lie wholly inside
  one closed shape the courtyard draws, or the courtyard is grown to a
  rectangle as before. Courtyard lines that close no outline, and arcs,
  are still tested against the bounding box.

- **`kforge board step` adds each connector's mated plug.** A STEP has
  the receptacle and never the plug in it, so a case could pass a fit
  check and have no room for the plug. A part with a plug fact
  (`kforge/facts/plugs/<LCSC>.toml`) gets a solid named `<ref> mated
  plug`, placed on its body: a prism around the circle a turning plug
  sweeps (a U.FL), or a box out of the side a fixed plug goes in at.
  `--no-plugs` leaves them out. Two facts ship: the ESP32-S3-WROOM-1U's
  U.FL (C3013946) and a side-entry SH 1.0 header (C7430445).

- **`kforge board step` checks where each body sits.** A part with a body
  fact (`kforge/facts/bodies/<LCSC>.toml`: height above the face it is
  mounted on, and below it for a mid-mount or through-hole part, with the
  datasheet page) must come out of the STEP within 0.15 mm of it, or
  nothing is written. The STEP is read as KiCad wrote it, assemblies and
  back-side parts included, so what is measured is what a fit check will
  get. Four facts ship: a mid-mount USB-C (C2906289) and three TI chips
  whose EasyEDA models sit inside the board on one of the case-study
  boards. `board step` takes `--repo` for the repo's own facts.

- **Rotation facts ignore thermal vias.** A rotation fact that records its
  footprint's pads used to stop holding on a board that added or dropped
  the vias inside a ground pad. Through-hole pads inside a larger pad with
  the same number are now left out when a fact's pads are recorded and when
  they are compared.
- **The ESP32-S3-WROOM-1 (C2913198) and GCT USB4085 (C7095263) facts now
  record their pads**, from KiCad's library drawing. A board whose USB4085
  footprint renames the shield pads (S1 for SH) fails FAB-ROT as drawn
  differently; put the footprint back to the library's, or re-measure the
  part on it.

## 0.2.8 (2026-12-09)

Routing you can repeat and aim, a polarity check on two-pad parts, and
per-dielectric Er.

- **`kforge facts verify-rotation` checks a two-pad part's polarity dots.**
  It matched pads by number alone, so where two libraries number the
  marked end differently it gave a clean fit at the wrong angle: MRBP v3's
  VREG inductor measured 0 and would have been placed backwards. Where
  both footprints draw a dot and they mark different pads, it now gives
  no angle and names the one that puts the dots together. EasyEDA's
  pin-1 corner marker (layer 101) is not read as a dot.
- **48 shipped rotation facts now record the pads they were measured on**,
  and hold only on a footprint drawn the same way. Each was re-measured
  first and came out equal; every placed part on the boards kforge was
  proven on resolves as before.
- **`kforge board route` keeps tracks as far from a netted pad as it
  asks.** KiCad's export drops a pad's own clearance. A pad on no net was
  already passed to Freerouting as a keep-out; a pad on a net now gets a
  clearance class of its own. On the example board, with 0.6 mm asked
  round a ground pad, the router had run a VBUS track 0.235 mm from it.
- **The same board steps give the same board, and the same route.** KiCad
  drew each new item's id at random and hands items to the router in id
  order, so two syncs of one netlist routed differently. Every board step
  now seeds the ids from the board file and the step.
- **`kforge board route` lets tracks run through a parts keep-out.** KiCad's
  export wrote a rule area that refuses only footprints (an FPC corridor)
  as a copper keep-out. It is left out of the router's input; the board
  keeps it.
- **`kforge board route --net NET` routes only the nets named** (repeatable),
  holding every other track and via where it is and keeping only those
  nets' copper from the router. A finished board's last few unrouted nets
  are one command; it wraps the recipe the field notes gave for doing it
  by hand.
- **`kforge board stackup --epsilon-r N=ER`** sets one dielectric's
  relative permittivity, as the fab quotes it per material, where kforge
  wrote 4.5 for every dielectric. KiCad's IPC-2581 export reads it back.
- **`kforge board sync` parks new parts that have no placement** in rows
  below the outline, and prints them. They all went to the frame's
  corner, on one spot, and KiCad's DRC, which caps its findings per type,
  then had no room left to report the placed parts' own overlaps.
- **3D model checks read KiCad's own path variables.** `board sync` and
  `board step` resolved a model path from the environment only, so a model
  under a variable set in KiCad's Configure Paths (easyeda2kicad's
  `${EASYEDA2KICAD}`) was never checked. They now read the newest KiCad's
  settings after the environment. The variable's value is still never
  printed.

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`. Nothing
already on a board moves. A part new to a board with no placement now
lands below the outline: place it, or run `kforge board place`. If
FAB-ROT now calls a part "redrawn", its footprint's pads differ from the
ones its shipped fact was measured on: measure it with
`kforge facts verify-rotation REF --record`.

## 0.2.7 (2026-12-09)

PCB-PLACE checks exposed pads and pour islands, the `forge` command is
gone, and SKiDL 3 is supported.

- **PCB-PLACE checks two more things**, from the board alone, so it now
  also runs on a board with no schematic. An exposed pad on a poured net
  must have at least one via in it (`U4:41:no-via`). A pour island of
  1 mm2 or more on an outer layer must have a via or plated hole of its
  net (`island:GND:F.Cu@32,32`). Expect findings on boards that passed:
  small ground pads under DFN and SON parts, and scraps of pour that
  nothing stitched.
- **The `forge` command is gone**, with the names that went with it:
  `forge.toml`, `forge.facts/`, `forge.overrides.toml`, `FORGE_*`
  variables, the `forge:*` task aliases, the `forge-ref` workflow input
  and the `~/.cache/forge` folder. A repo that still has a file under an
  old name is told the `git mv` that renames it. Markers inside files
  kforge once wrote (zones named `forge:`, sheets drawn by `forge`, old
  blocks in CLAUDE.md and mise.toml) are still read. If Freerouting was
  cached under the old name, move it:
  `mv ~/.cache/forge ~/.cache/kforge`.
- **SKiDL 3.0 is supported** beside 2.3: the `skidl` extra now takes
  either. A real board's netlist and drawn schematic came out the same
  under both.

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`, then the
layout gate:

- **PCB-PLACE** may now find exposed pads with no via and pour islands
  with none. Add the vias (`kforge board stitch` for the islands), or
  accept each with the reason it stands.
- **If anything still calls `forge`**, change it to `kforge`. If
  Freerouting is cached in `~/.cache/forge`, move the folder to
  `~/.cache/kforge`, and change any path that names it.

## 0.2.6 (2026-12-09)

A fab package that no longer matches its board is refused, a part fact
can state five more things, and a moved Drill/Place origin no longer
moves a board.

- **Part facts can state five more things**, so SCH-DATASHEET can check
  them: a capacitance maximum (`max_uf`, counted over every capacitor on
  the net); a minimum met by capacitors added up (`together = true`); an
  inductor on a pin (`inductor`); a pull-up to a rail that is not a pin
  of the part (`pullup`, to any net a part has a power pin on); and a
  rule for one configuration only (`when`, read from how the board is
  wired). PCB-PLACE adds up the capacitors in reach for a `together`
  rule.
- **FAB-PACKAGE** (fab stage): the fab package on disk must have been
  written from the board as it is now. `kforge board fab` writes
  `kforge.package.json` beside the package, holding a SHA-256 of the
  board and of each file. A package written from an earlier board, one
  with a file changed since, and one with no record are each refused;
  `kforge next` says which. **A package written by an older kforge has
  no record and fails until it is written again**, or is accepted as
  the record of an order already placed.
- **Moving a board's Drill/Place origin no longer moves the next sync.**
  `board sync` kept its drawing frame in that origin, which fab guides
  tell people to move before exporting; the next sync then redrew the
  outline and re-placed every part in the new frame while the tracks
  stayed. The frame is now recorded in the project file as the text
  variable `KFORGE_FRAME_NM`. A board synced before takes its frame from
  the origin once, on its next sync: check the origin is where kforge
  left it before that sync, and commit the `.kicad_pro`.
- **The field notes were read against the gates as they are.** One was
  wrong and is corrected: it recommended swapping a 27 ohm USB series
  resistor for a Basic 22 ohm, which SCH-DATASHEET now refuses for an
  RP2350. Others name the gate or command that has since taken them over.
- The project has a code of conduct (the Contributor Covenant).

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`, then:

- **Fab packages.** A package already in the repo has no record and
  fails FAB-PACKAGE. Write it again with `kforge board fab`, or, if it
  is the record of an order already placed, accept the finding with
  that reason.
- **The drawing frame.** The next `kforge board sync` records the
  board's frame in its `.kicad_pro` as `KFORGE_FRAME_NM`, taking it once
  from the Drill/Place origin. If that origin has been moved since the
  outline was drawn, put it back first. Commit the `.kicad_pro`.
- **Part facts.** A repo's own facts keep working unchanged.

## 0.2.5 (2026-12-09)

Two checks for things a board could get wrong and still pass: where a
datasheet's capacitors stand, and what its resistors are worth. A board
that passed 0.2.4 can fail this release; that is the point of it.

- **PCB-PLACE** (layout and fab stages): each capacitor a part's
  datasheet fact asks for must stand within 3 mm of the pin it serves,
  measured between the two pads' copper. Every request needs a capacitor
  of its own in reach. `[board] cap_distance_mm` in `kforge.toml` sets
  another reach; a finding's key ends in the distance in whole mm
  (`U4:8:cap@4mm`).
- **SCH-DATASHEET checks three more things.** A `pull` can give the
  resistor's range (`min_ohm`, `max_ohm`); `series` asks for one resistor
  of a given value as the only thing on a pin; `unconnected = true` is
  for a pin the datasheet says not to connect. The BQ24075, BQ24040 and
  RP2354A facts state what their datasheets give, so a board with 22 ohm
  on an RP2350's USB lines, where 27 is required, is now refused.
- A `cap` rule can list other pins of the same supply its capacitor may
  stand by (`near`), for a minimum the datasheet states for a supply and
  not for each pin.
- `kforge facts show parts` lists what each part's fact asks for, pin by
  pin.
- **The skill is a short core with a reference for each stage**, and
  covers the eight commands it never mentioned. A test checks every
  `kforge` command the docs show against the real parser.
- The LTR-308ALS-01 fact cites the datasheet's current revision (C,
  2024), and says why its NC pin has no rule.
- `CHANGELOG.md` holds every release's notes; a change adds its line
  under Unreleased.

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`, then the sch
and layout gates. For each PCB-PLACE finding, move the capacitor to its
pin or accept it with the reason it cannot be nearer. A repo's own part
fact keeps working unchanged; add `min_ohm`, `max_ohm`, `series` or
`unconnected` to it where its datasheet states them.

## 0.2.4 (2026-12-08)

The front of the pipeline is on the ladder, design rules are one command, and the commands that edit a board can be tried first.

- **`kforge next` starts at the brief.** Two rungs come before the circuit: `brief` (`decisions.md`) and `golden` (the golden netlist). A repo from `kforge new` stays at `brief` until its Brief says what the board must do. A board with no `decisions.md` or golden netlist is not sent back: the rung reads done and says the file is absent. `--json` lists eight stages where it listed six.
- **`kforge board rules`** raises every design rule under the fab house's floor up to it, for the board's own layer count and copper weight, and never loosens one. KiCad's defaults leave `min_clearance` and `min_connection` at zero, so a board made outside `kforge new` needed a walk through Board Setup before its DRC meant anything. PCB-ARMED and FAB-DFM name the command when a rule is unset or under the floor.
- **`--dry-run`** on `stitch`, `fanout`, `join`, `unroute`, `clean`, `fixvias`, `widen` and `labels`: the whole run, KiCad's DRC included, on a copy that is thrown away. `unroute` now prints what it removed as well as what it left.
- **`board sync` links each footprint to its schematic symbol**, as KiCad's own update does, so cross-probing works and Update PCB from Schematic matches the parts it finds. A board synced before gains the links on its next sync from the schematic; nothing moves.
- **A net or part the board does not have is refused.** A mistyped `--net` printed "stitched: 0 vias" and exit 0. `stitch`, `widen`, `unroute`, `fanout` and `join` now stop with one line and exit 2.
- **Four failures that ended in a crash or a traceback say why:** `labels` on a board with no outline, `join` between two parts on one spot, a stiffener layer that did not plot, and a file KiCad cannot open as a board.

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`. A script that reads `kforge next --json` by position should read stages by `id`: `brief` and `golden` now come first. `kforge board join` exits 2, not 1, when it cannot run.

## 0.2.3 (2026-12-08)

Easier to read and harder to misuse: findings say where they are, bad inputs say what is wrong, and a stock lookup that failed can no longer be accepted away.

- **A finding says where on the board it is.** A finding KiCad's DRC located ends with `at (x, y) mm`, in the coordinates the board file holds. A repeated finding is one line with its first four places and a count of the rest; `--all` and `--json` give every one. PCB-DRC, PCB-SILK, PCB-LIB, PCB-PARITY and PCB-DRC-OTHER fill it in.
- **A notice is printed once.** PCB-DRC-OTHER explained why a category has no gate on every finding of it. That is now one `note:` line for each category, and `notes` in `--json`.
- **An input kforge cannot use is one line and exit 2.** A missing file, a folder given for a file, a board or `kforge.toml` that cannot be read, and a repo folder that is not there each print an `error:` line naming the file. Most were Python tracebacks with exit 1, the same code as findings. `kforge --help` lists the codes: 0 done, 1 a check found something, 2 could not run as asked.
- **Every argument has help text**, and `kforge gate --stage layout --list` names the gates a stage runs and what each checks.
- **SRC-LIVE keys a failed stock lookup as `unchecked:<LCSC>`**, which cannot be accepted. It used to share the part's own key with "0 in stock", so one accept covered both. kforge also asks once more when JLCPCB answers with its throttling page.
- `bom html` and `board diff` take `--out` like the other commands; `-o` and `--output` still work.

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`. An accept recorded against a part whose stock could not be checked no longer matches: the run names it, and it can be deleted.

## 0.2.2 (2026-12-08)

Part facts for 26 more parts, and three fixes found while moving board repos to 0.2.1.

- **Part facts.** kforge now ships the requirements facts written for the boards it was proven on: 28 parts in all, among them the RP2354A, nRF52833, ESP32-S3-WROOM-1U, BQ24075, BQ25180, MAX17048, TPS63802 and IS31FL3741A. A board that uses one starts with its datasheet already read; SCH-DATASHEET checks the circuit against it.
- **SCH-DATASHEET** says when a repo's own part fact replaces a shipped one, as `fact:<LCSC>`. A copy that asks for the same should be deleted, so a correction to the shipped fact reaches the board. One that differs on purpose can be accepted with the reason.
- **A supplier's reply is never printed as it arrived.** When JLCPCB limits requests it answers with a web page, and SRC-LIVE printed 300 bytes of it for every part. It now says so in one line and suggests running again. Anything quoted from a reply is cut short, with non-printable characters written out.
- **`kforge harness sync`** no longer lists an old block's own lines as hand-written when a board path has a space in it.
- **PCB-DRC reports an unrouted net once, keyed on the net** (`unconnected_items:NET`). KiCad names different items for the same missing connection on each run, so the old keys changed every time and an accept could not hold. An accept recorded under an old key no longer matches; the run names it.

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`, and delete any file in `kforge.facts/parts/` that SCH-DATASHEET reports as asking for the same as the shipped one.

## 0.2.1 (2026-12-08)

Three things found while moving real board repos to 0.2.0.

- **PCB-PARITY** compares a board with the schematic the run names. KiCad itself only looks for `<board>.kicad_sch` beside the board, so one circuit built into several boards (five lengths of one flex, say) could not be checked at all. The gate now has KiCad compare them on copies in a temporary folder, and the evidence line says which schematic was used. Nothing is written beside the board.
- **`kforge gate --accept`** refuses a gate that could not make its check (`GATE=unchecked`, `GATE=error`). It used to record an override that could never apply. A failing run now says which gates could not check, and offers `--accept` only when there is a finding to accept.
- **`kforge harness sync`** says which hand-written lines it replaced in `mise.toml`: a command, setting or comment that someone added inside the generated block. The block is still regenerated; keep a task of your own outside the `kforge:begin` and `kforge:end` markers.

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`.

## 0.2.0 (2026-12-07)

Three new checks, rotation facts tied to the footprint they were measured on, and JSON output. A board repo that upgrades has something to do: see **Upgrading** below.

### New checks

- **FAB-FIDUCIAL** (fab stage): a side with fitted SMD parts and fewer than three fiducials is a finding. An order that needs none, such as JLCPCB's Economic PCBA, records that with `--accept`. `kforge new` and the tutorial board now carry three.
- **FAB-PANEL** measures courtyards, not only pads. A courtyard past the board edge is always a finding, keyed `overhang:REF`; with an edge keepout declared, the smaller of the pad and courtyard gap counts.
- **PCB-PLANE** finds a via on a plane's net that misses the plane's main fill.

### Rotation facts

- A rotation fact holds only on the footprint it was measured on. Chip resistors, capacitors and inductors from KiCad's stock libraries stay exempt.
- Facts are stored one file per part and footprint (`LCSC__footprint.toml`). Files under the old names keep loading.
- A fact can record its footprint's pad positions, and is then used only where the pads match within 0.02 mm.
- `kforge facts verify-rotation REF --record` measures a part and writes the fact. `kforge facts add-rotation` now needs `--footprint`.

### Also

- `kforge gate --json` and `kforge doctor --json` print the run as one JSON document.
- A failing gate run ends with what failed and how to settle it; long finding lists are counted, with `--all` to print every one.
- `kforge board fanout` sizes each via from its net class.
- `kforge board sync` keeps a replaced footprint's reference label where it was, and notes 3D models that will not resolve. `kforge board step` names missing models before the export; `kforge doctor` checks the 3D model library.
- `kforge board route` keeps the router clear of pads with their own clearance and no net (fiducials).
- **PCB-ZONEFILL** no longer counts pixels that changed alone. On KiCad 10.0.8 a board poured by an earlier 10.0 sat one pixel from a false failure.
- HARNESS-SYNC does not apply to a repo that has no generated block.

### Upgrading

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

In a board repo, after moving the pin:

1. Run `kforge harness sync`. The fab gate checks that the repo's generated block matches the installed kforge.
2. Run `kforge gate --stage fab` and settle what is new:
   - **FAB-FIDUCIAL**: add three fiducials per assembled side, or accept with the reason.
   - **FAB-PANEL** `overhang:REF`: accept each connector that is meant to stand over the edge. An accept recorded under the old key `REF` for a part that overhangs no longer matches; record it again under `overhang:REF`.
3. Accepts for FAB-ROT `fact:LCSC` conflicts between a repo's fact and a shipped one for a different footprint now match nothing, and can be deleted.

## 0.1.1 (2026-12-07)

Six fixes since 0.1.0.

- **`kforge doctor` and `kforge gate`** no longer treat a schematic that `kforge.toml` names but is not drawn yet as found. A board fresh from `kforge new` gets a pointer to `kforge next`.
- **TPS7A02 part fact**: the input capacitor its datasheet only recommends is no longer required.
- **BOM report** (`kforge bom html`): usable from the keyboard, with visible focus, readable contrast, and states that do not rely on colour alone.
- **`kforge board place`** keeps a new part's pads clear of tracks already routed, and leaves a routed board's placement unchanged when run again.
- **`kforge board labels`** never leaves a reference label nearer a neighbour's pad than its own.
- **`kforge board clean`** fills pours before asking what dangles, and keeps any via whose removal would leave more of the board unconnected.

```sh
uv tool install --upgrade "kicad-forge[skidl]"
```

After upgrading in a board repo, run `kforge harness sync`: the fab gate checks that the repo's generated block matches the installed kforge.

## 0.1.0 (2026-12-06)

The first public release.

kicad-forge takes a KiCad board from an idea to a fab package, with an agent and a person working together: the agent writes the circuit and drives the tools, and `kforge` checks every stage with gates that pass, fail or do not apply.

```sh
uv tool install "kicad-forge[skidl]"
kforge doctor
```

- Start with the [README](https://github.com/acornelissen/kicad-forge/blob/v0.1.0/README.md).
- [examples/qwiic-power](https://github.com/acornelissen/kicad-forge/tree/v0.1.0/examples/qwiic-power) takes one small board the whole way.
- [docs/install.md](https://github.com/acornelissen/kicad-forge/blob/main/docs/install.md) covers KiCad 10, SKiDL, Java and Freerouting on macOS and Linux.

This is a 0.x release: gate names and file formats may still change between minor versions.
