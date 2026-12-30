# The board: building, rules and placement

From a schematic to a placed board: `board sync`, `board stackup`,
`board rules`, placing the main parts, and `board place` for the rest.
Run `kforge gate --stage layout` when the parts are down, before routing.

## Building a board from the schematic

`kforge board sync --sch root.kicad_sch --pcb board.kicad_pcb [--outline
board.dxf --layer OUTLINE=Edge.Cuts --layer KEEPOUT=User.1 ...] [--place
place.toml] [--copper-layers 4 --thickness 0.8]` is the headless "Update
PCB from Schematic": it adds, replaces and removes footprints, sets every
pad's net (KiCad's unconnected-(...) nets included, so its parity check is
clean), and copies each part's fields. With `--sch` it also links each
footprint to its schematic symbol, as KiCad's own update does, so
cross-probing works and Update PCB from Schematic in KiCad matches the
parts it finds. A netlist passed with `--netlist` links them only if
KiCad wrote it: SKiDL's cannot say which drawn symbol a part is, and a
footprint keeps the link it has. Parts keep their positions unless
the placement file names them. A part new to the board that the file does
not name is parked below the outline, in rows, for `board place` to pack
(sync prints them as `parked`). A footprint locked in KiCad is never moved:
a placement that would move one stops the sync before anything is written
(unlock it, or take it out of the file), a replaced footprint keeps its
lock, and `board place` packs around a locked part as an anchor. The DXF (LINE, ARC and CIRCLE only, in millimetres;
one that declares inches is scaled, any other unit or a tilted entity is
refused) is redrawn onto the mapped layers each run, and placements are written in the
DXF's own frame, mm with y up: `[place.U1] x = 12.0, y = 8.5, rot = 90,
side = "F"`. That frame is recorded in the project file beside the board, as
the text variable `KFORGE_FRAME_NM`: commit the `.kicad_pro` with the board, and
leave that variable alone. The Drill/Place origin is set to the frame's corner
when the board is made and is the person's to move after that; a board synced
by an older kforge takes its frame from that origin once, on its next sync. Stackup
options apply only when the board is created. `--refresh` reloads every
footprint from its library in place; use it after a library fix instead of
deleting the board, which would lose what only the board holds (its
stackup, which pcbnew's Python API cannot set). This is the only board
mutation kforge performs, through `kforge/board/_swig39.py` under KiCad's
bundled Python.

`--no-model J1` leaves that part's 3D model out of the board, for a stock
footprint whose model KiCad's library does not ship (10.0.9 has none for
its own `USB_C_Receptacle_HRO_TYPE-C-31-M-12` or `D_0402_1005Metric`).
Pass it on every sync. PCB-BODY, at layout and fab, exports the board's
STEP and fails each part whose 3D body stands more than 0.01 mm past its
courtyard: the courtyard is the room every placement check trusts. It
refuses while any model file is missing, so point the footprint at a model
that exists or leave the model out; never accept the refusal. A part
turned off a quarter turn cannot be measured and is a finding to check in
the 3D viewer and accept.

`kforge board sync` also pours planes and blocks copper: `--zone GND=In1.Cu`
fills a net over the whole outline on one layer (or several: `GND=F.Cu,B.Cu`), and `--keepout DXF_LAYER`
makes that layer's extent a no-copper rule area on every copper layer. Both
are named `kforge:...` and replaced on each sync. `--power-layer In1.Cu` types
a plane layer as power, which the Specctra export marks `(type power)`: without
it Freerouting routes signals across the planes and cuts them into islands.

`[board.pour]` in kforge.toml sets how both are filled: clearance, minimum
width, thermal gap and spoke, by net where one differs, and `solid`, the
pads joined whole. The default is 0.25 mm each: on a board with finer tracks
set it before the first sync, and see that the net classes' clearance is as
low, since KiCad keeps the larger. Run the sync from the repo's root, or pass
`--repo`: from elsewhere it finds no kforge.toml and pours at the default.

`--pours pours.toml` draws a net's copper where the router's tracks fall
short, such as a battery path: each `[[pour]]` is a `net`, its `layers` and
an `outline` of points in the outline drawing's frame. It sits above the
planes (priority 1), joins pads solidly, and is redrawn each sync, so pass
the same file to the route task's sync and the router keeps clear of it.
Check the result with `kforge ampacity check`. The router joins a pour's
own net to it only in the strip along its edge, and around a fine-pitch
part it may not: `kforge board fanout --ref U2 --net SYS --to-pour --width
0.2` draws each such link itself (a lead out, then straight to the pour,
by via if it is on another layer), locked, before the route. Give a pour
at least 1.6 mm wherever it must stay whole: the router's keep-out is the
pour inset 0.6 mm, and a narrower stretch has none.

Before a long routing run, `kforge board escape-report --pcb B` counts, for
each part at 0.5 mm pitch or finer, its signal nets against the vias of
those nets already within 1 mm of its courtyard plus the free spots a via of
the Default class fits. Under about 1.5x the router stalls at its pins:
spread what crowds it, or use smaller vias (`--via`, `--clearance` to try
them). PCB-ESCAPE fails any single pad with no way out at all, at its net
class's clearance or a `.kicad_dru` clearance rule's where one matches. It
reads conditions on NetName, NetClass, Type, Reference and
memberOfFootprint, with && || ! and parentheses, and a layer clause of
outer, inner or one layer; a clearance rule using anything else stops the
gate, naming the rule.

`kforge board stackup --pcb board.kicad_pcb` sets what pcbnew's API cannot:
`--finish`, `--copper-oz`, `--inner-copper-oz`, `--dielectric N=MM`,
`--epsilon-r N=ER` and `--type N=core|prepreg`. Take each dielectric's Er
and type from the fab's stackup, not the 4.5 kforge writes by default:
JLC04161H-7628 is 4.4 for its prepreg and 4.6 for its core, which matters
for a controlled-impedance pair, and a standard 4-layer is prepreg
against each outer foil with a core between. Each value is read back
through kicad-cli, and the file is put back if KiCad reads anything else.

When the board is ordered as one of the house's impedance builds, name it
in kforge.toml: `[board.stackup] layup = "JLC04161H-7628"`. FAB-STACKUP
then holds each dielectric gap, top down, to the build: core or prepreg,
total thickness within 0.01 mm, and Er within 0.05 (weighted by thickness
across sublayers). The builds kforge holds are in the house's fab profile
(`kforge facts show fab`); add another from the house's stackup page.

A controlled-impedance net gets its width from a KiCad 10 tuning profile
(Board Setup > Tuning Profiles), named by the net's class. KiCad's own
calculator uses one dielectric thickness and no solder mask, so its width
is not the fab's. FAB-IMPEDANCE holds each profile layer's width (and a
pair's gap) to the house calculator's row for the layup, stored as a
`[[layup.trace]]` fact; type the fact's width into the profile. With no
row for a profile's target, layer, references and gap, the gate refuses
and names the row to read off the calculator (non-coplanar, under mask;
coplanar tracks are out of scope). KiCad's DRC then reports any track
not at its profile's width as `track_width`.

`kforge board rules --pcb board.kicad_pcb [--fab HOUSE] [--dry-run]` raises
every design rule in the board's `.kicad_pro` that is under the fab
house's floor up to it, for the board's own layer count and copper
weight, and never loosens one: a stricter minimum someone chose stays.
KiCad's own defaults leave `min_clearance` and `min_connection` at zero,
which switches those checks off, so a board made outside `kforge new`
needs this before its DRC means anything. Run it after `board stackup`
(the floors depend on the copper weight) and again when the stackup or
the house changes; PCB-ARMED and FAB-DFM name it when a rule is unset or
under the floor. Then run the layout gate: stricter rules can find
violations the old ones let through.

The house's legend floor is for characters, so it goes in the board's
`.kicad_dru` as the rule `kforge: silkscreen text strokes`, which holds
silkscreen text and not drawn silk lines (KiCad 11 holds every silk line
to `min_silk_line_width`, and KiCad's footprints draw silk at 0.12 mm).
Other rules in the file are kept, and a later one of yours still wins
where it matches; FAB-DFM checks the least stroke any of them allows.

## Placing the main parts

kforge packs the two-pad parts (next section). The parts they are packed
around are placed by you and the person, in `place.toml`, in this order:

1. **What the mechanics fix.** Connectors, switches, LEDs, mounting holes
   and anything a case or a mating board locates go where the drawing
   puts them, before anything else. Take the positions from the
   mechanical source, not by eye, and ask for it if there is none.
2. **One group for each block.** Each schematic sheet or SKiDL module is
   a group: its IC, then the crystal, inductor or connector the IC's
   datasheet wants close. Put a group beside the block it talks to, and
   lay the power tree out in the order the current flows, so no rail
   doubles back across the board.
3. **Turn each IC for its routes.** The pins of a bus should face the
   part the bus goes to. A switching converter's inductor, input and
   output capacitors make its hot loop: keep that loop on one side with
   room for all three at the pins, before any other part takes the space.
4. **Leave room at every pin that needs a capacitor.** `kforge facts
   show parts` lists what each part's fact asks for, pin by pin. Each
   capacitor needs a spot within 3 mm of its pin; aim the packer at the
   pin with `board place --pin C9=U4:9`.

Then sync, pack the passives, and run `kforge gate --stage layout`
**before routing**. Read these and ignore the unrouted nets for now:

- **PCB-PLACE**: each capacitor a part fact asks for stands within 3 mm
  of the pin it serves, measured between the two pads' copper, edge to
  edge. Every request needs a capacitor of its own in reach, so four
  supply pins that each ask for 100 nF need four capacitors, each by its
  pin. A capacitor on the back under its pin counts. The finding names
  the nearest capacitor and how far off it is; its key ends in that
  distance in whole mm (`U4:8:cap@4mm`), so an accept for 4 mm does not
  cover the same pin at 15. `[board] cap_distance_mm` in `kforge.toml`
  sets another reach for a board. Move the capacitor; accept only with
  the reason it cannot be nearer.
  The same gate refuses two more things the board alone shows:
  - **An exposed pad with no via in it** (`U4:41:no-via`), on a net that
    is poured. It finds the pad by KiCad's heatsink mark, or, on a
    footprint that marks none, as the one large pad at the centre of a
    part with five pads or more. One via is the floor; how many is right
    is the datasheet's to say. A pad too narrow for the board's smallest
    via is not asked for one. `kforge board stitch --net GND` puts a via
    at the centre of each such pad, on a board declared plugged and
    capped; on any other it reports the pad.
  - **A pour island with no via** (`island:GND:F.Cu@32,32`, the place in
    whole mm): an island of at least 1 mm2 on an outer layer that no via
    or plated hole of its net overlaps is tied to the rest by a track or
    by nothing. `kforge board stitch --net GND` gives each one a via. Run
    it after routing, then read the gate again.
- **PCB-DRC** for `courtyards_overlap` and parts in a keep-out,
  **PCB-OUTLINE** for anything off the board, **FAB-PANEL** for parts in
  the edge band.

Moving a part after routing costs its routes (`board unroute --net`), so
settle these first. kforge has no automatic placer for main parts.

## Packing passives

Place the anchors (ICs, connectors, crystals, anything with a reason to be
where it is) by hand in `place.toml` and sync, then
`kforge board place --pcb board.kicad_pcb --anchors place.toml --out
pack.toml [--side B] [--pin C9=U4:9 ...] [--first ANT ...]` packs every
other two-pad part at the legal spot and quarter-turn nearest the anchor
pins on its nets, and `kforge board sync ... --place place.toml --place
pack.toml` puts them there. Most constrained parts go first (a divider on
a lone FB pin before a rail's bulk caps); `--pin` aims a decoupling cap at
the one pin it serves on a rail with many; `--first` packs a chain such as
an RF match before anything takes its ground. Legal means inside the
outline by `--edge`, clear of courtyards and pads by `--gap`, and out of
footprint rule areas on that side (`sync --parts-keepout`); vias count
only on a side they reach. A keep-out that only steers the packer, such as
an LED field its parts must stay out of, goes in as `--keepout
outline.dxf:LAYER`: a rule area there would be a DRC rule too, and flag
every part already inside it. A connector (J, P, CN) with pads at 0.5 mm
pitch or finer keeps `--escape` mm (default 1.5; 0 for none) clear in
front of its wired pads, away from its body, so its pins can still be
fanned out: a part may stand only in front of a pad on its own net, as a
CC pull-down does. ICs keep no zone. It knows no height zones: a tall part under a
cover is still yours to keep out with a rule area.
