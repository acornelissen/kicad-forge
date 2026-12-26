# Configuration

What kforge reads from a board repo: the files it keeps there and the
settings in `kforge.toml`. For an overview, see the
[README](../README.md).

## Files kforge keeps in your repo

The project, package and plugin are `kicad-forge`. The command is
`kforge`. The files it keeps in a board repo start with `kforge.`:

| File | Holds |
| --- | --- |
| `kforge.toml` | The repo's settings: this page. |
| `kforge.overrides.toml` | Accepted findings, each with its reason and date. See [Gates](gates.md#accepting-a-finding). |
| `kforge.facts/` | The repo's own facts about parts. See [Facts](facts.md). |

Its environment variables start with `KFORGE_`. They say where the tools
are; see [Install](install.md).

Before it was `kforge`, the command was `forge`, and its files were
`forge.toml`, `forge.overrides.toml` and `forge.facts/`. kforge no longer
reads those names. A repo that still has one is refused, with the
`git mv` that renames it.

## `[board]` and `[boards.<name>]`

`kforge.toml` names the fab house, the board files when the repo has more
than one, and settings for each board:

```toml
[board]
fab = "nextpcb"        # jlcpcb, pcbway, nextpcb, jlcpcb-flex, nextpcb-flex,
                       # checked, but no fab package: aisler, aisler-hasl, eurocircuits, oshpark, seeed

[boards.hinge-flex]
fab = "nextpcb-flex"
layers = 1
```

`[boards.<name>]` overrides `[board]` key by key for that one board. A
sub-table such as `stackup` is replaced whole, not merged.

Name the fab house. Without `fab`, `kforge board fab` writes a JLCPCB
package and SRC-LIVE checks stock at JLCPCB, but FAB-DFM does not apply
and `kforge board rules` asks for one (or its `--fab` flag). A package
`board fab` wrote records the house and the settings below it was written
for, and FAB-PACKAGE fails it once either changes: write it again.

A repo with one KiCad project per folder needs no paths: kforge finds
each board by its project. Set `sch` and `pcb` under `[board]` when the
repo has several schematic files (a schematic with sheets has one per
sheet), or to name a board before it is drawn:

```toml
[board]
sch = "qwiic-power.kicad_sch"
pcb = "qwiic-power.kicad_pcb"
```

Naming both pairs them, wherever each lies: a schematic in `schematic/`
and a board in `layout/` are one board. `kforge next`, the commands it
prints, the mise tasks `kforge harness sync` writes, and `kforge gate`
given either file all use the other one named here, not a file found
beside it. A schematic named here and not there holds the board in
`kforge next`, and a gate on its board refuses, until it is drawn.

In a repo of several boards, pair each one in its own table. The table's
name becomes the board's name, ahead of its folder's, so two boards in
one folder take their own settings:

```toml
[boards.main]
sch = "schematic/main.kicad_sch"
pcb = "layout/main.kicad_pcb"

[boards.flex]
sch = "schematic/flex.kicad_sch"
pcb = "layout/flex.kicad_pcb"
fab = "nextpcb-flex"
```

A table names both files or neither, and no file belongs to two tables;
kforge refuses either.

## How boards are named

Each board is named by its project folder's path inside the repo, such
as `hinge-flex` or `rev-a/main`, or `.` for a board at the root. A
board whose files a `[boards.<name>]` table names goes by that name
first. Use that
name in `[boards.<name>]`. kforge also records it with each accepted
finding.

The folder's bare name also works, as long as no other board in the
repo has it. If two boards share a folder name, an accept written with
that name applies to neither, and the gate warns about it.

## `[nets.NAME]`

`[nets.NAME]` describes one net, named as the netlist names it. `volts`
is the highest DC voltage the net runs at. The part rules that ask for
capacitance after DC bias read it. `amps` and the keys after it give the
current the net carries, for [PCB-AMPACITY](gates.md#pcb-ampacity).

```toml
[nets.VBAT]
volts = 4.2
amps = 2.0          # what it carries, steady
fault_amps = 3.0    # optional: what it must survive
source = "J1"       # the part the current comes from
rise_k = 10         # optional: the temperature rise allowed, K (default 10)
load = "U3"         # optional: the part the current goes to
```

- `amps` needs `source`.
- `fault_amps`, `rise_k`, `source` and `load` only go with `amps`.
- Quote a net name that TOML would not take bare: `[nets."+3V3"]`.

`[boards.<name>.nets]` adds to `[nets]` for one board, net by net and key
by key. Two boards in one repo can then run their own VOUT at different
voltages.

## Other settings

These keys go under `[board]`, or under `[boards.<name>]` for one board.

| Key | Read by | Meaning |
| --- | --- | --- |
| `layers` | FAB-DFM, FAB-FLEX, `kforge board fab` | The copper layer count. Set `layers = 1` for a single-layer board: KiCad keeps F.Cu and B.Cu on every board. |
| `plane_layers` | PCB-PLANE | The layers that are planes, such as `["In1.Cu"]`. |
| `cap_distance_mm` | PCB-PLACE | How far a datasheet capacitor may sit from the pin it serves. Default 3.0. |
| `silkscreen` | `kforge board fab` | The sides that carry ink, `["F"]`, `["B"]` or both. Default both. |
| `stackup.layers`, `stackup.thickness_mm` | FAB-STACKUP | What the order form will say. The board must match. |
| `stackup.layup` | FAB-STACKUP, FAB-IMPEDANCE | The fab house's named layup, such as `"JLC04161H-7628"`. The board is checked against it gap by gap, and each KiCad tuning profile's widths against the house calculator's rows for it. |
| `panel.edge_keepout_mm` | FAB-PANEL | The band along the edge that depaneling needs kept clear. |
| `stiffener_layer`, `stiffener_side`, `stiffener_material`, `stiffener_thickness_mm` | FAB-FLEX, `kforge board fab` | A flex board's stiffener: the user layer it is drawn on, the side it is bonded to (`"F"` or `"B"`), and a material and thickness the house lists. |

Two settings sit outside `[board]`:

```toml
# The golden netlist: what must connect to what, written from the
# datasheets. SCH-GOLDEN and FAB-GOLDEN check against it.
[golden]
file = "golden.yaml"

[golden.boards]
"qwiic-power.kicad_sch" = "qwiic-power"   # only when the folder name is not the board's name

# Nets that must exist. SCH-NETCHECK fails when one is missing.
[netcheck]
require = ["GND", "+3V3"]
```

`kforge new` writes a `kforge.toml` with `[board]`, `[golden]` and
`[board.stackup]` filled in. The
[worked example](../examples/qwiic-power/README.md) has one.
