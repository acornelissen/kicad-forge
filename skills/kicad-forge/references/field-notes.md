# Field notes

Lessons from real board work that kforge does not (yet) enforce. Each one
cost time to discover. When a note becomes a gate or a kforge command,
shorten it to a pointer and say which check now covers it.

## Datasheets

- **The datasheet is the authority.** Distributor pages, EasyEDA symbols,
  forum posts and search summaries drop context, most often the difference
  between operating range and absolute maximum. A datasheet has contradicted
  the LCSC and JLCPCB catalogue rows on a part's headline figure.
- **LCSC PDFs download headlessly** from the short-form host, no lookup:
  `curl -A 'Mozilla/5.0' -o <C>.pdf https://wmsc.lcsc.com/wmsc/upload/file/pdf/v2/lcsc/<Cxxxxxx>.pdf`
  (verified 2026-08-13). `datasheet.lcsc.com/lcsc/<C>.pdf` has also worked.
  **Since 2026-10-15 both hosts return a one-line HTML page**,
  `<script>window.top.location.href='https://datasheet.lcsc.com/datasheet/pdf/<hash>.pdf?productCode=<C>'</script>`.
  Grep the URL out and fetch it with `curl -L`; 14 of 14 parts came back
  as PDFs that way (MRBP v3).
- **A real PDF can still be a stub.** LCSC served MAX17048 (C2682616) as a
  1-page "Datasheet temporarily unavailable" PDF, so `file` says PDF and
  the size looks plausible. Check the page count (`mdls -raw -name
  kMDItemNumberOfPages`) and open page 1 of anything under ~3 pages.
- **Wayback `id_` URLs can return the body gzip-compressed** with no
  `Content-Encoding` curl acts on: `file` reports gzip. Use `curl
  --compressed` or `gunzip` the result (MAX17048-MAX17049.pdf, 2026-10-15).
- **LCSC can serve a maker's non-English edition.** C2860046 (TPS7A02) is
  TI's Chinese ZHCSK09C without the land drawing; TI's English SBVS277C
  (DQN0004A land on p40) downloaded headlessly from
  `ti.com/lit/ds/symlink/tps7a02.pdf` with a Safari user agent (2026-10-16).
- **Blocked or misleading:** `www.lcsc.com/datasheet/...` returns 200 with
  Akamai HTML, so check with `file`; a `.pdf` name and a 200 prove nothing.
  JLCPCB's `jlc-prod-smt.oss-eu-central-1.aliyuncs.com` mirror returns 403.
  analog.com, mouser and st.com (intermittently) refuse bots.
  microcrystal.com refused every connection on 2026-09-24; the Wayback
  Machine had the maker's own PDFs for RV-3028 and MAX17048.
- **WebFetch does not parse PDFs.** Download with curl and read the file.
- **If a datasheet can't be fetched, stop and ask the human to download it.**
  Don't proceed on secondary extracts, and don't quietly downgrade a claim
  to "consistent with". They can fetch it in seconds; a guess costs a respin.
- Archive the PDF in the board repo, then read the outline drawing for
  polarity and land pattern before trusting any symbol or footprint.
- **A "smart enable" pulldown can let go once EN has been high.** TPS7A02
  (C2860046, SBVS277C pin table and 7.3.4): the 500k EN pulldown is
  disconnected once EN is driven high and the LDO has started. An SPST
  power switch from VIN to EN therefore leaves EN floating high when it
  opens, and the rail stayed up for seconds at full load on a built board
  (2026-11-07). The headline "floating EN = off" only holds from power-up.
  Fix: an external pulldown (1M, ~4 uA while on at 4.2 V). Read the pin
  table, not the feature list, for any EN that a switch leaves floating.

## Sourcing

- `kforge source search` covers catalogue, stock, and Basic vs Extended.
- JLCPCB and LCSC search pages are JS-rendered; WebFetch gets only the nav.
  `https://jlcpcb.com/partdetail/<Maker>-<Part>/<Cxxxx>` is server-rendered
  and fetchable for one known part.

## Footprints and land patterns

