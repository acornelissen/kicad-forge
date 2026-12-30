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
that name applies to neither, and the gate warns about it; a
`[boards.<name>]` table written with it is refused, since the board
would otherwise take `[board]`'s settings, fab house included, without a
word. A folder git ignores is not a board: a build or a release
unpacked inside the repo does not make its boards' names shared.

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
| `via_mask_margin_mm` | PCB-VIAPAD | The least solder mask, in mm above zero, a tented via keeps on each face between its drill rim and the nearest mask opening: a pad's aperture with its mask margin, a shape or zone on F.Mask or B.Mask, an untented via. Ask the fab what web it holds. Unset, or on a board whose setup declares its vias plugged and capped, the thinnest web on each face is reported and not judged. |
| `build_qty` | SRC-LIVE | How many boards the next order builds. A JLCPCB part fails when LCSC holds fewer than this many times the parts that carry it; for a house buying by MPN, a part whose fullest shelf at Mouser and DigiKey is that short is named in the evidence. Unset, a JLCPCB part is judged for one board, and any stock at all passes for a house buying by MPN. |
| `silkscreen` | `kforge board fab` | The sides that carry ink, `["F"]`, `["B"]` or both. Default both. |
| `stackup.layers`, `stackup.thickness_mm` | FAB-STACKUP | What the order form will say. The board must match. |
| `stackup.layup` | FAB-STACKUP, FAB-IMPEDANCE | The fab house's named layup, such as `"JLC04161H-7628"`. The board is checked against it gap by gap, and each KiCad tuning profile's widths against the house calculator's rows for it. |
| `panel.edge_keepout_mm` | FAB-PANEL | The band along the edge that depaneling needs kept clear. |
| `stiffener_layer`, `stiffener_side`, `stiffener_material`, `stiffener_thickness_mm` | FAB-FLEX, `kforge board fab` | A flex board's stiffener: the user layer it is drawn on, the side it is bonded to (`"F"` or `"B"`), and a material and thickness the house lists. |

## `[board.pour]`

`kforge board sync` fills the zones it draws, `--zone` planes and
`--pours` alike, at 0.25 mm for each setting below. On a board routed
with finer tracks that leaves no copper between them. Set it here, and
every sync pours the same way. Every key is optional:

```toml
[board.pour]
clearance_mm = 0.1               # to other nets' copper
min_width_mm = 0.1               # the narrowest strip the fill keeps
thermal_gap_mm = 0.15            # round a pad joined by spokes
spoke_mm = 0.2                   # each spoke's width; at least min_width_mm
solid = ["U1", "J2:3"]           # pads joined whole, not by spokes

[board.pour.nets."+5V"]          # one net's own, over the ones above
clearance_mm = 0.3
```

- KiCad keeps the larger of a zone's clearance and the net classes', so
  `clearance_mm` below the net class's has no effect on its own. Lower the
  net class too.
- Keep `clearance_mm` and `min_width_mm` at or above what the fab house
  can make.
- In `solid`, a part's name means its exposed pads, found as `via_in_pad`
  finds them below; `"J2:3"` names one pad. A joined pad is harder to
  solder and rework by hand.
- Taking a pad out of `solid` leaves it joined on the board, since that may
  also be someone's choice in KiCad. `kforge board sync --refresh` reloads
  the footprints and gives each pad its library's setting.
- A net or part the netlist does not have is refused. Put settings for one
  board of several under `[boards.<name>.pour]`, which replaces
  `[board.pour]` whole.

`board sync` reads `kforge.toml` from the current folder; pass `--repo`
when it is elsewhere.

## `[board.grid_route]`

`kforge board route --engine grid --pcb b.kicad_pcb` routes with kforge's
own grid router instead of Freerouting. It is for small, dense boards: it
refuses a grid of more than 2001 x 2001 cells, a 50 x 50 mm board at its
0.025 mm pitch. Track widths, vias and clearances come from the net
classes and board rules in the project file. It does not read custom
`.kicad_dru` rules, so run the layout gates after it: KiCad's DRC has the
last word. Every key is optional:

```toml
[board.grid_route]
pitch_mm = 0.025                 # the grid; at most half the narrowest track
layers = ["F.Cu", "B.Cu"]        # the layers it routes on (default: all copper)
layer_cost = { "B.Cu" = 1.3 }    # cost per cell against 1.0: a dear layer is used less
via_cost = 30                    # a layer change, in cells
passes = 80                      # --passes overrides it
history_step = 0.5               # how fast fought-over cells grow dearer
neck_mm = 0.7                    # a wide net necks this close to its own pads (0: never)
neck_width_mm = 0.2              # to this width (default: the Default class's)
net_layers = { SW = ["F.Cu"] }   # nets held to some layers
no_vias = ["RF"]                 # nets that may not change layer
via_in_pad = ["U5", "U7:3"]      # pads that take a via of their own net
keep_clear = [{ ref = "Y1", layers = ["F.Cu"], allow = ["GND"] }]
                                 # parts other nets may not route under
```

Three more are off unless set:

```toml
[board.grid_route]
microvias = { layers = [["B.Cu", "In2.Cu"]], width_mm = 0.3, drill_mm = 0.1, cost = 12 }
rf = { nets = ["RF_50", "ANT"], guard_mm = 0.4, guard_net = "GND" }
only_nets_with_pads_on = ["F.Cu"]
```

- `microvias`: laser microvias, each between two copper layers next to
  each other in the stack that the router routes on, with only prepreg
  between them in the board's stackup: a laser does not drill core, and
  the router refuses a pair parted by core or a board with no stackup set
  (KiCad then takes the dielectric for core). Where a net changes
  layer between such a pair, it uses a microvia when one fits and costs
  no more than a through via (`cost` is in cells, like `via_cost`;
  default 12). `width_mm` and `drill_mm` default to the net class's
  microvia size, else KiCad's 0.3/0.1 mm. A microvia keeps off the SMD
  pads on its own two layers, as a through via keeps off every SMD pad,
  and its hole keeps the hole-to-hole rule from every other hole. A board
  with microvias is an HDI board to FAB-DFM.
- `rf`: these nets route first, on a board with no other routed copper,
  and are then fixed: no other net may come near them and they are never
  ripped up. `guard_mm` (default 0, no guard) keeps a band that far past
  each edge of their tracks clear on the copper layers next to the
  track's layer, its return path; only `guard_net`, the plane's net, may
  route in it. The guard is laid under their tracks already on the board
  too.
- `only_nets_with_pads_on`: a net may route on these layers only if it
  has a pad there (a through-hole pad counts), such as a watch face's
  F.Cu kept for the parts on it.

`via_in_pad` names pads a via of their own net may sit in. A part's
name means its exposed pads: those its footprint marks as heatsink pads,
or, where it marks none, one large pad at the centre of its pads (as
PCB-PLACE finds them); a part with none is refused. `"U7:3"` names one
pad. Every other SMD pad keeps every via's ring clear, so the router's
vias pass PCB-VIAPAD; a via in a pad still needs the board's plugging
and capping declared.

A net it cannot route, or cannot clear of every other net by its last
pass, is left unrouted and named.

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
