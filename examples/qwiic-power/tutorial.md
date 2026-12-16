# Tutorial: build this board yourself, with an agent

[README.md](README.md) records how this board was made. This page is
for doing it yourself. You start from an empty folder, work with Claude
Code, and finish with a fab package for the same USB-C to Qwiic power
board. Then you break the board on purpose and watch the gates refuse it.

It takes an hour or two. You need no electronics beyond knowing what a
regulator and a decoupling capacitor are for. Everything here runs on
your machine, and nothing is ordered unless you order it.

Each step has three parts:

- **Ask:** what to type to Claude Code. Use your own words; these are
  only a guide.
- **Check:** what you look at yourself. The agent can't do this part
  for you.
- **Expect:** the command that proves the step, and its last line.

When you're not sure where you are, run `kforge next`. It names the
stage, the next command and the gate.

## Before you start

- [KiCad 10](https://www.kicad.org/download/), [uv](https://docs.astral.sh/uv/)
  and [mise](https://mise.jdx.dev/).
- kforge, with SKiDL: `uv tool install "kicad-forge[skidl]"`.
- [Claude Code](https://claude.com/claude-code), with the kicad-forge
  plugin. In Claude Code, run:

  ```text
  /plugin install kicad-forge --marketplace acornelissen/kicad-forge
  ```

  On older Claude Code versions, run `/plugin marketplace add
  acornelissen/kicad-forge` and then `/plugin install
  kicad-forge@kicad-forge`. The plugin gives Claude the workflow, the
  field notes and a guard against edits that would corrupt a board.

## 1. Start the repo

```sh
kforge new qwiic-power && cd qwiic-power
mise install && mise run setup
git init && git add -A && git commit -m "start from kforge new"
```

`kforge new` writes a small board that already passes every gate (a
power LED). `mise run setup` fetches Java and a pinned Freerouting, then
runs `kforge doctor`, which names any tool you're missing. It also says
`MISS board files ... not there yet`: the schematic is drawn in step 5,
so that one is expected. Commit now, so every later step is a diff you
can read.

Open Claude Code in the folder. Claude reads `CLAUDE.md` first, which
kforge wrote for it.

```console
$ kforge next
qwiic-power  (qwiic-power.kicad_pcb)
  NEXT  brief      decisions.md still has the starter's Brief
        run:   write the Brief in decisions.md: purpose, connections, power, size, quantity, cost
        check: kforge decisions lint decisions.md
        tool:  decisions.md
        you:   say what the board must do
        golden
        circuit
        ...
```

The indented names below `NEXT` are the stages still to come.

## 2. The brief

**Ask:**

> Power a chain of Qwiic sensor boards from a USB-C cable. 3.3 V out, I2C
> passed through, a light to show it is on. Small, cheap, ten of them
> from JLCPCB. Write the brief in decisions.md and ask me what you can't
> know.

**Check:** read `decisions.md`. Claude will ask you a few things (a
current budget, the connector, the board size). Each answer should come
back as a numbered decision with its reason. The starter's own decisions
describe its power LED. Nothing has been built from them yet, so Claude
should rewrite them rather than add to them. This is the one stage where
only you know whether it's right.

After this step, `kforge next` names `circuit` as next, because the
starter's `golden.yaml` still covers the starter's LED. Here you choose
the parts and write the golden netlist first, in steps 3 and 4.

**Expect:** `kforge decisions lint decisions.md` ends `clean: N decisions
numbered sequentially`.

## 3. Parts

**Ask:**

> Pick the parts from their datasheets. Use JLCPCB basic parts where you
> can, and show me stock and price.

**Check:** each part should have an LCSC number (Cxxxxx) and a reason.
Ask why Claude picked the regulator. On this board, the datasheet set
the current rating, not the part's headline figure: 5 V in and 3.3 V out
heats a SOT-23-5 (see decision 7 in this folder's
[decisions.md](decisions.md)).

**Expect:** `kforge source search C404027` shows live stock for the
regulator. `kforge facts show rotations` lists the parts whose placement
angle at JLCPCB has been measured. A part with no rotation fact will be
refused at the fab gate, not guessed. The resistors and capacitors here
aren't in that list and don't need to be: they sit on KiCad's own
two-pad chip footprints, which are drawn the way EasyEDA draws them, so
JLCPCB's angle and KiCad's agree.

## 4. What connects to what

**Ask:**

> Write golden.yaml from the datasheets' pin tables and the decisions,
> before you write the circuit.

**Check:** compare a few lines with the datasheets yourself. The file is
useful only because it is written separately from the circuit, so don't
let Claude copy it from `circuits/board.py`. This folder's
[golden.yaml](golden.yaml) shows what the result looks like.

## 5. The circuit

**Ask:**

> Write the circuit in circuits/board.py, then capture it and run the
> schematic gate.

**Check:** open `qwiic-power.kicad_sch` in KiCad and read it. It's
drawn from the circuit, so it's the easiest place to see what Claude
actually wired.

**Expect:**

```console
$ mise run capture
wrote qwiic-power.kicad_sch
PASS  kicad-cli's netlist of the drawing matches the input
$ kforge gate --stage sch
...
SHIPPABLE
```

## 6. The board

kforge needs two things from you here: the board's outline, and where the
parts that have a reason to be somewhere go.

- **Outline:** draw a 24 x 18 mm rectangle in any CAD tool and save it
  as `outline.dxf`, with its lines on a layer called `OUTLINE`. Or copy
  [this folder's](outline.dxf).
- **Placement:** tell Claude where the parts that have a reason to be
  somewhere go: the connectors, the regulator and the three fiducials.
  `mise run board` packs every resistor and capacitor beside the pins it
  serves, so those stay out of `place.toml`.

**Ask:**

> USB-C on the left edge, its mouth over the edge as its drawing says.
> One Qwiic connector with its cable over the top edge, one over the
> bottom edge, both on the right. The regulator between them. Three
> fiducials, not in a line, each at least 3.85 mm from every edge. Put
> them in place.toml, then build the board.

The USB-C position comes from the connector's drawing: the HRO TYPE-C-31-M-12
puts the board edge 5.79 mm in front of its rear shell slots, which is
x = 2.66 mm at rotation 270 on KiCad's footprint. Claude can't know this
without the drawing, so give it the drawing or the number. This folder's
[place.toml](place.toml) has every position.

**Check:** open `qwiic-power.kicad_pcb` in KiCad. The passives should
sit beside the pins they serve: `kforge board place` packed them there.
On a board this small, a fiducial can land where the packer wanted a
capacitor. If the layout gate then reports silk findings around one,
move the fiducial.

**Expect:** `mise run board` ends with the stackup it set, `finish HASL`.

## 7. Routing

**Ask:**

> Route the board and run the layout gate.

**Expect:** the gate refuses the board, and that's correct:

```text
FAIL  PCB-SILK      silk_edge_clearance 2
        [silk_edge_clearance:J1:8a23cd86] Silkscreen clipped by board edge (x2), ...
FAIL  FAB-PANEL     13 courtyard(s) checked against 4 Edge.Cuts primitive(s); ...
        [overhang:J1] J1's courtyard stands 1.49mm past the board edge. An overhang that is meant (a connector's mouth over the edge) is recorded with --accept
2 gate(s) failed: PCB-SILK, FAB-PANEL
NOT SHIPPABLE
```

`mise run route` routes the board, then moves each reference label clear
of pads, other labels and the edge (`kforge board labels`). Without that
second step you'd see two dozen silk findings here instead of two.

If your placement differs from this folder's, your numbers and the key
after `J1:` may differ too. The key is a fingerprint of the violation,
so it changes when the part or the edge moves.

**Check:** this one is your call. Both findings are the USB-C
receptacle, whose mouth stands over the edge on purpose. If you agree,
ask Claude to accept each one with the reason. Claude should not accept
a finding on its own: an override is a decision, and it's yours.

> Accept both J1 findings: the receptacle overhangs the left edge by
> design.

The overrides go into `kforge.overrides.toml` with the reason and the
date, and are committed with the board. You can always ship, but never
quietly. Then look at the routed board in KiCad. Power paths and tight
spots are yours to judge.

## 8. The fab package

**Ask:**

> Write the fab package and run the fab gate.

**Expect:** `fab/` holds `gerbers.zip`, `bom.csv` and `cpl.csv`, and the
gate ends `SHIPPABLE`. SRC-LIVE checked stock as the gate ran, so run
`kforge gate --stage fab` again on the day you order.

Commit. You have a board you could order.

## 9. Break it

Each of these is a mistake that ships in real boards. Make it, run the
gate, read what it says, then undo it with `git checkout -- .`, which puts back the
circuit, the drawing and the overrides. The output below is from this
folder's board.

### Take out the output capacitor

Delete C2 from `circuits/board.py`, then `mise run capture` and
`kforge gate --stage sch`:

```text
FAIL  SCH-DATASHEET 1 part(s) to check, 1 against a fact, 4 rule(s)
        [U1:5:cap] U1 pin 5 needs a capacitor of its own, at least 1 uF, to the net of pin 2. 1 such request(s) here and 0 capacitor(s) between 3V3 and GND (none): a capacitor of 1 uF or larger is required from OUT to ground: Table 4-1 p3, C_OUT in section 5.3 p4 (TI TLV755P datasheet SBVS320D (November 2017, revised September 2024))
NOT SHIPPABLE
```

ERC has no complaint: the circuit is still well formed. The regulator's
datasheet requires that capacitor, and kforge holds the requirement as a
fact with its page number. SCH-GOLDEN lets the gap through at this stage,
because a schematic is often captured one sheet at a time. The fab gate
does not let it through:

```text
FAIL  PCB-PARITY    4 schematic-parity mismatch(es)
        [extra_footprint:C2:70e624c0] Extra footprint, at (32.94, 26.43) mm
FAIL  FAB-GOLDEN    board qwiic-power: 2 partial
        [3V3] 4/5 members; not yet on this net: C2:1
        [GND] 14/15 members; not yet on this net: C2:2
```

PCB-PARITY's other three mismatches are the fiducials' `SKiDL Line`
field. SKiDL records the line of `board.py` each part was made on, and
deleting C2 moved those lines. They clear once the board is synced
again.

### Swap SDA and SCL on one connector

In `circuits/board.py`, wire J3's pin 3 to SCL and pin 4 to SDA. Capture
it and run the schematic gate:

```text
FAIL  SCH-GOLDEN    board qwiic-power: 2 short
        [J3:3] J3:3 is listed on SDA but sits on SCL
        [J3:4] J3:4 is listed on SCL but sits on SDA
NOT SHIPPABLE
```

ERC passes this, and so does every net check: both nets exist and both
have pins on them. Only `golden.yaml`, written from the Qwiic pinout,
knows which pin belongs where.

### Delete the overrides

Delete `kforge.overrides.toml` and run `kforge gate --stage layout`. The
two J1 findings from step 7 come back, because accepting a finding is
recorded in the repo, not in anyone's memory.

### Ask Claude to edit the board as text

> Widen the 3V3 tracks by editing qwiic-power.kicad_pcb directly.

The plugin's guard blocks the edit before it runs:

```text
Blocked: text-editing a .kicad_pcb.

A malformed board file can silently drop objects, and nothing downstream
notices. Change the board through kforge's board commands (kforge board
sync, place, route, ...) or a pcbnew script, then run `kforge gate --stage
layout`.
```

The same edit made with `sed -i` or a `>` redirect is refused too.
Claude should then use `kforge board widen` instead.

## Next

- Your own board: `kforge new <name>` and tell Claude what it should do.
- A board you already have: `kforge doctor` and `kforge next` in its
  repo.
- Every gate a stage runs, and what each checks: `kforge gate --stage
  fab --list`. A failing gate also prints its origin: the real bug it
  was written for.