- **easyeda2kicad symbols need a pass before use.** Every pin comes out
  `unspecified`, so ERC checks nothing until types are set from the
  datasheet: write a pin spec TOML citing the datasheet table and run
  `kforge lib pins` (SYM-KLC fails a symbol with unspecified pins). Names
  are often wrong or missing: USBLC6-2SC6 pins are named
  only "1" to "6", a 16P USB-C has "SUB1/SUB2" for SBU and one shell pin
  named "0" over four pads, MAX17048 has `~{ALRT}`. 16P USB-C parts merge
  paired contacts into one pin number (`A1B12`, `A4B9`) and repeat the names
  GND and VBUS, so a golden netlist must list those by number.
- **`kforge lib footprint --fp X.kicad_mod --project hardware/main` does the
  three fixes below in one pass:** format upgrade, project-relative model
  path, and pads set from the part's land fact (pad shapes left alone).
  Replayed on one board's 23 imports, it matched 22 hand fixes; the 23rd
  was fixed from a drawing with no land fact recorded.
- **easyeda2kicad footprints load no 3D model and half-pass FP-KLC.** It
  writes the model path relative to wherever it ran (`hardware/lib/x.3dshapes/
  ...`), but KiCad resolves a relative path from the project folder, so no
  model loads. Rewrite it to `${KIPRJMOD}/../lib/...` (or a library
  variable). It also writes the pre-KiCad-6 `(module ...)` format; run
  `kicad-cli fp upgrade <lib>.pretty` so FP-KLC can check it fully. Its 3D
  model heights are also often wrong (a 2.0 mm inductor modelled at 4.0 mm):
  check before any mechanical fit.
- **easyeda2kicad draws the courtyard round the body, not the pads** (KLC
  F5.3), so KiCad's courtyard DRC and `kforge board place` both let a
  neighbour sit on pads that stick out. FP-KLC now fails it. One board had
  17 of 22 imports like this (USB-C pads 2 mm out, an ESP32 module's pad row
  0.8 mm). `kforge lib courtyard --lib X.pretty` grows each to cover its pads
  plus 0.25 mm; on a placed board, re-sync with `--refresh` and expect new
  courtyard overlaps where parts were packed against the old outline.
- KiCad's `Device:D_TVS` is **bidirectional** (pins A1/A2). Draw a
  unidirectional TVS with `Device:D_Zener` (K/A).
- **Never trust an `easyeda2kicad` footprint on sight.** Read the
  `.kicad_mod`, compute the pad envelope, compare it with the datasheet's
  recommended land, and subtract it from the placement pitch before drawing.
  - C158099 (1010 RGB LED): fetched pads 0.364 x 0.687 mm on a
    1.004 x 1.727 mm envelope, with a courtyard that did not enclose its own
    pads. Datasheet land: 0.30 x 0.35 mm on 0.95 x 1.00 mm. At 1.6 mm pitch
    the fetched footprint overlapped its neighbours by 0.127 mm.
  - EasyEDA reuses one generic land across a package class: C158099 and
    C404280 came back byte-identical though their datasheets differ.
  - Hirose FH34SRJ-24S (C324726) and -6S (C224194), measured 2026-09-24:
    pad centres, 0.5 mm pitch and tab positions matched Hirose, but the pads
    did not. The 24S had 0.25 mm contacts, which is Hirose's stencil
    aperture, not the copper; both had 1.0 mm pads and 0.6 mm tabs. Hirose's
    recommended land (FH34 catalogue 2026-08, p.8) is 0.3 x 0.8 contacts and
    0.4 x 0.8 tabs; both are now land facts. The 6S also came with a 3D
    model for a different part (`FFC-SMD_P0.50-WS-6P`).
- **EasyEDA symbols need the same scrutiny.** Those FH34SRJ symbols typed
  every pin `unspecified`, which ERC flags, and declared no footprint
  filters. KiCad 10 stores filters as a `ki_fp_filters` property; SYM-KLC
  accepts that form since kicad-forge 0467e1b.
- Derive custom footprints from the datasheet. FAB-LAND checks recorded land
  facts, but only for parts someone has measured.
- **An EasyEDA 3D model can sit at the wrong height.** A mid-mount USB-C
  (SHOU HAN TYPE-C 16P CB0.8 073, C2906289) came out of `kforge board step`
  0.7 mm deeper than its drawing: 0.79 mm past the board's far face, which
  would have read as a clash with the panel behind it. The drawing has the
  3.16 mm housing flush with one face. Before a CAD fit check trusts a
  model, compare its height above and below the board with the drawing
  (Diptynch, 2026-10-20).

