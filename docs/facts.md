# Facts

A fact is a measured or datasheet-stated property of a part: how to rotate
it for placement, its land pattern, what its datasheet requires around it.
The gates check boards against facts, so every fact records where it came
from and when it was checked. For an overview, see the
[README](../README.md).

Each kind of fact is keyed by what it is about. Part, body, plug, DC-bias
and mating facts come from the manufacturer's own data, so they are keyed
by manufacturer and manufacturer part number (MPN), and carry the numbers
distributors sell the part under (`lcsc`, `digikey`, `mouser`). Rotations
measure how EasyEDA draws an LCSC part, so they stay keyed by LCSC part
number. Land patterns are keyed by MPN and footprint, the MPN matched
on its letters and digits without case, and fab house limits by the house's name.

## How a board part finds its fact

A part, body, plug, DC-bias or mating fact is found from the part's
symbol fields:

1. By its `Manufacturer` and `MPN` fields. The manufacturer may be spelled
   any way `kforge/facts/manufacturers.toml` lists for it ("TI", "Texas
   Instruments", "TEXAS INSTRUMENTS"); case, punctuation and a trailing
   "Inc" or "Ltd" do not count, and neither do the MPN's case and
   punctuation (`104031-0811` is `1040310811`).
2. Failing that, by its `LCSC` field, through the `lcsc` a fact carries.
   A board that names its parts by LCSC number alone keeps working.

Where the fields disagree, kforge never passes over it:

- Fields that find two different facts (the Manufacturer and MPN one, the
  LCSC number another), or an LCSC number two facts carry, are refused.
  SCH-DATASHEET and PCB-MATING report the part as `unchecked:<ref>`
  (`unchecked:bias:<ref>` for a capacitor's curve), which no override can
  accept.
- An MPN or Manufacturer that disagrees with the fact the LCSC number
  found is reported as `identity:<ref>` (`identity:bias:<ref>`). The part is checked against that
  fact, since the LCSC number is what it is bought by, and the finding can
  be accepted with a reason (a reel code the fact does not name, say).
- An MPN kforge has a fact for only from another maker finds no fact; the
  `no-fact:` finding says so.

`kforge board step` refuses to export a part in either of the first two
cases. Fix the field that is wrong, or, when the board's manufacturer name
is the same maker under another name, add it to the maker's aliases in the
repo's `kforge.facts/manufacturers.toml`:

```toml
[TI]
aliases = ["Texas Instr."]

[Acme]                       # a maker not on the shipped list
name = "Acme Widgets"
```

A part with an MPN and no `Manufacturer` field finds a fact only through
its LCSC number.

## Where facts live

kforge ships a facts store in `kforge/facts/`. A board repo can add its own
in a `kforge.facts/` folder, with the same subfolders (`parts/`,
`rotations/`, `lands/`, `bodies/`, `plugs/`, `bias/`, `mating/`), and a
`manufacturers.toml` that adds to kforge's list of makers. A repo's fact
wins over the shipped one for the same part. For rotations, lands,
parts, bias curves and mating facts, the gate that reads the fact says so:
it reports a repo fact that contradicts the shipped one, and one that
repeats it, so you can delete the copy. Fab house limits are shipped only.

A repo fact from before facts were keyed on manufacturer and MPN, still
named for its LCSC number (`kforge.facts/parts/C2860046.toml`), is still
read: it is found through its `lcsc`, and through its `manufacturer` and
`mpn` where it gives them, and it stands in for the shipped fact carrying
that number. `kforge gate` prints a `WARN` line for each such file with
the name it should have; CHANGELOG.md says how to move it.

Volatile numbers (stock, price, lead time) are never stored: SRC-LIVE
checks stock live at the fab stage (see [gates](gates.md#gates-by-stage)).

```sh
kforge source search "4.7uF 50V X7R 1206"
kforge facts show rotations
```

`kforge facts show` also lists `lands`, `parts`, `bias`, `mating` and
`fab`.

## Part rules

A part fact records what a datasheet requires around a part, such as a
minimum capacitor from a pin to ground, or a pull-up. Each rule cites its
page. SCH-DATASHEET checks every board that uses the part against these
rules, and flags any IC with no fact. The agent reads a datasheet once;
kforge checks every board after that.

This is the shipped fact for the TPS7A02 regulator, cut to one rule:

```toml
# kforge/facts/parts/TI__TPS7A0233PDQNR.toml (shipped; simplified)
manufacturer = "Texas Instruments"
mpn = "TPS7A0233PDQNR"
lcsc = "C2860046"
source = "TI TPS7A02 datasheet SBVS277C"
verified_on = "2026-12-06"

[[require]]
pins = ["1"]                          # OUT
cap = { min_uf = 1.0, to = "2" }      # to the net of pin 2, GND
why = "C_OUT is 1 uF minimum: section 6.3 p5"
```

A rule names pins of the part, by number or by the name its symbol gives
them. A name several pins share covers each of them. Nets are named
through the part's own pins, never by a board's net names, so one fact
fits every board.

Each rule has one check:

| Check | Requires |
| --- | --- |
| `cap = { min_uf = N, to = "PIN" }` | A capacitor of at least N uF from each pin to the net of PIN. Options: `max_uf`, the most all capacitors between the two nets may add up to; `together = true`, when several capacitors may add up to the minimum; `near = ["PIN", ...]`, other pins the capacitor may sit by; `effective_uf` (see below). |
| `pull = { to = "PIN" }` | A resistor from each pin to the net of PIN. Add `min_ohm`, `max_ohm` or both to bound its value. |
| `pullup = { ground = "PIN" }` | A resistor from each pin to a supply that is not a pin of this part. Takes `min_ohm` and `max_ohm`. |
| `series = { min_ohm = N, max_ohm = N }` | Each pin goes through one resistor in that range, with nothing else on the pin. An unconnected pin passes. |
| `inductor = { to = "PIN" }` | An inductor from each pin to the net of PIN. Add `min_uh`, `max_uh` or both. |
| `held = { to = "PIN" }` | The pin never floats: another part drives its net, or a resistor runs from it to PIN's net, a supply or a driven net. |
| `connected = true` | Each pin is wired to something. |
| `unconnected = true` | Each pin is wired to nothing. |
| `tied = "PIN"` | Each pin is on the same net as PIN. |

Resistance is in ohms. A part marked within 1 % of a limit counts as on it.

A rule the datasheet states for one configuration only takes a condition:
`when = { pin = "PIN", tied = "PIN" }` or
`when = { pin = "PIN", connected = true }`. The board's wiring says which
configuration it is in. A rule whose condition does not hold is set aside,
and the gate says how many were.

Where the datasheet gives a minimum for a whole supply, not one pin, the
rule names one of the supply's pins and lists the others in `near`.
PCB-PLACE then accepts the capacitor beside any of them.

A part whose datasheet asks for nothing around it says so, with the
reason: `nothing_required = "..."`. A fact must have rules or
`nothing_required`, not both.

## Capacitance after DC bias

Ceramic capacitors lose capacitance under DC bias: a 4.7 uF 0402 keeps
about 1.7 uF at 3.3 V. If a datasheet gives a minimum after derating,
write it as `effective_uf`. SCH-DATASHEET then reads the capacitor's bias
curve from `bias/` at the net's declared voltage:

```toml
# in the part fact
cap = { min_uf = 1.0, effective_uf = 0.5, to = "2" }

# kforge.toml
[nets.V3V3]
volts = 3.3
```

A missing curve or voltage is reported only when the verdict depends on
it. See [configuration](configuration.md) for `[nets.NAME]`.

## Mating parts

A mating fact says a card, cable or plug goes into a part. PCB-MATING then
requires a keep-out rule area in the plug's path, either in the footprint
or on the board. Two cases need no fact: parts on KiCad's
`Connector_Card`, `Connector_USB` and `Connector_FFC-FPC` footprints, which
kforge recognises by library, and parts whose courtyard crosses the board
edge, since their plug goes in from outside.

```toml
# kforge/facts/mating/Molex__1040310811.toml
manufacturer = "Molex"
mpn = "1040310811"
lcsc = "C585350"
what = "a microSD card"
source = "Molex sales drawing SD-104031-001, rev B2, sheet 1 of 2"
verified_on = "2026-12-17"
```

## Writing a fact

Each kind of fact goes in its own subfolder, in `kforge/facts/` to ship
with kforge or in a board repo's `kforge.facts/`. kforge refuses to load a
fact that lacks its provenance fields, and a key it does not know.

Part, body, plug, DC-bias and mating facts are named
`<MAKER>__<MPN>.toml`, such as
`TI__TPS7A0233PDQNR.toml`, and start with who makes the part:

- `manufacturer`: the maker, as its datasheet names it
- `mpn`: the orderable part number, as the maker's ordering information
  and distributors give it (`SI1308EDL-T1-GE3`, not the family name
  `Si1308EDL`)
- `lcsc`, `digikey`, `mouser`: the part's number at each distributor, each
  optional. Give `lcsc` wherever the part has one, so boards that carry
  only LCSC numbers find the fact

`<MAKER>` is the token `kforge/facts/manufacturers.toml` gives the maker
(`TI`, `ADI`, `ST`), or for a maker not listed there, its name with only
letters and digits kept (`SHOU HAN` is `SHOUHAN`). In `<MPN>`, anything
other than letters, digits, `.`, `-` and `_` becomes `_`
(`74LVC1G17GM,115` is filed as `74LVC1G17GM_115`). kforge refuses a file
whose name does not match its `manufacturer` and `mpn`, and says the name
it should have.

Every kind needs `verified_on`, the date the fact was checked. The rules
for what counts as a source, and what a reviewer checks, are in
[CONTRIBUTING.md](../CONTRIBUTING.md#facts).

### Rotations

`rotations/<LCSC>__<footprint>.toml`, one file per part and footprint:

- `rotation`: the angle for the placement file
- `measured_by`: the method, for example `kforge facts verify-rotation`
- `residual_mm`: how far EasyEDA's pads sat from the footprint's at the
  recorded angle
- `footprint`: the footprint it was measured on
- `pads`: where each of that footprint's pads sits, so the fact is not
  used on another drawing with the same name

`kforge facts verify-rotation REF --record` writes all of these from a
board. `kforge facts add-rotation` records one measured some other way.
It finds EasyEDA's origin two ways, from the pads' average and from the
middle of their extent. Where those differ by more than 0.01 mm (a land
with more pads on one side, drawn at a different spread by each library)
it will not record until you give the origin with `--origin DX,DY`.
Facts recorded before `pads` existed are matched by name alone; measure
one again when you have a board with the part on it.

On a polarised part, `verify-rotation` pairs EasyEDA's pads with the
board's by the anode and cathode both symbols name (pins named `A`,
`anode` or `+`, and `K`, `cathode` or `-`; `C` counts as the cathode on a
symbol that also names an anode). A two-pad part fits at 0 and at 180
alike once its pads are centred, so pairing by number can read a reversed
LED as a perfect fit. Where either symbol names no polarity, it pairs by
number. Either way it then compares the paired pads' sizes, and refuses a
pairing whose lands clearly disagree: one pad clearly larger than another
on one footprint and clearly smaller on the other, or a clearly long pad
lying across the other axis.

A pad that only one side numbers takes no part in that fit, so it is
checked by where it lands: a side switch's two terminals fit at 0 and at
180 alike, and only its unnumbered mounting tabs say which. When a pad
left out of the fit meets no pad on the other footprint at the angle the
numbers gave, `verify-rotation` gives no angle, records nothing and names
those pads. If turning the part to one other angle lands every pad, it
says so, with the pad numbers that then change places: record that angle
with `add-rotation` when the part does not mind the change. EasyEDA's
unplated holes are checked the same way against the footprint's, so a
switch's post must meet a hole; extra holes in the footprint, or a
footprint with none, say nothing. Paste-only apertures and thermal vias
are left out of this. Where
a footprint gives several pads one number and only some carry paste, those
are the lands and the rest is drawn copper, which the fit ignores.

A part that fits its footprint at no angle has a fact that says so, in
place of `rotation`:

- `incompatible`: why, with its source. FAB-ROT fails a part on that
  footprint with this reason, and `kforge board fab` refuses it. It still
  needs `measured_by`, `residual_mm` (the residual of the pairing that was
  refused), `verified_on` and `footprint`.

`kforge facts verify-rotation REF --record` writes this fact itself when
it refuses because the paired lands disagree, or because both symbols
name anode and cathode but no pairing of the pads fits. The reason holds
each drawing's pad sizes and pin names and why they disagree, and the
fact keeps the pads' positions like any recorded fact. A refusal for any
other cause (a poor fit, a symmetric part, no pads, a failed lookup)
records nothing. A fact already on file for that part and footprint is
replaced, and `contradicts` names the angle it held.

```toml
lcsc = "C49435764"
incompatible = "its large pad is the anode (EasyEDA's footprint and symbol ...), and LED_PLCC_2835's large pad is the cathode (pad 1, K) ..."
measured_by = "kforge facts verify-rotation, pairing by polarity role"
residual_mm = 0.012
footprint = "LED_SMD:LED_PLCC_2835"
verified_on = "2026-12-26"
```

A rotation holds only on the footprint it was measured on. Two footprints
for one part can be drawn a quarter turn apart, and each then measures a
different angle. kforge refuses a fact on any other footprint, so record
the one the measurement used. KiCad's own two-pad chip footprints
(`Resistor_SMD`, `Capacitor_SMD`, `Inductor_SMD`, listed in
`kforge/facts/rotations/nonpolar.toml`) need no fact. The same name in a
project library does.

### Land patterns

`lands/<MPN>__<footprint>.toml`, written by `kforge facts add-land` or
`kforge facts generate-land`:

- `mpn`, `footprint` and `pads`, each pad as `[x, y, width, height]`
- `source`: the datasheet, its revision, and the page or figure, for
  example `XINGLIGHT XL-0201UWC datasheet p.9, recommended soldering
  pattern`

FAB-LAND matches a part's MPN to a land fact on its letters and digits,
without case, so two land facts for one footprint whose MPNs differ only
in case or punctuation are refused at load.

### Bodies

`bodies/<MAKER>__<MPN>.toml`, read by `kforge board step`:

- `manufacturer`, `mpn` and the distributor numbers
- `height_above_mm`: the body's top above the face it is mounted on.
  Add `height_below_mm` when it reaches into or through the board (a
  mid-mount or through-hole part). Where the drawing gives a range, take
  the middle; where it gives only a maximum, take that
- `source`: the datasheet or drawing, its revision, the page and the view,
  for example `TI BQ25180 datasheet SLUSE99C, p.52, YBG0008-C01 package
  outline: 0.5 MAX`
- `cutout_frame` and `[[cutout]]`, for a part that sits down into the
  board: the board cut-out its drawing asks for, reliefs included, which
  PCB-CUTOUT compares with Edge.Cuts. `cutout_frame` names two pads by
  number; the origin is midway between their centres, u runs from the
  first to the second, and v is at right angles, positive the way KiCad's
  y runs when u points along its x. `cutout_land = { span_mm, pads_mm }`
  records those two pads as measured, their spacing and each one's size
  along u and v: a land drawn differently (a pad trimmed, say) is refused,
  since the cut-out was placed from pad centres that have moved. Each `[[cutout]]` is a `rect = [u, v,
  size_u, size_v]` (its centre and size) or a `circle = [u, v, diameter]`,
  with an optional `what` ("notch", "side relief") the finding names. The
  shapes are a union. Board left inside any of them fails; a larger notch
  passes. Put the page with the cut-out drawing in `source`

### Plugs

`plugs/<MAKER>__<MPN>.toml`, the room a mated plug takes up, added by
`kforge board step`:

- `manufacturer`, `mpn` and the distributor numbers
- `footprint`: the footprint its positions are measured in. A plug fact is
  refused on a part drawn with any other
- `kind`: `turns` for a plug that turns on its post (a U.FL), with
  `axis_mm`, the post's place from the centre of the part's body in the
  footprint's frame (x right, y down), and `reach_mm`, how far the mated
  plug reaches from it. Or `fixed` for a plug that goes in one way, with
  `side`, the side of the body it comes out of (`+x`, `-x`, `+y`, `-y`),
  `length_mm` past that side and `width_mm` across it
- `height_mm`: the mated plug's top above the face the part is mounted on.
  Add `base_mm` where it starts, when that is above the face (a plug on a
  module). Take the maximum a drawing gives, not the nominal
- `source`: every drawing the numbers come from, with its page. A plug on
  a module takes the module's drawing for where the receptacle is, and the
  connector maker's for the mated plug

### Part requirements

`parts/<MAKER>__<MPN>.toml`:

- `manufacturer`, `mpn` and the distributor numbers
- `source`: the datasheet and its revision, for example `TI TPS7A02
  datasheet SBVS277C (July 2019, revised September 2022)`
- one `[[require]]` table per rule, each with a `why` that says what the
  datasheet asks and where: the section, table or figure, and the page.
  Or `nothing_required`, with the reason

A rule states only what the datasheet requires. "A capacitor of 1 uF or
larger is required" is a rule. "Decoupling is good practice" is not, and
neither is a value the datasheet only recommends or shows in its typical
circuit. The TPS7A02's datasheet recommends an input capacitor and says
in as many words that one is not required, so its fact has no rule for it.

Where the part comes in several packages, name pins by the package's own
numbers: the fact is for one MPN, so one package.

Where the datasheet gives a minimum after DC-bias derating ("effective
capacitance"), the cap rule carries it as `effective_uf`, beside the
nominal `min_uf`. Use the same number for both when the datasheet gives
only the effective one. Say "effective" in the `why`.

### DC-bias curves

`bias/<MAKER>__<MPN>.toml`:

- `manufacturer`, `mpn` and the distributor numbers
- `source`: the manufacturer's own data for that exact part
  number, with where to find it again (a product page's URL, a
  characteristic file), its test conditions and the date it was fetched
- `points`: `[volts, uF]` pairs from 0 V up, read from numeric data where
  the manufacturer publishes it. Say so when a value was read off a plot.
  Never fill a curve from a similar part or a rule of thumb

Between two points kforge reads the straight line joining them. Past the
last point it guesses nothing: the gate says the curve stops short.

### Mating parts

`mating/<MAKER>__<MPN>.toml`:

- `manufacturer`, `mpn` and the distributor numbers
- `source`: the datasheet or drawing that shows what goes into
  the part, and the page or sheet
- `what`: what goes in, as a finding names it ("a microSD card")

### Fab house limits

`kforge/facts/fab/<house>.toml`, one file per house and process, named as
`kforge.toml` names the house. These ship with kforge; a board repo cannot
override them.

- `name`, `source` (the house's capability page) and `verified_on`
- each number quoted from that page, with the page's own words in a
  comment
- a value the house's pages contradict, or that maps onto nothing KiCad
  states, is a table with `status = "open"`. FAB-DFM skips it
- an `[hdi]` table carries its own `source` and `verified_on`, and each
  `[[layup]]` and `[[cost_cliff]]` its own `source`
- `[min_same_net_spacing_mm]`, the least bare gap the house etches between
  two tracks of one net, is a `value` with its own `source` (the page, the
  table and row, and the day it was read). FAB-DFM measures it on the
  copper; a house without one has the check skipped, and the gate's
  evidence says so. Only `jlcpcb` carries one so far
- `[mouse_bites]`, for snap-off tabs with a row of holes, is a
  `min_tab_width_mm` with its own `source`, and `advice`: what the house
  recommends for the holes, in words. FAB-TABS fails a narrower tab and
  prints the advice beside the holes it measured. Only `jlcpcb` carries
  one so far
