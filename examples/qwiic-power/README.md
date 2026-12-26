# qwiic-power: one board, from an idea to a fab package

A worked example: one small, real board, from a paragraph of intent to
a JLCPCB fab package, made with `kforge` commands and an agent. Every
command shows the output it really gave. Everything in this folder is
what those commands left behind, so you can run them yourself and
compare. A test in kicad-forge rebuilds this board from its circuit on
every change, so what you read here stays true.

To build it yourself with an agent, and then break it on purpose, follow
the [tutorial](tutorial.md).

![The routed board: USB-C on the left, the regulator in the middle, a Qwiic connector top and bottom](board.png)

**The idea:** power a chain of Qwiic sensor boards from a USB-C cable.

You need KiCad 10, uv and mise; [Installing the
toolchain](../../docs/install.md) has the steps.
`mise install && mise run setup` fetches Java and a pinned Freerouting,
then runs `kforge doctor`.

## 0. Start the repo

```sh
kforge new qwiic-power && cd qwiic-power
```

That writes a complete starter board (a power LED) that already passes
every gate. The rest of this page turns it into the real one, a file at
a time. At any point, `kforge next` says where the board is.

## 1. The brief

Tell the agent what you want, in a sentence or two. It writes the brief
into [`decisions.md`](decisions.md), asks what it cannot know, and
records each choice after that as a numbered row with its reason:

> Power a chain of Qwiic sensor boards from a USB-C cable. 3.3 V out, I2C
> passed through, a light to show it is on. Small, cheap, ten of them
> from JLCPCB.

```console
$ kforge decisions lint decisions.md
clean: 12 decisions numbered sequentially
```

The check is on the form. You read the brief: it is the one stage where
only you know whether it is right.

## 2. Parts, from their datasheets

The agent picks each part against the brief and checks it can be bought:

```console
$ kforge source search C404027
LCSC       library     stock      @100  brand              MPN            description
C404027    extended   56,613   $0.0960  Texas Instruments  TLV75533PDBVR  ... 3.3V ... 5.5V
```

Two things made the regulator an easy choice, and both are facts kforge
already holds. `kforge facts show rotations` lists C404027, so its
placement angle at JLCPCB is measured, not guessed. And
`kforge/facts/parts/TI__TLV75533PDBVR.toml` states what its datasheet
requires around it, each rule with the page it comes from:

```toml
source = "TI TLV755P datasheet SBVS320D (November 2017, revised September 2024)"

[[require]]
pins = ["5"]
cap = { min_uf = 1.0, to = "2" }
why = "a capacitor of 1 uF or larger is required from OUT to ground: Table 4-1 p3, C_OUT in section 5.3 p4"
```

For a part with no such fact, the agent writes one into
`kforge.facts/parts/` while the datasheet is open. Reading the datasheet
also changed the brief: decision 7 rates the board at 150 mA, not the
regulator's 500 mA, because of what 5 V in and 3.3 V out does to a
SOT-23-5. No gate would have found that. The datasheet did.

## 3. What connects to what

Before any circuit is written, [`golden.yaml`](golden.yaml) states the
connections, from the datasheets' pin tables and the decisions:

```yaml
VBUS:  [J1:A4, J1:A9, J1:B4, J1:B9, U1:1, U1:3, C1:1]
3V3:   [U1:5, C2:1, J2:2, J3:2, R3:1]
```

It is written from the datasheets and never copied from the circuit.
That is its whole value: the circuit and this file can only agree by
both being right.

## 4. The circuit, in SKiDL

[`circuits/board.py`](circuits/board.py) is the design. It is ordinary
Python: parts with their values, footprints and LCSC numbers, wired to
named nets, ending in `generate_netlist()`.

```console
$ mise run capture
wrote qwiic-power.kicad_sch
PASS  kicad-cli's netlist of the drawing matches the input
```

kforge ran the circuit, drew a readable schematic from its netlist, then
had KiCad export that drawing's netlist and compared the two. Open
`qwiic-power.kicad_sch` in KiCad and read it.

