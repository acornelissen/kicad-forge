# Gates

A gate approves or refuses a board. There are no severity levels: a
finding either stops the board or it does not. This page covers running
the gates, what each one checks, and accepting a finding. For an
overview, see the [README](../README.md).

## Running a stage

Run the stage that matches what you just changed:

```sh
kforge gate --stage sch       # after schematic edits
kforge gate --stage layout    # after placement or routing
kforge gate --stage fab       # before ordering
```

To see what a stage checks without running it:

```sh
kforge gate --stage layout --list
```

`--list` reads the gates from the code, so it is the source of truth.
The table under [Gates by stage](#gates-by-stage) is a copy of it.

Other flags:

- `--json` prints the whole run as one JSON document: every gate, its
  findings by key, what was accepted and the verdict.
- `--all` prints every finding of a gate. By default a gate shows its
  first 20 and counts the rest.
- `--sch` and `--pcb` name the files to check when the repo's own are
  not the ones you want. `--repo` names the board repo's folder.

## Exit codes and findings

| Exit | Meaning |
| --- | --- |
| 0 | Shippable. |
| 1 | Not shippable. |
| 2 | The command could not run as asked, for example a missing file or folder. |

Each gate prints one line: `PASS`, `FAIL` or `NA`, the gate's name and
what it looked at. Under a failure, each finding has its key in square
brackets and a detail line that names the fix. Where KiCad located the
problem, the detail gives its place on the board. The `origin:` line
names the real bug the check was written for.

A run ends with a summary for whoever reads only the end:

```text
not applied (5): PCB-PLANE, PCB-VIAPAD, PCB-ZONEFILL, FP-KLC, FAB-FLEX
2 gate(s) failed: PCB-SILK, FAB-PANEL
fix each finding, or record why it stands: kforge gate --stage layout --accept GATE=KEY --because "why"
NOT SHIPPABLE
```

The [worked example](../examples/qwiic-power/README.md) shows a full
failing run and the run that passes after two findings are accepted.

## n/a and refusals

`NA` means the check does not apply to this board. A board with no
`plane_layers` declared has nothing for PCB-PLANE to check, for example.
The `not applied` line at the end names every gate that was n/a.

n/a never means "could not look". A gate that could not make its check,
because its tool would not run or its input could not be read, refuses:
it fails, and the summary says `could not check`. No accept settles a
refusal. Fix what stopped the gate and run it again.

A stage needs something to look at. With no schematic (sch stage) or no
board (layout and fab stages), `kforge gate` exits 2. A stage where every
gate is n/a looked at nothing and is not shippable.

## Gates by stage

The stages overlap. Layout runs the schematic gates again, and fab runs
almost everything. SYM-KLC is the one exception: it runs at sch only.
FAB-DFM, FAB-FLEX, FAB-PANEL and FAB-TABS already run at layout.

| Gate | sch | layout | fab | Checks that |
| --- | :-: | :-: | :-: | --- |
| SCH-SUBUNIT | yes | yes | yes | every symbol the schematic carries is named so that KiCad loads all of its pins |
| SCH-NETCHECK | yes | yes | yes | no net is left with one pin, and each net kforge.toml requires exists |
| SCH-GOLDEN | yes | yes | yes | the schematic is wired the way the golden netlist says |
| SCH-ERC | yes | yes | yes | KiCad's electrical rules check passes, allowing only a label whose other end is not drawn yet |
| SCH-DATASHEET | yes | yes | yes | the circuit round each part is what its datasheet asks for |
| SCH-PARITY | yes | yes | yes | each part's value, MPN and LCSC number agree between schematic and board |
| SYM-KLC | yes | | | the repo's own symbol libraries follow KiCad's library conventions |
| PCB-ARMED | | yes | yes | the board's design rules are set and on, and no net class has a 0 mm track width |
| PCB-CPL | | yes | yes | the parts in the BOM and the parts in the placement file are the same parts |
| PCB-OUTLINE | | yes | yes | nothing is built outside the board outline |
| PCB-SILK | | yes | yes | no silkscreen sits over pads, over other silkscreen or off the board's edge |
| PCB-DRC | | yes | yes | there are no shorts, clearance or width violations, dangling vias or unrouted connections |
| PCB-DRC-OTHER | | yes | yes | every other category KiCad's DRC reports is seen, so that none is dropped |
| PCB-ESCAPE | | yes | yes | every SMD pad left to the router can reach a via site or its own net |
| PCB-LIB | | yes | yes | each footprint on the board still matches the library it came from |
| PCB-MATING | | yes | yes | every part a card, cable or plug goes into keeps other parts out of its path |
| PCB-BODY | | yes | yes | every part's 3D body stays inside its courtyard |
| PCB-CUTOUT | | yes | yes | the board is cut away wherever a part's drawing needs it cut, reliefs included |
| PCB-PARITY | | yes | yes | the board has the parts, footprints and nets its schematic says |
| PCB-PLACE | | yes | yes | each datasheet capacitor is within reach of the pin it serves, and each exposed pad and pour island has a via |
| PCB-PLANE | | yes | yes | a layer declared a plane carries only its pour, and its net's vias land in it |
| PCB-AMPACITY | | yes | yes | every net that declares a current in kforge.toml has copper to carry it ([below](#pcb-ampacity)) |
| PCB-VIAPAD | | yes | yes | a via inside a pad has its plugging and capping declared, and a tented via keeps the project's mask web |
| PCB-ZONEFILL | | yes | yes | the copper pours saved in the board file are what a fresh pour gives |
| FP-KLC | | yes | yes | the repo's own footprint libraries follow KiCad's library conventions |
| FAB-DFM | | yes | yes | the board is inside what its fab house says it can make |
| FAB-FLEX | | yes | yes | a flex board draws and declares its stiffener and keeps to the one copper layer it orders |
| FAB-PANEL | | yes | yes | nothing sits in the band along the edge that depaneling needs |
| FAB-TABS | | yes | yes | each snap-off tab with mouse bites is as wide as the fab house asks |
| FAB-LAYERS | | | yes | each gerber export names its layers, whatever a KiCad session has enabled |
| FAB-FIDUCIAL | | | yes | each side with assembled SMD parts has three fiducials |
| FAB-ROT | | | yes | every part to be placed has a measured rotation for the placement file |
| FAB-STACKUP | | | yes | the board declares its copper finish, and has the layers and thickness the repo says |
| FAB-IMPEDANCE | | yes | yes | each tuning profile's track widths are the fab calculator's for the board's layup |
| FAB-LAND | | | yes | each part's pads match its measured land pattern, where one is on record |
| FAB-GOLDEN | | | yes | every net in the golden netlist is complete |
| FAB-PACKAGE | | | yes | each fab package is whole and this board's as it is now, and each JLCPCB placement file puts parts right |
| FAB-ERC | | | yes | KiCad's electrical rules check passes, with every net's other end drawn |
| SRC-LIVE | | | yes | every part to be bought is in stock at JLCPCB right now, enough for one board or for `build_qty` of them; for a house buying by MPN, each part has an MPN and, a distributor with credentials set (Mouser, DigiKey) lists it, and not every one as Obsolete |
| HARNESS-SYNC | | | yes | the rules kforge generated into CLAUDE.md and mise.toml are this version's |

SRC-LIVE checks stock, never price. It asks JLCPCB's parts search by
LCSC number at gate time, so a part that sold out since you chose it
fails, as does one with fewer on the shelf than one board needs. A part
with no LCSC number fails too. Set `build_qty` under `[board]` to judge
the shelf for that many boards: 2 resistors sharing an LCSC number on a
build of 50 need 100.

## Accepting a finding

You can always ship, but never quietly. An accept is per finding, needs
a reason, and is committed with the board in `kforge.overrides.toml`:

```sh
kforge gate --stage fab --accept FAB-LAND=R7 \
    --because "measured against datasheet rev C, fig 8"
```

- `GATE=KEY` takes the key from the square brackets in the finding.
  A key names the thing the finding is about (a part, a net, a rule),
  so the accept keeps matching when other findings come and go.
- `--accept` can be given more than once. One `--because` covers them
  all, and it must be a single line.
- Each accept is a dated entry appended to `kforge.overrides.toml`,
  under the board it was made on. See
  [Configuration](configuration.md#how-boards-are-named) for how boards
  are named.
- An accept for a board that matches no finding on a later run is
  printed as a `WARN` line, so a stale accept does not go unnoticed.
- A refusal cannot be accepted: it is a gate that could not look, not
  a finding about the board.

## PCB-AMPACITY

PCB-AMPACITY checks that each net with a declared current has the copper
to carry it. You declare the current under `[nets.NAME]` in
`kforge.toml`; see [Configuration](configuration.md#netsname).

The gate sweeps circles out from the source part's pads on the net. It
stops at the load's nearest pad on the net or, with no load named, at the
net's farthest pad. On the way it finds the narrowest copper any circle
crosses, with every layer added up. The current leaving the source has
to cross each circle once, whatever path it takes.

That copper must carry `fault_amps`, or `amps` when no fault figure is
given, within the temperature rise `rise_k`, by IPC-2221.

Name the load when a branch runs on past it to a small part, such as a
sense divider. Without a load, the sweep counts that branch as if it
carried the whole current, and the gate fails.
