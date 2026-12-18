<p align="center">
  <img src="https://raw.githubusercontent.com/acornelissen/kicad-forge/main/docs/banner.png" alt="kicad-forge: KiCad boards from an idea to a fab package, driven by a coding agent, checked by gates" width="100%">
</p>

# kicad-forge

From an idea to a board you can order, with an AI coding agent doing the
driving and kicad-forge keeping it honest.

kicad-forge is a command-line toolkit (`kforge`) and an agent skill for
[KiCad](https://www.kicad.org/). You and an agent such as Claude Code
describe a circuit in SKiDL; kforge draws the schematic, builds and
routes the board, and writes a fab package for JLCPCB, PCBWay or
NextPCB. At every stage a gate approves or refuses, and it refuses any
board with a mistake it knows about. Every check exists because a real
bug shipped, or nearly did.

**See it done:** [one board, from an idea to a fab package](examples/qwiic-power/README.md),
with every command and the output it gave. Then [build it yourself](examples/qwiic-power/tutorial.md)
with Claude Code, and break it to watch the gates refuse it.

<p align="center">
  <img src="https://raw.githubusercontent.com/acornelissen/kicad-forge/main/docs/example-board.png" alt="KiCad 3D render of the worked example: a small green board with a USB-C footprint on the left, a SOT-23-5 regulator and two capacitors in the middle, and two Qwiic connectors on the right" width="560">
</p>
<p align="center"><sub>The worked example, built, routed and passed by every gate with kforge
from <a href="examples/qwiic-power/circuits/board.py">a SKiDL circuit</a>.
KiCad ships no 3D model for its USB-C receptacle, so J1 shows only its pads.</sub></p>

## What it is

- **A CLI.** Every `kforge` command is headless and scriptable. It reads
  and writes ordinary KiCad 10 files, so you can open the board in KiCad
  at any point and carry on by hand.
- **Gates.** Checks for the schematic, the layout and the fab package.
  Each returns pass, fail or n/a with evidence.
- **Facts.** Measured properties of real parts, such as the rotation a
  fab house's pick-and-place needs, each with a record of how it was
  measured.
- **An agent skill.** The workflow, every command, and field notes from
  real boards, packaged as a Claude Code plugin. Any agent that can run
  a shell and read Markdown can use it.

It is not a KiCad plugin and has no GUI. It is not an autorouter (it
drives [Freerouting](https://github.com/freerouting/freerouting)) or a
new hardware description language (it reads
[SKiDL](https://github.com/devbisme/skidl) and KiCad netlists). Nothing
is hosted: it all runs on your machine.

**Names.** The project, package and plugin are `kicad-forge`. The
command is `kforge`. Files it keeps in your board repo start with
`kforge.`, and its environment variables with `KFORGE_`.

## Who does what

kforge is half of a pair. The agent writes and decides; kforge does the
KiCad work and checks the result; you set the direction and approve.

<p align="center">
  <img src="https://raw.githubusercontent.com/acornelissen/kicad-forge/main/docs/pipeline.png" alt="The pipeline: Idea, Parts, Schematic, Board, Routing and Fab, each with its kforge command. A schematic gate follows Schematic, a layout gate follows Routing and a fab gate follows Fab." width="100%">
</p>

| Stage | You | The agent | kforge |
| --- | --- | --- | --- |
| Idea | Say what the board must do | Writes the brief and records each decision | `kforge decisions lint` keeps the decision log in order |
| Parts | Approve the choices | Picks parts against the brief | `kforge source search` gives live stock and price; the facts store holds rotations and land patterns |
| Schematic | Review the drawing | States what must connect to what in a golden netlist, from the datasheets, then writes the circuit in SKiDL | `kforge sch render --circuit` runs the SKiDL circuit, draws a readable `.kicad_sch` from its netlist and proves it with a kicad-cli round trip. `kforge gate --stage sch` |
| Board | Draw the outline as DXF in any CAD tool | Places the anchor parts in a small TOML file | `kforge board sync` builds the `.kicad_pcb`: footprints, nets, outline, planes, keep-outs. `kforge board stackup` sets finish, copper and dielectrics. `kforge board rules` raises the design rules to the fab house's floor. `kforge board place` packs every passive beside the pins it serves |
| Routing | Review power loops and tight escapes | Runs the steps and reads the findings | `kforge board route` (Freerouting), then `fanout`, `stitch`, `fixvias`, `widen`, `clean`, all held to KiCad's DRC. `kforge gate --stage layout` |
| Fab | Place the order | | `kforge board fab` writes gerbers, BOM and placement file in the house's own format. `kforge gate --stage fab` |

The circuit is Python. This is the worked example's regulator, with
the LCSC number every later check keys on:

```python
# 3.3 V regulator (decisions 4 to 7). Pins as TLV755P Table 4-1, DBV.
u1 = part(
    "Regulator_Linear",
    "TLV75533PDBV",
    ref="U1",
    value="TLV75533PDBVR",
    lcsc="C404027",
    footprint="Package_TO_SOT_SMD:SOT-23-5",
)
c1 = capacitor("C1", "1uF", "C15849")
c2 = capacitor("C2", "1uF", "C15849")
vbus += u1["IN"], u1["EN"], c1[1]
v3v3 += u1["OUT"], c2[1]
gnd += u1["GND"], c1[2], c2[2]
```

You can enter at any stage and work without an agent. A board drawn by
hand in KiCad works with the gates, sourcing and fab output just the
same.

`kforge next` reads a repo and says where each board is on this ladder,
what it found, and the commands and gate for the next stage. It starts at
the brief: a repo from `kforge new` stays there until `decisions.md` says
what the board must do. It is how an agent, or you after a month away,
picks the work up again.

## Built on

kforge is glue and checks. The real work is done by tools that already
do it well, and kforge runs each one headless so an agent can drive it:

| Tool | What kforge uses it for |
| --- | --- |
| [KiCad](https://www.kicad.org/) 10 | The file formats, and everything that touches them. `kicad-cli` runs ERC and DRC, exports netlists, and plots gerbers, drill, position and STEP files. KiCad's Python (`pcbnew`) makes every board edit: footprints, nets, zones, tracks. SYM-KLC and FP-KLC check against the [KiCad Library Convention](https://klc.kicad.org/) |
| [SKiDL](https://github.com/devbisme/skidl) | The circuit, written as Python. SKiDL writes the netlist; kforge draws it as a schematic and builds the board from it. This is what lets an agent author a circuit as code and a person review it as a drawing |
| [Freerouting](https://github.com/freerouting/freerouting) | The autorouter behind `kforge board route`, run headless over Specctra DSN and SES files. kforge prepares the board for it (planes typed as power, locked fan-outs) and finishes what a router leaves (plane stitching, via fixes, power widths) |
| JLCPCB, LCSC and EasyEDA catalogues | Live stock and price for `kforge source search` and SRC-LIVE, and the EasyEDA footprints that `kforge facts verify-rotation` measures placement rotations against |
| [kicad-jlcpcb-tools](https://github.com/Bouni/kicad-jlcpcb-tools), NextPCB's KiCad plugin | The placement-file conventions kforge follows for each house, so its output matches what the house's own tooling writes |
| [resvg](https://pypi.org/project/resvg-py/) and [Pillow](https://python-pillow.org/) | Rasterising KiCad's plots for `kforge board diff` and PCB-ZONEFILL |
| [mise](https://mise.jdx.dev/) and [uv](https://docs.astral.sh/uv/) | Tool versions and tasks. `kforge harness sync` writes a mise task for every gate |

Some jobs kforge leaves to others on purpose:
[KiKit](https://github.com/yaqwsx/KiKit) panelizes (FAB-PANEL only
checks a board is ready for it), and
[easyeda2kicad](https://github.com/uPesy/easyeda2kicad.py) imports parts.
None of these tools is bundled; `kforge doctor` tells you which are
installed and what each missing one blocks.

## Quick start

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

`kforge new` writes a small, complete board (a power LED): the circuit in
SKiDL, an outline, placements, the fab house's design rules, a decisions
log and the notes an agent reads first. Every stage runs and every gate
passes before you have changed a line, so you start from something that
works. Then tell your agent what the board should really do. The
[worked example](examples/qwiic-power/README.md) does exactly that, start
to finish.

On a board you already have:

```sh
uv tool install kicad-forge
cd my-board
kforge doctor                 # is this repo ready, and which tools are installed?
kforge next                   # where is each board, and what comes next?
kforge gate --stage layout    # check the board
```

Each gate prints one line, and a failure names what to fix and why the
check exists (shortened here):

```text
FAIL  PCB-ARMED     14 rules and 38 severities checked
        [min_connection] min_connection is missing or zero; DRC is disarmed
        origin: T45 passed DRC with min_connection = 0.0 and no vias on 3V3
  NA  PCB-PLANE     no plane_layers declared in kforge.toml
PASS  PCB-OUTLINE   ...
not applied (1): PCB-PLANE
NOT SHIPPABLE
```

With an agent, install the plugin as well (see
[Working with an agent](#working-with-an-agent)), open the board repo in
Claude Code and ask for what you want: "run the fab gate and fix what it
finds", or "add a 3V3 regulator and re-route".

## Gates

A gate approves or refuses. There are no severity levels:

```sh
kforge gate --stage sch       # after schematic edits
kforge gate --stage layout    # after placement or routing
kforge gate --stage fab       # before ordering
```

Exit 0 means shippable. Exit 1 means not shippable, with each finding
listed by key (a reference, a net, a rule), a detail line that names
the fix and, where KiCad located it, its place on the board. Exit 2 means
the command could not run as asked: a missing file, a folder that is not
there. `kforge gate --stage layout --list` names the gates a stage runs
and what each checks, without running them.

"n/a" means a check does not apply to this board, and the gates it
covers are named again just above the verdict. It never means "could not
look": a gate whose tool will not run refuses, and a stage with nothing
to check gives no verdict at all.

| Stage | Gates |
| --- | --- |
| Schematic | SCH-DATASHEET, SCH-ERC, SCH-GOLDEN, SCH-NETCHECK, SCH-PARITY, SCH-SUBUNIT, SYM-KLC |
| Layout | PCB-AMPACITY, PCB-ARMED, PCB-BODY, PCB-CPL, PCB-DRC, PCB-DRC-OTHER, PCB-ESCAPE, PCB-LIB, PCB-MATING, PCB-OUTLINE, PCB-PARITY, PCB-PLACE, PCB-PLANE, PCB-SILK, PCB-VIAPAD, PCB-ZONEFILL, FP-KLC |
| Fab | FAB-DFM, FAB-ERC, FAB-FIDUCIAL, FAB-FLEX, FAB-GOLDEN, FAB-LAND, FAB-LAYERS, FAB-PACKAGE, FAB-PANEL, FAB-ROT, FAB-STACKUP |
| Any | SRC-LIVE (live stock and price at the fab house), HARNESS-SYNC |

You can always ship, but never quietly. An override is per finding,
needs a reason, and is committed with the board in
`kforge.overrides.toml`:

```sh
kforge gate --stage fab --accept FAB-LAND=R7 \
    --because "measured against datasheet rev C, fig 8"
```

## Facts and sourcing

Measured properties of parts, such as placement rotations and land
patterns, live in a facts store keyed by LCSC part number, each with a
record of how it was measured. A board repo can add its own facts in a
`kforge.facts/` folder. Volatile numbers (stock, price) are never
stored: SRC-LIVE fetches them at gate time.

```sh
kforge source search "4.7uF 50V X7R 1206"
kforge facts show rotations
```

A part fact writes down what a part's datasheet requires around it, as
rules kforge can check against the netlist: a capacitor of at least so
much from this pin to ground, a pull-up here, a pin that must not float.
Each rule cites the page it comes from. SCH-DATASHEET holds every board
that uses the part to them, and asks for a fact for any IC that has none.
This is the agent's part of the bargain made checkable: it reads the
datasheet once, and kforge checks every board from then on.

```toml
# kforge.facts/parts/C2860046.toml
lcsc = "C2860046"
mpn = "TPS7A0233PDQNR"
source = "TI TPS7A02 datasheet SBVS277C"
verified_on = "2026-12-06"

[[require]]
pins = ["OUT"]
cap = { min_uf = 1.0, to = "GND" }
why = "C_OUT is 1 uF minimum: section 6.3 p5"
```

A ceramic capacitor loses capacitance under DC bias: a 4.7 uF 0402 keeps
about 1.7 uF at 3.3 V. Where a datasheet states its minimum after
derating, the rule says so with `effective_uf`, and SCH-DATASHEET reads
each capacitor's DC-bias curve, a fact keyed by its LCSC number in
`bias/`, at the voltage the board declares for the net:

```toml
# kforge.facts/parts/C2860046.toml
cap = { min_uf = 1.0, effective_uf = 0.5, to = "GND" }

# kforge.toml
[nets.V3V3]
volts = 3.3
```

A capacitor with no curve, or on a net with no declared voltage, is a
finding only where the rule's verdict turns on it.

A mating fact in `mating/` says a card, cable or plug goes into a part,
from its datasheet. PCB-MATING then holds the part to a rule area that
keeps footprints out of its path, drawn in its footprint or on the board.
Parts on KiCad's own Connector_Card, Connector_USB and Connector_FFC-FPC
footprints need no fact, and a part across the board edge passes, since
its plug goes in from outside.

```toml
# kforge.facts/mating/C585350.toml
lcsc = "C585350"
mpn = "104031-0811"
what = "a microSD card"
source = "Molex sales drawing SD-104031-001, rev B2, sheet 1 of 2"
verified_on = "2026-12-17"
```

## Proven in hardware

Boards built with kforge so far went through fab and assembly with no DFM
queries, no rotation corrections and no hand rework, and worked first
time:

| Board | Fab house | Notes |
| --- | --- | --- |
| dyad.ink Rev A main and half-b | NextPCB | Assembled |
| dyad.ink Rev A hinge flex | JLCPCB | Single-layer flex with stiffeners |
| MRBP v3 | JLCPCB | 4-layer PCBA with per-part rotation facts |

## Install

```sh
uv tool install "kicad-forge[skidl]"
kforge doctor
```

kforge needs Python 3.13, [uv](https://docs.astral.sh/uv/) and KiCad 10.
Writing circuits as code adds SKiDL, which the `skidl` extra installs,
and autorouting adds Java 25 and Freerouting 2.4.1. On macOS and on a
stock Linux package kforge finds KiCad's tools and libraries by itself;
`kforge doctor` lists what it found and names what each missing piece
blocks. A board last saved by KiCad 9 is read too; an older one is
refused with its file version, so open and save it first.

[Installing the toolchain](docs/install.md) has the steps for each
system, the variable to set when something is in an unusual place, and
the pinned Freerouting download with its digest.

A board repo can also pin kforge in its own `pyproject.toml` and call
`uv run kforge`.

## Configuration

A board repo's `kforge.toml` names the fab house, the board files when
the repo has more than one, and per-board settings:

```toml
[board]
fab = "nextpcb"        # jlcpcb (default), pcbway, nextpcb, jlcpcb-flex, nextpcb-flex

[boards.hinge-flex]
fab = "nextpcb-flex"
layers = 1
```

`[nets.NAME]` gives a net's DC voltage, the highest it runs at, for the
part rules that ask for capacitance after DC bias, and the current it
carries, for PCB-AMPACITY. `[boards.<name>.nets]` adds to it for one
board, key by key.

```toml
[nets.VBAT]
volts = 4.2
amps = 2.0          # what it carries, steady
fault_amps = 3.0    # optional: what it must survive
source = "J1"       # the part the current comes from
rise_k = 10         # optional: the temperature rise allowed, K (default 10)
load = "U3"         # optional: the part the current goes to
```

PCB-AMPACITY sweeps circles out from the source's pads to the load's
nearest pad on the net, or without a load to the net's farthest pad, and
finds the narrowest copper on the way, every layer added up. It fails
when that copper carries less than `fault_amps`, or `amps` when no fault
figure is given. Name the load when a branch runs on past it to a small
part, such as a sense divider: past the load the sweep counts that branch
as if it carried the whole current.

A repo with one KiCad project per folder needs no `[board]` paths: each
board is found by its project.

A board is known by its project folder's path inside the repo, such as
`hinge-flex` or `rev-a/main`, or `.` at the root. That is the name in
`[boards.<name>]` and in a recorded override. A folder's bare name works
too while only one board in the repo has it.

## Working with an agent

`skills/kicad-forge/` is an agent skill: the workflow, every command, and
field notes of gotchas found on real boards. In Claude Code, install it
as a plugin:

```text
/plugin install kicad-forge --marketplace acornelissen/kicad-forge
```

On older Claude Code versions, run
`/plugin marketplace add acornelissen/kicad-forge` and then
`/plugin install kicad-forge@kicad-forge`.

The plugin also brings a hook that refuses three known mistakes before
the tool runs: text-editing a `.kicad_pcb`, exporting gerbers without
`--layers`, and changing a part's Value without its LCSC number. The hook
needs `python3` on PATH.

`kforge harness sync` writes a rules block into a board repo's
`CLAUDE.md` and mise tasks for every gate. HARNESS-SYNC fails when that
block falls behind the installed kforge.

For another agent, point it at `skills/kicad-forge/SKILL.md`. The skill
is plain Markdown and the CLI is the whole interface: `kforge next
--json` tells the agent where a board is, and every gate answers with an
exit code and findings it can act on. `kforge gate --json` and `kforge
doctor --json` give the same answers as one JSON document, so nothing has
to be scraped from text. kforge never calls a model itself.

## CI

`.github/workflows/gate.yml` is a reusable workflow that runs a gate
stage on every pull request in a board repo:

```yaml
on: [pull_request]
jobs:
  fab:
    uses: acornelissen/kicad-forge/.github/workflows/gate.yml@v0.4.0
    with:
      stage: fab
      kforge-ref: v0.4.0
```

Pin both to the same release tag, so the gates a pull request runs are
the ones you chose and not whatever `main` holds that day. See the header
of `gate.yml` for its inputs.

## Develop

```sh
mise install && uv sync
mise run test
mise run lint
```

Tests that need `kicad-cli` or the reference board checkouts skip when
those are missing.

## Status

kforge is young and changes often. Schematic render, board build,
routing, gates and fab output are proven in hardware. The front of the
pipeline (brief, part selection, writing SKiDL) and placement of main
parts still lean on the agent and you; see [ROADMAP.md](ROADMAP.md).

The command was called `forge` until 0.1. That name is gone: a repo
that still has `forge.toml`, `forge.facts/` or `forge.overrides.toml` is
told the `git mv` that renames it.

## License

kicad-forge is free for noncommercial use under the
[PolyForm Noncommercial License 1.0.0](LICENSE): personal and hobby
projects, study, research, and use by charities, schools, public research
and government bodies.

Any commercial use needs a commercial license. That includes designing a
board you or your employer will sell, and using kforge in a business. To ask
for one, [open an issue](https://github.com/acornelissen/kicad-forge/issues/new)
titled "Commercial license".

Versions up to 0.2.16 were released under the MIT license, and those
releases stay MIT.