```console
$ kforge gate --stage sch
PASS  SCH-SUBUNIT   7 lib symbols, 12 instances
PASS  SCH-NETCHECK  15 nets, 44 nodes, 0 required nets present, 7 declared no-connects skipped, 0 awaiting capture
PASS  SCH-GOLDEN    board qwiic-power: no issues
PASS  SCH-ERC       0 ERC violations, 0 refused, 0 tolerated
PASS  SCH-DATASHEET 1 part(s) to check, 1 against a fact, 4 rule(s)
  NA  SCH-PARITY    needs both schematic and pcb
  NA  SYM-KLC       no project-local symbol libraries
not applied (2): SCH-PARITY, SYM-KLC
SHIPPABLE
```

SCH-GOLDEN says the circuit is the one `golden.yaml` describes.
SCH-DATASHEET says the regulator has what its datasheet asks for. Take
C2 out of the circuit and it says this instead:

```text
FAIL  SCH-DATASHEET 1 part(s) to check, 1 against a fact, 4 rule(s)
        [U1:5:cap] U1 pin 5 needs a capacitor of its own, at least 1 uF, to the
        net of pin 2. 1 such request(s) here and 0 capacitor(s) between 3V3 and
        GND (none): a capacitor of 1 uF or larger is required from OUT to
        ground: Table 4-1 p3, C_OUT in section 5.3 p4 (TI TLV755P datasheet ...)
```

## 5. The board

Two files are yours to give: the outline, and where the parts that have
a reason to be somewhere go.

- [`outline.dxf`](outline.dxf): a 24 x 18 mm rectangle, drawn in any CAD
  tool, with its lines on a layer called `OUTLINE`.
- [`place.toml`](place.toml): the three connectors, the regulator and
  three fiducials. The USB-C position comes from its drawing: the board
  edge is 5.79 mm from the rear shell slots. KiCad ships no 3D model
  for this USB-C receptacle, so in a 3D render J1 shows only its pads.

```console
$ mise run board
added      13  C1 C2 D1 FID1 FID2 FID3 J1 J2 J3 R1 R2 R3 U1
placed      7  FID1 FID2 FID3 J1 J2 J3 U1
packed 6 part(s) beside their pins -> pack.toml
placed     13  C1 C2 D1 FID1 FID2 FID3 J1 J2 J3 R1 R2 R3 U1
wrote qwiic-power.kicad_pcb
created a stackup -> qwiic-power.kicad_pcb: finish HASL, F.Cu 0.035 mm, B.Cu 0.035 mm, board 1.6 mm (read back by kicad-cli)
```

That one task is four commands (see [`mise.toml`](mise.toml)): build the
board from the schematic with the seven placed parts, have
`kforge board place` pack the six passives beside the pins they serve,
build again with both placement files, and declare the stackup the order
will name.

## 6. Routing

```console
$ mise run route
routed: 81 tracks, 2 vias -> qwiic-power.kicad_pcb
widened 37 track(s) -> qwiic-power.kicad_pcb
widened 10 track(s) -> qwiic-power.kicad_pcb
widened 9 track(s) -> qwiic-power.kicad_pcb
placed 10 label(s) -> qwiic-power.kicad_pcb
  to Fab, no clear spot: FID2 FID3 R3
```

Freerouting routes the board. It necks tracks down to reach fine pads,
so `kforge board widen` then takes GND, VBUS and 3V3 as wide as they fit,
up to 0.4 mm, and `kforge board labels` moves each reference label clear
of pads, other labels and the edge.

The first layout gate after this refused the board, as it should:

```text
FAIL  PCB-SILK      silk_edge_clearance 2
        [silk_edge_clearance:J1:8a23cd86] Silkscreen clipped by board edge at (20, 20) (x2)
...
FAIL  FAB-PANEL     13 courtyard(s) checked against 4 Edge.Cuts primitive(s); no edge keepout is declared in kforge.toml ([board.panel] edge_keepout_mm = ...)
        [overhang:J1] J1's courtyard stands 1.49mm past the board edge. An overhang that is meant (a connector's mouth over the edge) is recorded with --accept
...
2 gate(s) failed: PCB-SILK, FAB-PANEL
fix each finding, or record why it stands: kforge gate --stage layout --accept GATE=KEY --because "why"
NOT SHIPPABLE
```

