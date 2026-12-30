<p align="center">
  <img src="https://raw.githubusercontent.com/acornelissen/kicad-forge/main/docs/banner.png" alt="kicad-forge: KiCad boards from an idea to a fab package, driven by a coding agent, checked by gates" width="100%">
</p>

# kicad-forge

kicad-forge takes a KiCad board from an idea to a fab package. An AI
coding agent does the work; kforge checks it.

kicad-forge is a command-line toolkit (`kforge`) and an agent skill for
[KiCad](https://www.kicad.org/). You and an agent such as Claude Code
describe the circuit in SKiDL. kforge draws the schematic, builds and
routes the board, and writes a fab package for JLCPCB, PCBWay or NextPCB.
After each stage a gate refuses any board with a mistake it knows about.
Every check exists because a real bug shipped, or nearly did.

You can also use it without an agent, on a board you drew in KiCad.

**See it done:** [one board, from an idea to a fab package](https://github.com/acornelissen/kicad-forge/blob/main/examples/qwiic-power/README.md),
with every command and the output it gave. Then [build it yourself](https://github.com/acornelissen/kicad-forge/blob/main/examples/qwiic-power/tutorial.md)
with Claude Code, and break it to watch the gates refuse it.

<p align="center">
  <img src="https://raw.githubusercontent.com/acornelissen/kicad-forge/main/docs/example-board.png" alt="KiCad 3D render of the worked example: a small green board with a USB-C footprint on the left, a SOT-23-5 regulator and two capacitors in the middle, and two Qwiic connectors on the right" width="560">
</p>
<p align="center"><sub>The worked example, built from <a href="https://github.com/acornelissen/kicad-forge/blob/main/examples/qwiic-power/circuits/board.py">a SKiDL circuit</a> and passed by every gate.</sub></p>

## What it is

- **A CLI.** Every `kforge` command is headless and scriptable. It reads
  and writes ordinary KiCad 10 files, so you can open the board in KiCad
  at any point and carry on by hand.
- **Gates.** Checks for the schematic, the layout and the fab package.
  Each returns pass, fail or n/a with evidence. For example, FAB-ROT
  refuses a board with a part whose placement rotation nobody measured.
- **Facts.** Measured properties of real parts, such as the rotation a
  fab house's pick-and-place needs or what a datasheet requires around a
  part. Each is keyed by what it is about (manufacturer and MPN for a
  datasheet fact, LCSC number for a rotation) and records how it was
  measured. See [Facts](https://github.com/acornelissen/kicad-forge/blob/main/docs/facts.md).
- **An agent skill.** The workflow, every command, and field notes from
  real boards, packaged as a Claude Code plugin. Any agent that can run
  a shell and read Markdown can use it.

It is not a KiCad plugin and has no GUI. It does not route boards
itself: it drives [Freerouting](https://github.com/freerouting/freerouting).
It has no new hardware language: it reads [SKiDL](https://github.com/devbisme/skidl)
and KiCad netlists. Nothing is hosted. Everything runs on your machine.

## How it works

kforge is half of a pair. The agent writes and decides; kforge does the
KiCad work and checks the result; you set the direction and approve.

<p align="center">
  <img src="https://raw.githubusercontent.com/acornelissen/kicad-forge/main/docs/pipeline.png" alt="The pipeline: Idea, Parts, Schematic, Board, Routing and Fab, each with its kforge command. A schematic gate follows Schematic, a layout gate follows Routing and a fab gate follows Fab." width="100%">
</p>

| Stage | You | The agent |
| --- | --- | --- |
| Idea | Say what the board must do | Writes the brief and logs each decision |
| Parts | Approve the choices | Picks parts against the brief |
| Schematic | Review the drawing | Writes a golden netlist from the datasheets, then the SKiDL circuit |
| Board | Draw the outline as DXF | Places the anchor parts |
| Routing | Review power loops and tight escapes | Runs the routing steps and reads the findings |
| Fab | Place the order | |

You can enter at any stage and work without an agent. `kforge next` says
where each board is and what comes next. [The workflow](https://github.com/acornelissen/kicad-forge/blob/main/docs/workflow.md)
has every stage with its commands.

## Quick start

Needs KiCad 10 (KiCad 11 runs every board command but `board labels`, checked on 11.0.0-rc1 only), Python 3.13 and uv; see [Install](https://github.com/acornelissen/kicad-forge/blob/main/docs/install.md).
A new board, from nothing to a fab package you could order:

```sh
uv tool install "kicad-forge[skidl]"
kforge new blinky && cd blinky
mise install && mise run setup    # Java, a pinned Freerouting, then kforge doctor
mise run capture                  # SKiDL circuit -> drawn schematic
mise run board                    # schematic + outline + placements -> board
mise run route                    # Freerouting
mise run fab                      # gerbers, BOM, placement file, then the fab gate
```

`kforge new` writes a small working board, a power LED, with its circuit,
outline, placements, fab rules, decisions log and the notes an agent reads
first. Every stage runs and every gate passes before you change a line. Then tell your agent what the board should do; the
[worked example](https://github.com/acornelissen/kicad-forge/blob/main/examples/qwiic-power/README.md)
shows how.

On a board you already have:

```sh
uv tool install kicad-forge   # no [skidl]: checking only
cd my-board
kforge doctor                 # is this repo ready, and which tools are installed?
kforge next                   # where is each board, and what comes next?
kforge gate --stage layout    # check the board
```

Each gate prints one line. A failing gate names what to fix and why the
check exists: its `origin` line names the board where the bug was found.
This is the worked example with one design rule zeroed, shortened:

```text
FAIL  PCB-ARMED     18 rules and 62 severities checked; ...
        [min_connection] min_connection is missing or zero; DRC is disarmed
        origin: T45 passed DRC with min_connection = 0.0 and no vias on 3V3
PASS  PCB-CPL       13 part(s) checked
PASS  PCB-OUTLINE   13 parts checked against outline
  ...
  NA  PCB-PLANE     no plane_layers declared in kforge.toml
  ...
not applied (6): PCB-PLANE, PCB-AMPACITY, PCB-VIAPAD, PCB-ZONEFILL, FP-KLC, FAB-FLEX
1 gate(s) failed: PCB-ARMED
fix each finding, or record why it stands: kforge gate --stage layout --accept GATE=KEY --because "why"
NOT SHIPPABLE
```

- Exit 0 means shippable, 1 not shippable, 2 the command could not run.
- n/a means the check does not apply to this board. A gate that cannot
  look refuses; it never reports n/a.
- You can always ship, but never quietly. An override is per finding,
  needs a reason, and is committed with the board:
  `kforge gate --stage fab --accept FAB-LAND=R7 --because "measured against datasheet rev C, fig 8"`

[Gates](https://github.com/acornelissen/kicad-forge/blob/main/docs/gates.md) lists every gate and what each checks.

## Boards you can inspect

[dyad.ink](https://dyad.ink/) is a two-panel reader. Its public KiCad projects
show how a pair of boards share signals across a moving hinge.

| Hardware | Fabrication | Status |
| --- | --- | --- |
| [Rev A main and Half B](https://github.com/acornelissen/dyad.ink/tree/rev-a.2/hardware) | NextPCB | Assembled and running |
| [Rev A hinge](https://github.com/acornelissen/dyad.ink/tree/main/hardware/rev-a) | JLCPCB | 24 contacts, single-layer flex with stiffeners |
| [Rev B main, Half B and hinge](https://github.com/acornelissen/dyad.ink/tree/main/hardware/rev-b) | JLCPCB | Routed and quoted, awaiting hardware tests |
| MRBP v3 | JLCPCB | Assembled four-layer board with per-part rotation facts |

[Walk through the two revisions](https://github.com/acornelissen/kicad-forge/blob/main/docs/dyadink.md)
to see how the Rev A order went and what kforge missed before it, the contact
map, a layout check and the public regression tests.
The [order review](https://github.com/acornelissen/dyad.ink/blob/main/docs/rev-b-order.md)
explains what still needs supplier confirmation.

## Working with an agent

In Claude Code, add the marketplace and install the plugin:

```text
/plugin marketplace add acornelissen/kicad-forge
/plugin install kicad-forge@kicad-forge
```

Then open the board repo and ask for what you want: "run the fab gate
and fix what it finds", or "add a 3V3 regulator and re-route".

Other agents: point them at `skills/kicad-forge/SKILL.md`. `kforge next`,
`kforge gate` and `kforge doctor` take `--json`. kforge never calls a
model itself. [Agents](https://github.com/acornelissen/kicad-forge/blob/main/docs/agents.md)
covers the plugin's hook and `kforge harness sync`.

## CI

`.github/workflows/gate.yml` is a reusable workflow that runs a gate
stage on every pull request in a board repo:

```yaml
on: [pull_request]
jobs:
  fab:
    uses: acornelissen/kicad-forge/.github/workflows/gate.yml@v0.11.0
    with:
      stage: fab
      kforge-ref: v0.11.0
```

Pin both to the same release tag, so the gates a pull request runs are
the ones you chose and not whatever `main` holds that day. See the header
of `gate.yml` for its inputs.

## Documentation

- [Install](https://github.com/acornelissen/kicad-forge/blob/main/docs/install.md): the toolchain on each system, and what each tool does.
- [Workflow](https://github.com/acornelissen/kicad-forge/blob/main/docs/workflow.md): the pipeline stage by stage, with every command.
- [Gates](https://github.com/acornelissen/kicad-forge/blob/main/docs/gates.md): each gate, exit codes, n/a, and accepting a finding.
- [Facts](https://github.com/acornelissen/kicad-forge/blob/main/docs/facts.md): the facts store, part rules, and writing a fact.
- [Configuration](https://github.com/acornelissen/kicad-forge/blob/main/docs/configuration.md): `kforge.toml`, board names and per-net settings.
- [Agents](https://github.com/acornelissen/kicad-forge/blob/main/docs/agents.md): the Claude Code plugin, its hook, and other agents.
- [Worked example](https://github.com/acornelissen/kicad-forge/blob/main/examples/qwiic-power/README.md): one board from an idea to a fab package.
- [Contributing](https://github.com/acornelissen/kicad-forge/blob/main/CONTRIBUTING.md): working on kforge itself, and the rules for facts.

## Status

kforge is young and changes often. Schematic render, board build,
routing, gates and fab output are proven in hardware. The front of the
pipeline (brief, part selection, writing SKiDL) and placement of main
parts still lean on the agent and you; see [ROADMAP.md](https://github.com/acornelissen/kicad-forge/blob/main/ROADMAP.md).

## License

kicad-forge is free software under the
[GNU General Public License v3.0 or later](https://github.com/acornelissen/kicad-forge/blob/main/LICENSE).

Versions up to 0.2.16 were released under the MIT license, and those
releases stay MIT.

`kforge/board/stroke_font.py` holds glyphs from KiCad's newstroke font,
Copyright (C) 2010 Vladimir Uryvaev and The KiCad Developers, under the
GNU General Public License v2.0 or later.

To work on kforge itself, see [CONTRIBUTING.md](https://github.com/acornelissen/kicad-forge/blob/main/CONTRIBUTING.md).
