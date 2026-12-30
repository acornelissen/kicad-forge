# Field notes: parts, datasheets and footprints

Lessons from real board work. Where a gate or a command now covers one,
the note names it; the rest kforge does not enforce yet. Read
before sourcing a part, trusting a footprint or deriving a rotation.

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
- **JLCPCB's own record links the PDF.** `kforge source search <Cxxxxxx>
  --json` gives `dataManualFileAccessIdUrl`, a signed link good for about 30
  minutes, on the entry whose `componentCode` matches. It worked for 9 of
  10 parts on 2026-12-30 (the tenth had no link), among them ones whose
  LCSC, Nexperia or analog.com link gave curl HTML or nothing.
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
  A part fact says so with `held = { to = "GND" }`, and SCH-DATASHEET
  then fails an EN only a switch or connector reaches.

## Sourcing

- `kforge source search` covers catalogue, stock, and Basic vs Extended.
- JLCPCB and LCSC search pages are JS-rendered; WebFetch gets only the nav.
  `https://jlcpcb.com/partdetail/<Maker>-<Part>/<Cxxxx>` is server-rendered
  and fetchable for one known part.
- **A part JLCPCB can buy is not a part JLCPCB can fit.** Seiko's CPH3225A
  supercap (C6048128) was in JLCPCB's parts library but not its assembly
  catalogue. SRC-LIVE failed it, the finding was accepted because global
  sourcing would order it, and JLCPCB took the pre-order, then cancelled and
  refunded it: it could not assemble the part. The order waited and the
  board lost its clock backup (dyad.ink Rev B, 2026-12-29). Before accepting
  that finding, get JLCPCB to confirm it can assemble the part, and choose
  the fallback (another part, hand soldering, or leaving it off) while the
  layout can still change.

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
- **A 3D model's Y runs opposite to the footprint's.** KiCad draws the
  board with Y down and the model with Y up, so footprint y = -model y.
  Reading a model's bounding box straight onto the footprint mirrors it:
  a courtyard drawn round FH34SRJ-30S (C324727) from its STEP's
  y -1.55..2.25 came out round the tab side when the body reaches the
  contact side, y -2.25..1.55 (2026-12-11). Check on a part with a known
  side: KiCad's stock Hirose FH12-6S has its pads at y -1.85 and its
  model's contact feet at model y +0.2..+2.0. PCB-BODY now measures each
  body against its courtyard on the board; on dyad.ink main it found L5's
  courtyard 0.065 mm short of its body, and on MRBP J1 and J2 0.47 and
  0.98 mm short (2026-12-18).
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
- **A mid-mount part's notch is more than its width and depth.** SHOU HAN
  TYPE-C 16PFS 2JCB0.8-H7.45 (C3020051) prints 10.20 x 4.95 for its board
  notch, and draws four reliefs besides: a 0.65 half-round in each side for
  the shell's bumps (10.80 across, 0.40 into the board) and a 0.50 circle at
  each inner corner. A board with the plain rectangle passed every fab gate
  and earlier reviews, and the connector could not have seated. Put
  what reaches into the board in the part's 3D model, not only its envelope,
  and intersect that model with the board: that check fails on the old notch.
  A maker's PDF is often vector, so `pymupdf`'s `get_drawings()` gives
  undimensioned features to 0.001 mm once scaled on a printed dimension.
  Reliefs this small are under JLCPCB's 1.0 mm non-plated slot and need
  drilling: say so in the order remark (dyad.ink Rev B, 2026-12-29).
  Write the drawing's cut-out into the part's body fact (`cutout_frame`,
  `[[cutout]]`, docs/facts.md) and PCB-CUTOUT fails a board that leaves
  any of it uncut.
- **An EasyEDA 3D model can sit at the wrong height.** A mid-mount USB-C
  (SHOU HAN TYPE-C 16P CB0.8 073, C2906289) came out of `kforge board step`
  0.7 mm deeper than its drawing: 0.79 mm past the board's far face, which
  would have read as a clash with the panel behind it. The drawing has the
  3.16 mm housing flush with one face. Before a CAD fit check trusts a
  model, compare its height above and below the board with the drawing
  (dyad.ink, 2026-10-20). Since 2026-12-11 a body fact does this:
  `kforge board step` refuses a part whose body disagrees with
  its body fact (`kforge/facts/bodies/`). Its first run found three more on the
  same board: the TPS63802, BQ25180 and TPS610997 models sat 0.5 to 0.95 mm
  inside the board, tops level with its face. Their .wrl models were right,
  and the 3D viewer shows the .wrl, so raising the footprint's model offset
  would have lifted the viewer's parts off the board. Fix the .step itself:
  raise every CARTESIAN_POINT by the depth, except the origin of a placement
  the shape representation lists among its items, which OpenCascade (and
  so KiCad) applies to the whole shape. Moving that one too doubles the
  shift.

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
  footprint, so FAB-ROT refuses one measured elsewhere and a new footprint
  is measured again. The same goes for a project footprint named like a
  stock chip (`C_0603...`): only KiCad's own `Resistor_SMD`,
  `Capacitor_SMD` and `Inductor_SMD` chips are placed without a fact.
  (ICARUS, 2026-12-06.)