Both findings are the USB-C receptacle. Its mouth stands over the edge,
which is what its drawing asks for, and its drawn outline goes with it.
That is intended, so each finding is accepted, by its key, with the
reason, in a file that is committed with the board:

```console
$ kforge gate --stage layout --accept "PCB-SILK=silk_edge_clearance:J1:8a23cd86" \
    --because "the USB-C receptacle overhangs the left edge by design, so its drawn outline is cut off there; nothing is printed off the board"
$ kforge gate --stage layout --accept "FAB-PANEL=overhang:J1" \
    --because "the USB-C receptacle's mouth stands over the left edge by design, as its drawing asks; the board is not V-cut on that edge"
...
PASS  PCB-SILK      silk_edge_clearance 2
        accepted overrides: silk_edge_clearance:J1:8a23cd86 (x2)
PASS  PCB-DRC       0 short/clearance/via/width violation(s), 0 unconnected item(s)
PASS  PCB-PARITY    0 schematic-parity mismatch(es)
PASS  FAB-DFM       JLCPCB standard: 12 limit(s) checked (3 measured from the board, the rest from its design rules), 3 open question(s) not checked (verified 2026-08-19)
PASS  FAB-PANEL     13 courtyard(s) checked against 4 Edge.Cuts primitive(s); no edge keepout is declared in kforge.toml ([board.panel] edge_keepout_mm = ...)
        accepted overrides: overhang:J1
not applied (5): PCB-PLANE, PCB-VIAPAD, PCB-ZONEFILL, FP-KLC, FAB-FLEX
SHIPPABLE
```

You can always ship, but never quietly:
[`kforge.overrides.toml`](kforge.overrides.toml) now says who accepted
what, when and why. Open the board in KiCad here and look at it. Power
loops and anything tight are yours to judge.

## 7. The fab package

```console
$ mise run fab
wrote JLCPCB package fab: gerbers.zip (F.Cu, B.Cu, F.Paste, B.Paste, F.Silkscreen, B.Silkscreen, F.Mask, B.Mask, Edge.Cuts and drill qwiic-power-PTH.drl), bom.csv (7 lines), cpl.csv (10 parts)
...
PASS  FAB-FIDUCIAL  front: 10 SMD part(s), 3 fiducial(s)
PASS  FAB-ROT       10 placed in-BOM parts checked
PASS  FAB-STACKUP   copper finish: 'HASL', 2 layer(s), 1.6mm thick
PASS  FAB-GOLDEN    board qwiic-power: no issues
PASS  SRC-LIVE      7 parts checked live at 2026-12-06 19:38 UTC, 0 with no LCSC number
not applied (7): PCB-PLANE, PCB-VIAPAD, PCB-ZONEFILL, FP-KLC, FAB-FLEX, FAB-LAYERS, FAB-LAND
SHIPPABLE
```

[`fab/`](fab) holds the three files JLCPCB asks for, and
`kforge.package.json`, which records the board they were written from.
FAB-PACKAGE uses it to refuse a package the board has moved on from.
The placement file carries each part's measured rotation, which is why
J1 reads 270 and U1 180 there where KiCad has them at other angles:

```csv
Designator,Mid X,Mid Y,Layer,Rotation
J1,24.2310,-29.0000,Top,270
U1,32.5330,-29.0000,Top,180
```

SRC-LIVE checked stock at the moment of the gate. Run the fab gate again
on the day you order. Placing the order is yours.

## What was whose

| | You | The agent | kforge |
| --- | --- | --- | --- |
| Brief | Said what it is for; read the brief | Wrote it; recorded 12 decisions | Checked the log's form |
| Parts | Approved them | Chose them from datasheets | Stock, price, rotation and datasheet facts |
| Connections | | Wrote `golden.yaml` from the pin tables | Checked the circuit against it |
| Circuit | Read the drawn schematic | Wrote the SKiDL | Ran it, drew it, proved the drawing, checked the datasheet rules |
| Board | Drew the outline | Placed seven parts | Built the board, packed six passives, set the stackup |
| Routing | Looked at the result | Accepted two findings, each with its reason | Routed, widened, labelled, ran KiCad's DRC |
| Fab | Places the order | | Wrote the package; checked rotations, stackup and live stock |