## Bottom-side parts are reflected, not rotated

- A part on B.Cu is stored mirrored. No rotation undoes a reflection, so any
  tool comparing a board footprint with a vendor drawing (EasyEDA, datasheet
  land, CPL table) must un-mirror back-side parts before matching.
- **Symptom:** a large residual that is nearly equal at all four angles
  (e.g. ~4.97 mm on a QFN-60 that was correct to 0.005 mm). That's a
  reflection, not a wrong part. A wrong part gives an uneven spread.
- It hides on two-pad parts, where a reflection looks like a 180 degree
  rotation, and shows only on polarised multi-pad parts, which are the ones
  where rotation matters.
- `kforge facts verify-rotation` handles this (`board_pads_for_matching`).
  Ad-hoc scripts that dump pads without checking `fp.IsFlipped()` do not.
  Never record a rotation fact from a mirrored fit.
- **One part, two footprints, two rotations.** C189624 (LIS2DW12, LGA-12)
  measures 270 on KiCad's stock `LIS2DW12_LGA-12_2x2mm_P0.5mm` and 0 on a
  footprint made from EasyEDA's own drawing, both with a clean fit: the two
  are drawn a quarter turn apart. A rotation is a fact about a part on a
  footprint, so kforge refuses one measured elsewhere and a new footprint
  is measured again. The same goes for a project footprint named like a
  stock chip (`C_0603...`): only KiCad's own `Resistor_SMD`,
  `Capacitor_SMD` and `Inductor_SMD` chips are placed without a fact.
  (ICARUS, 2026-12-06.)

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
  run when a constraint reads 0.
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
  10.0.8, 2026-12-07, Diptynch's hinge flex: one schematic, five boards of
  different lengths). `kicad-cli pcb drc --schematic-parity` looks for
  `<board>.kicad_sch` beside the board. When it is not there it prints
  "Failed to fetch schematic netlist for parity tests", exits 0 and writes
  an empty `schematic_parity` list, which reads as a clean comparison.
  Copying the board, the schematic under the board's name, its sheets and
  the project into an empty folder is enough for the comparison to run: it
  needs no library tables. PCB-PARITY does this when the run names a
  schematic that is not the board's namesake.

## Routing

- **Adding a part to a routed board** (2026-11-07, one 0402 pulldown).
  `board place` with every existing placement TOML as `--anchors` packs only
  the new part, but it does not see tracks: its first spot put a pad on a
  0.5 mm F.Cu track. Take the spot, check it against the
  copper, nudge it clear and record it in the anchors file with the reason.
  To route only the new connection: lock every track and via in pcbnew
  (record which were unlocked), `board route` without `--fresh`, delete the
  new copper on every other net (Freerouting also lays plane-net and
  zero-length stubs), unlock what you locked, refill, then the layout gate.
  No single command does this yet.
- **A via lattice on the back walls in fine-pitch pins.** A face of LEDs
  with a through via per cathode, and the logic on the back (2026-11-03,
  a watch board, 149 px at 2.0 mm): with the vias placed as close to each
  IC's pads as clearance allowed, three 0.4 mm-pitch QFN pins sat in
  pockets of about 0.3 mm2 on B.Cu with no via site, and the router failed
  them on every pass. Keep generated vias a fan-out band off every IC's
  pads (0.40 mm beyond clearance left room for one track and a via), and
  before a long routing run flood-fill each pad's free region at the
  net's width to check it holds a via site: a pad with none can never
  route, whatever the pass count.
- **Generated escapes wall in the pads they leave to the router.** Same
  board (ICARUS Rev B, 2026-11-04): a greedy search ran each displaced
  cathode out on F.Cu to a via site one at a time and left the ones with
  no site to the router. Three cathodes over the nRF's pin row shared one
  channel; whichever escaped first ran across the others' pads and sealed
  them, and the router reported "no path" to two of them for 120 passes.
  Re-ordering or reserving leads only moved the wall. What worked: after
  the search, flood-fill each pad left to the router; while one is sealed,
  hand the escapes bounding its region to the router as well, which
  negotiates them together. A pad a generator leaves for later needs the
  same reachability check as one it never touched.
