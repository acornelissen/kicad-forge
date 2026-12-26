# Facts

A fact is a measured or datasheet-stated property of a part: how to rotate
it for placement, its land pattern, what its datasheet requires around it.
The gates check boards against facts, so every fact records where it came
from and when it was checked. For an overview, see the
[README](../README.md).

Most facts are keyed by LCSC part number, which is the same on every board.
Land patterns are keyed by manufacturer part number (MPN), and fab house
limits by the house's name.

## Where facts live

kforge ships a facts store in `kforge/facts/`. A board repo can add its own
in a `kforge.facts/` folder, with the same subfolders (`parts/`,
`rotations/`, `lands/`, `bodies/`, `plugs/`, `bias/`, `mating/`). A repo's
fact wins over the shipped one for the same part. For rotations, lands,
parts, bias curves and mating facts, the gate that reads the fact says so:
it reports a repo fact that contradicts the shipped one, and one that
repeats it, so you can delete the copy. Fab house limits are shipped only.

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
# kforge/facts/parts/C2860046.toml (shipped; simplified)
lcsc = "C2860046"
mpn = "TPS7A0233PDQNR"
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
# kforge/facts/mating/C585350.toml
lcsc = "C585350"
mpn = "104031-0811"
what = "a microSD card"
source = "Molex sales drawing SD-104031-001, rev B2, sheet 1 of 2"
verified_on = "2026-12-17"
```

## Writing a fact

Each kind of fact goes in its own subfolder, in `kforge/facts/` to ship
with kforge or in a board repo's `kforge.facts/`. kforge refuses to load a
fact that lacks its provenance fields. Part, bias, mating, body and plug
facts are named `<LCSC>.toml`; their `lcsc` must match the file name, and
a key kforge does not know is refused.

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

### Bodies

`bodies/<LCSC>.toml`, read by `kforge board step`:

- `lcsc` and `mpn`
- `height_above_mm`: the body's top above the face it is mounted on.
  Add `height_below_mm` when it reaches into or through the board (a
  mid-mount or through-hole part). Where the drawing gives a range, take
  the middle; where it gives only a maximum, take that
- `source`: the datasheet or drawing, its revision, the page and the view,
  for example `TI BQ25180 datasheet SLUSE99C, p.52, YBG0008-C01 package
  outline: 0.5 MAX`

### Plugs

`plugs/<LCSC>.toml`, the room a mated plug takes up, added by
`kforge board step`:

- `lcsc` and `mpn`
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

`parts/<LCSC>.toml`:

- `lcsc`, and `mpn` where known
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
numbers: the fact is for one LCSC number, so one package.

Where the datasheet gives a minimum after DC-bias derating ("effective
capacitance"), the cap rule carries it as `effective_uf`, beside the
nominal `min_uf`. Use the same number for both when the datasheet gives
only the effective one. Say "effective" in the `why`.

### DC-bias curves

`bias/<LCSC>.toml`:

- `mpn` and `source`: the manufacturer's own data for that exact part
  number, with where to find it again (a product page's URL, a
  characteristic file), its test conditions and the date it was fetched
- `points`: `[volts, uF]` pairs from 0 V up, read from numeric data where
  the manufacturer publishes it. Say so when a value was read off a plot.
  Never fill a curve from a similar part or a rule of thumb

Between two points kforge reads the straight line joining them. Past the
last point it guesses nothing: the gate says the curve stops short.

### Mating parts

`mating/<LCSC>.toml`:

- `mpn` and `source`: the datasheet or drawing that shows what goes into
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