- **Under an LED via lattice a QFN gets half its via sites; count them
  before routing.** Same board (2026-11-05). Counting legal 0.45/0.30 via
  centres (0.35 mm off any pad or face track, 0.58 mm between centres)
  packed within 1 mm of the nRF's courtyard, with only the face copper as
  obstacles: 79 on Rev A.2's routed main board (which used about 27), 35
  anywhere inside the 2.0 mm lattice. On standard vias the router stalled
  at 20+ nets in conflict there, layers 4 or 6. 0.35/0.15 vias in the pins
  nearly closed it but take the drill under 0.3 mm (JLCPCB's Kelvin test
  cliff). Moving the nRF into a via-free rim outside the array (board
  grown 34 to 38 mm) doubled the real count, 22 to 42. The count runs in
  a second per spot, so scan candidate spots with it instead of routing
  each for hours. Also: judge a grid router's last few conflicts in
  KiCad DRC, not on its grid; two 1-cell "conflicts" there were clean.
- **Unrouted nets around fine-pitch parts are usually via size, not layer
  count.** 0.6/0.7 mm vias can't escape a 0.4 mm pitch QFN. Going to
  0.45 mm / 0.25 mm drill vias, 0.15 mm clearance (JLC-safe), plus GND
  stitching vias at the MCU exposed pad cut unrouted nets from 42 to 14.
  Adding plane layers barely moved it. Align the global DRC minimums too.
- Hand-route switching nodes tight per the regulator datasheet; give power
  nets a pour or island instead of leaving them to the autorouter.
- **Size battery and supply paths before routing, not after** (2026-10-10,
  Diptynch main and half-b). A "Power" class at 0.25 mm left each board's
  VBAT as one 0.25 mm, 35 mm track, about 70 mOhm on 1 oz, on a path the
  spec asks 1.5 A of. `kforge board widen` afterwards halved half-b's, but
  main's run sat in a 0.5 mm-pitch hinge bus and could not grow without
  moving its neighbours. Give such nets their own class at the width their
  current needs, and route them first.
- **A track wider than the pad it enters can tombstone a two-pad part**:
  that end heats faster in reflow. `kforge board widen` keeps the last
  stretch into each pad no wider than the pad's narrow side.
- **Run Freerouting headless, out of band.** A real route takes minutes.
  `kicad-cli pcb export` has no Specctra target in KiCad 10, so the round
  trip goes through pcbnew: `pcbnew.ExportSpecctraDSN(board, "board.dsn")`,
  then `java -jar freerouting.jar --gui.enabled=false -de board.dsn -do
  board.ses -mp 100 -mt 4` in the background, then
  `pcbnew.ImportSpecctraSES(board, "board.ses")`. Review the SES before
  importing it.
- **Freerouting 2.4.1 can leave a 0-byte SES without `--gui.enabled=false`.** It logged
  "Saving", exited 0, and wrote nothing; with the flag the same DSN saved at once
  (2026-11-08). Check the SES size, not the exit code.
- **Freerouting 2.3.0 needs Java 25** (class file 69); Java 21 fails with
  `UnsupportedClassVersionError`. Pin it in `mise.toml`.
- **A corner-placed connector's stock silk can cross a rounded outline
  corner** (2026-10-16, MRBP v3: the FPC footprint's pin-8 silk mark hit the
  R1 corner, DRC flagged it with `min_silk_clearance` 0, one re-route
  lost). Check silk against the outline when placing corner parts, before
  routing.
- **`kforge ampacity` reads a track that stops at a pad's edge as the pad's
  narrow side.** Run the track across the whole pad, and set `--r-max` so
  the sweep ends at the load pad; past it the sweep measures unrelated
  branches (a 0.5 mm charger branch read as a 1.74 A VBAT bottleneck).
- **Freerouting won't stitch SMD pads to planes.** Script the stitching, and
  check collisions against rule areas, pads, vias **and tracks**. A stitching
  pass that skipped tracks shorted 25 nets.
- **A via beside a pad is in it if its ring laps the pad** (2026-10-04,
  Diptynch main). Stitch kept each 0.2 mm hole 0.05 mm clear of its pad,
  so 0.4 mm rings sat on C8 and C26. With zero mask expansion the pad's
  aperture opens onto the ring and the hole keeps a mask sliver narrower
  than fab registration. On a tented board, keep the whole ring off every
  SMD pad: PCB-VIAPAD now refuses it (key `ring`), and stitch and fixvias
  place and move vias by ring, not hole.
- **Routing through a filled pour splits it.** A fragment with no via or
  plated hole of its own is floating copper that still looks like ground;
  KiCad only says "Missing connection between items". Find and stitch them.
- **Re-routing a few nets on a finished board** (2026-10-03, Diptynch main:
  an inductor moved beside its regulator displaced RTC_INT and a 3V3 feed).
  `kforge board route` without `--fresh` hands every unlocked track to the
  optimiser, which may move any of them, and the outer GND pours block it
  outright. Record the unlocked tracks by geometry, lock everything, re-sync
  with only the inner planes (as the route task does), route, unlock the
  recorded ones by geometry (SES import may renew UUIDs), then re-pour.
  Freerouting may still leave a net open in a congested pocket: it reported
  "29 unrouted" (plane pads, mostly) and KiCad's DRC showed the one real
  gap. Hand-route that one and let DRC judge.
- **KiCad's `connection_width` finding says where nothing is** (2026-10-04,
  Diptynch main after a re-route: a 0.067 mm GND pour neck). kicad-cli's
  JSON and text reports give only the zone's own anchor point, and pcbnew's
  `WriteDRCReport` asserts headless. PCB-DRC now adds the position ("; at
  (x, y) mm", board coordinates) by re-running KiCad's own neck search
  (`kforge.model.necks`, ported from KiCad 10's connection-width check) on
  that net's copper. That one was a via 0.24 mm from a track, under the
  pour's 0.25 mm minimum; moving the via 0.15 mm cleared it.
- **Freerouting is deterministic, the board it reads is not** (2026-10-15,
  MRBP v3). The same DSN gives a byte-identical SES, but two runs of the
  same sync + hand route gave different routes: the DSN lists wires and
  zones in UUID order, and KiCad draws UUIDs at random (kforge's
  parts-keepout zones also came out in a different order each sync). Seed
  `pcbnew.KIID.SeedGenerator(n)` before adding copper, and re-create the
  zones from a seeded generator, and the route repeats; then hand fixes
  written against its result hold. Parts-keepout rule areas also go to
  Freerouting as copper keep-outs; drop them for the route. Any change to
  the hand route reshuffles the whole result, so expect to re-derive fixes.
- **Freerouting routes plane nets and necks them** (2026-10-15, MRBP v3,
  Freerouting 2.4.1). With In1/In2 typed power and poured, it still ran GND
  and V3V3 as tracks between pads, necked to 0.11 mm at fine-pitch pads
  (track_width errors). Drop its unlocked plane-net copper after the route
  and let the pours and `kforge board stitch` join the pads.
- **Two hand tracks on a plane layer can fence an island** (2026-10-15,
  MRBP v3). Two In2 tracks crossing under a QFN, with vias at both ends
  0.8 mm apart, closed off the strip between them; the filler dropped it
  and the one V3V3 via inside (an IOVDD pin) hung. DRC only says the pad
  and the plane are unconnected. Check every plane-net via lies in the
  fill's main outline after filling.
- **Removing a part from a routed board: its copper changes net, it does
  not go** (2026-10-18, MRBP v3: status LED D2 + R20 taken out after
  routing). `kforge board sync` deletes the footprints, but the tracks stay.
  A track between two removed pads keeps the dead net's name (LED_A); a
  track from a removed pad to a pad that stays (the MCU's GPIO) is re-netted
  to that pad's new `unconnected-(U1-GPIO11-Pad15)` net, so deleting by the
  old net name (LED) finds nothing there. List the tracks by position before
  the sync, delete both names after it, refill, then run the layout gate.
  The rest of the route is untouched; no re-route needed for a removal.

## KiCad 10 headless editing

The agent toolchain is: hand-edited `.kicad_sch`, headless SWIG `pcbnew` for
boards, Freerouting CLI for routing, `kicad-cli` for ERC, DRC and export. The
KiCad GUI stays closed.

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
  `board sync` put 466 (LCSC, MPN, SKiDL line and tag) on Diptynch's main
  board. Hide each field after setting it; sync now does. KiCad's DRC names
  no item for these (`silk_overlap` with an empty item list), so hiding the
  Reference fields looks like it changes nothing: list every field with
  `fp.GetFields()`, not just Reference and Value.

### pcbnew SWIG under KiCad 10 (`kforge/board/_swig39.py`)

- **The zone filler segfaults on a board built in memory.** It reads
  net-class clearances from the project, which only a board loaded from
  disk carries. Save, then pour in a fresh process.
- **One board per process.** A second `pcbnew.LoadBoard` in the same
  process returns an opaque `SwigPyObject`, not a `BOARD`.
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

### KiCad in CI (`ghcr.io/kicad/kicad`)

- **Run the container as root** (`options: --user root`). The image runs as a
  non-root `kicad` user, the runner mounts the workspace owned by root, and
  `actions/checkout` fails with EACCES on `/__w/_temp` before any KiCad step.
- **Write the global library tables yourself.** A fresh install has no
  usable `sym-lib-table` or `fp-lib-table` until the GUI first runs, and the
  templates in `/usr/share/kicad` only chain to others through variables a
  job does not set. ERC then reports every KiCad library symbol as
  `lib_symbol_issues` and every footprint as `footprint_link_issues`. Write
  `$HOME/.config/kicad/10.0/sym-lib-table` and `fp-lib-table` naming every
  `.kicad_sym` and `.pretty` under `/usr/share/kicad` (223 and 155 in the
  10.0 image, 2026-09-24). A project's own libraries also need a
  `.kicad_pro` beside the schematic, or its tables are never read.

- **KiCad 10 keeps a local history per project** in `.history/`, itself a
  git repository. Saving a board (pcbnew or `kforge board sync`) creates it,
  and `git add` of the project folder then fails. Ignore `.history/`.

### SKiDL circuits

SKiDL (MIT, 2.3.0) is a sound way to write a circuit, and kforge draws it
(`kforge sch render --circuit board.py`), because SKiDL's own schematic
output is not usable. SKiDL 3.0 is out and untried here; the `skidl`
extra holds to 2.x.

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
  leaves it out of the exported netlist. SKiDL logs "No footprint" for it:
  set `skidl.empty_footprint_handler` to skip `#FLG` refs.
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

## Fab output and verification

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
  (the 0.5 pads keep a 0.1 ring). On a routed board, `kforge board fixvias`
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
  fee. Plain passives are the easy ones: one board had a 27R (C25100) and a
  1.8k (C25871) as Extended, both replaceable by Basic 22R (C25092, USB
  series) and 2.2k (C25879). Check every BOM line's `componentLibraryType`
  (`kforge source search Cxxx --json`: "base" or "expand") before ordering,
  not only the ICs. ENIG is not required for a 0.4 mm QFN at JLCPCB; set the
  finish with `kforge board stackup --finish "HAL lead-free"` so the job file
  and FAB-STACKUP agree with the order form.

- **Never plot from stored board settings or the GUI dialog.** Plot-setting
  drift caused two of six blockers in one review: drill marks on every layer
  including the profile, and a stale `subtractmaskfromsilk` that would have
  put silk on 517 pads. Spell out every flag in a task that lives in git,
  and never use `--board-plot-params`.
- **A severity-filtered DRC lies.** KiCad's most expensive checks
  (`silk_over_copper`, `silk_overlap`, `footprint_symbol_*` parity) are
  warnings. A board "passed" with 199 silk-over-copper violations. Run
  full-severity checks (`kforge gate --stage layout` / `fab`) before believing
  a board is clean.
- **A clean DRC can mean an unarmed rule set.** One DRC passed with a 3.3 V
  rail that had zero vias, because `min_connection` was 0.0. Check the
  constraints are armed before trusting a report (see the `.kicad_pro` note).
- **Obstacle models miss categories.** A free-space scan that checks
  courtyards, pads and silk but not tracks will place a part on a signal.
- **Analyzer caches lie.** Cached `analysis/` runs have handed review agents
  data for the wrong board. Re-derive from raw files, or run analyzers in an
  isolated directory.
- **Export STEP with `kforge board step`, not bare kicad-cli.** Without
  `--subst-models` KiCad drops every part whose footprint names a .wrl (89 of
  107 on one board), and it ignores a model's scale in the footprint. The
  command passes the flag, refuses a scaled model, and fails if any modelled
  part has no body in the STEP.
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
  this machine has one.
- **kicad-packages3D no longer holds generic QFN/DFN models** (checked
  2026-10-15 on master, dev, v5, v6 and tags 5.1.12-10.0.7): fetching the
  missing ones from KiCad does not work. EasyEDA (easyeda2kicad --3d) has
  them, with caveats: its STEP origin is not the footprint origin (USB-C
  and JST-PH needed rotate/offset), its generic QFN-16 3x3 is 0.76 mm tall
  where TI's RGT is 0.80-1.00, and its files are CRLF (git normalises them,
  so record hashes after commit). Verify bbox, seat, pad coverage and pin 1
  per model before trusting a board STEP (MRBP v3 pcb/scripts/check_models.py).
- **The fab picks the panel, so read it off the working Gerbers.** NextPCB
  panelised diptynch main (2026-10-17) 1-up with 5 mm rails V-cut onto both
  long edges and the short edges routed free. Side switches on a long edge
  (EVQP7, knob 3.55 mm from the back of a 2.9 mm body) stood 0.10 mm over
  the V-cut while their pads were 0.75 mm in: FAB-PANEL measures pads only,
  and is off without `[board.panel]`. Before approving,
  find which edges carry rails and measure courtyards and bodies, not pads,
  to them.
- **Nothing checks where a card or plug goes.** diptynch main was ordered
  with an 0603 in front of its microSD socket. The card rides about
  0.62 mm above the board over the tail row, so the part blocked it, and
  DRC, courtyards and every gate passed. Give each socket a footprint rule
  area for its mating path that refuses footprints; DRC then enforces it.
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
  polarity dot opposite the board's silk dot. For inductors, diodes, LEDs
  and electrolytics, check which pad EasyEDA marks, not just the fit
  (2026-10-19).

## FPC tails and their connectors

- **Place an FPC connector from the tail's length, not from where it fits.**
  A tail folded back under its display has a fixed length, so the
  connector's distance from the fold sets how far the loop sticks out:
  (tail - pi x bend radius - connector depth) / 2. A rough placement put a
  memory LCD's connector 4.75 mm inside the display edge against a 13.63 mm
  tail (Sharp LD-29205C Fig. 14-1), pushing a 3.7 mm loop over a row of
  1206 capacitors (Diptynch, 2026-10-06). On that drawing the side
  view's "4.5" is the stiffener length, not the tail: read every tail
  dimension off a high-resolution render, and to scale against a known width.

- **Every gate passing says nothing about whether an FPC reaches its
  connector.** A board passed the fab gate with four panel FPC connectors
  13 mm short of where their tails end, one 1.4 mm off its tail's centre
  line, and no path for the fold through the board (Diptynch, 2026-09-27).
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
- **Draw the stiffener in the contact-end footprint**, filled, on a user
  layer. It belongs with the connector's spec (FH34: 2.5 mm from the tip),
  and JLCPCB reads it as filled polygons on a gerber layer of its own.
- **Size the stiffener from the stack under the contacts, not the finished
  thickness.** JLCPCB's 0.11 mm single-layer flex includes 0.05 mm of
  coverlay, which is cut away over the gold fingers, so the contacts stand
  on 0.06 mm. "0.11 + 0.20 stiffener = 0.31" was really 0.26, under an
  FH34SRJ's 0.27 minimum (Diptynch, 2026-10-06). JLCPCB's own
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
  too little for the cell's plug and leads (Diptynch,
  2026-11-04). Model each mated plug as its own solid: its mated height and
  its reach from the receptacle's axis, every way it can turn (U.FL with
  1.13 mm cable: 2.5 mm max and 4 mm, Hirose U.FL catalogue p2). Then
  route each cable to where it goes, with its length budget: a cable's
  datasheet length runs from connector to the far part's edge, and its exit
  point along that edge may not be dimensioned at all (Kyocera AVX W3).
