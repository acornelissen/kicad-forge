# From an idea to a schematic

The stages before a board exists: the brief, the blocks, the parts, the
golden netlist, the circuit, and a review. `kforge new` gives you a repo
with a file for each. Work them in this order and finish each before the
next: a part chosen before the brief is settled, or a circuit written
before its connections are stated, is work you will redo.

Each stage ends with a check. Where kforge has no check yet, this says
so, and the person's read of the result is the check.

## 1. The brief

`decisions.md` holds what the board must do and every choice made after.
Write the Brief section first, in plain words, and get these pinned down:

- What it does, and what would make it a failure.
- What it connects to: each connector, cable, sensor, radio or module.
- How it is powered: source, voltage range, current, battery or not.
- Size and shape, mounting holes, height limits, which side parts may go.
- Where it lives: temperature, moisture, vibration, safety.
- How many will be built, the cost target, and which house builds it
  (`kforge.toml`'s `fab`).

Ask the person; do not fill a gap with a guess. A question you cannot
answer yet goes under `## Open` as a bullet that says where its answer
will be written. A choice goes in the table as the next numbered row,
with its reason. Never renumber a row: other notes refer to it.

**Check:** `kforge decisions lint decisions.md` (numbering, and every
open question says where its answer will live). It checks the form, not
the content, so the person reads the Brief before you go on.
`kforge next` stays at `brief` while the Brief is the one `kforge new`
wrote, and moves on once it is replaced.

## 2. Blocks and the power tree

Before any part number, write down, as decisions:

- The blocks (power in, regulation, the processor, each interface) and
  what passes between them: which bus, which voltage, which direction.
- The power tree: each rail, what makes it, its voltage and the most it
  must supply, and everything that draws from it. Add the loads up. A
  rail with two sources, or with none, is a mistake to find now.
- Anything two blocks must agree on: logic levels, pull-up ownership on a
  shared bus, which side terminates a line, reset and boot behaviour.

Each block becomes one SKiDL module in stage 5.

**Check:** none in kforge yet. The person approves the blocks and the
power tree. Do not choose parts before they have.

## 3. Parts

For each block, choose the part, then record it in `decisions.md` with
its reason.

- **Read the datasheet, the real one.** Download it into `datasheets/`
  named by LCSC number. "Datasheets" in `notes-parts.md` says which hosts
  work and which lie. If it cannot be fetched, stop and ask the person
  for it. Read the pin table, the recommended circuit, the absolute
  maximum ratings and the land pattern.
- **Check it can be bought:** `kforge source search C25804`, or
  `kforge source search "10k 0603 1%"`. It shows stock, price at 100, and
  whether JLCPCB holds it as a Basic part (no loading fee) or Extended.
  Prefer Basic and deep stock. Print the date; stock moves.
- **Prefer a part kforge has measured:** `kforge facts show rotations`
  lists parts with a measured placement rotation. For JLCPCB assembly a
  part without one needs `kforge facts verify-rotation` before FAB-ROT
  will pass, so two otherwise equal candidates are not equal.
- **Every part gets an LCSC number and an MPN.** Rotations, stock and the
  BOM all key on the LCSC number. A part with none cannot be sourced or
  placed, and SRC-LIVE and FAB-ROT refuse it.
- **A part KiCad's libraries lack** goes in the repo's own library. Write
  its pins from the datasheet's pin table into a pin spec (TOML: `symbol`,
  `source` with the page, and `[pins]` with a type and name per number),
  then `kforge lib pins --lib lib/board.kicad_sym --spec pins/U3.toml`.
  Take a land pattern from the datasheet drawing, not from an EasyEDA
  import: see "Footprints and land patterns" in `notes-parts.md`, and
  `kforge facts generate-land` for two-pad chip parts.

- **Write the part's requirements as a fact** while the datasheet is
  open. For every part with more than two pins that is not a connector
  or a switch, `kforge.facts/parts/<MAKER>__<MPN>.toml` says what the
  datasheet requires around it (docs/facts.md says how the file is named):

  ```toml
  # kforge.facts/parts/TI__TPS7A0233PDQNR.toml
  manufacturer = "Texas Instruments"
  mpn = "TPS7A0233PDQNR"
  lcsc = "C2860046"
  source = "TI TPS7A02 datasheet SBVS277C (July 2019, revised September 2022)"
  verified_on = "2026-12-06"

  [[require]]
  pins = ["OUT"]
  cap = { min_uf = 1.0, to = "GND" }
  why = "C_OUT is 1 uF minimum: section 6.3 p5"

  [[require]]
  pins = ["EN"]
  held = { to = "GND" }
  why = "the EN pulldown lets go once EN has been high: Table 5-1 p3, 7.3.4 p19"
  ```

  A rule names pins of the part, by number or by the name its symbol
  gives them (a name several pins share covers each of them), and one of
  nine checks:

  - `cap = { min_uf = N, to = "PIN" }`: a capacitor of at least N uF from
    each pin to the net of the part's own PIN. Every such request needs a
    capacitor of its own, so four VDD pins asking for 100 nF need four.
    Add `max_uf` where the datasheet gives a maximum: it counts every
    capacitor between the two nets, since that is the load the pin sees.
    Add `together = true` where the minimum is for the capacitors added
    up (a supply's bulk capacitance), not for one of them.
  - `pull = { to = "PIN" }`: a resistor from each pin to the net of PIN.
    To the supply pin it is a pull-up, to the ground pin a pull-down.
    Where the datasheet gives the resistor's range, add it in ohms:
    `pull = { to = "VSS", min_ohm = 590, max_ohm = 5900 }` for a
    charger's current-programming resistor. Either limit may be left out.
  - `pullup = { ground = "VSS" }`: a resistor from each pin to a supply
    that is not a pin of this part, for an I2C line or an open-drain
    output pulled up to the host's rail. It passes on any net some part
    has a power pin on, other than the net of the part's own ground pin
    named here. Takes `min_ohm` and `max_ohm`.
  - `inductor = { to = "PIN", min_uh = 3.3, max_uh = 3.3 }`: an inductor
    from each pin to the net of PIN. Leave the limits out where the value
    depends on the design.
  - `series = { min_ohm = 27, max_ohm = 27 }`: whatever each pin goes to,
    it goes through one resistor of that value, with nothing else on the
    pin (USB data lines that need series termination). A pin left
    unconnected passes; add `connected = true` if it may not float.
  - `held = { to = "GND" }`: each pin is never left floating, for a pin
    whose own pull lets go (a "smart enable" pulldown that disconnects once
    EN has been high). It passes when another part drives the net (a pin
    typed output, bidirectional, tri-state or power), or when a resistor
    runs from it to the net of PIN, to a supply or to a driven net. A
    switch or connector alone does not hold it.
  - `connected = true`: each pin is wired to something.
  - `unconnected = true`: each pin is wired to nothing, for a pin the
    datasheet says not to connect. A pin the symbol leaves out passes.
  - `tied = "PIN"`: each pin is on the same net as PIN.

  A resistor's value is read from its Value field (`27R`, `4k7`, `5.1k`,
  `10K 1%`), and one within 1 % of a limit counts as on it.

  A requirement the datasheet states for one configuration only carries a
  condition, read from how the board is wired:

  ```toml
  [[require]]
  pins = ["SDA", "SCL"]
  when = { pin = "CS", tied = "VDD_IO" }
  pullup = { ground = "GND" }
  why = "CS high selects I2C, which needs pull-ups: p28"
  ```

  `when = { pin = "VBUS", connected = true }` is the other form (`false`
  for a pin left free). On a board where the condition does not hold the
  rule is set aside, and SCH-DATASHEET says how many were.

  PCB-PLACE later holds each `cap` to within 3 mm of its pin on the
  board. Where the datasheet states a minimum for a whole supply and not
  for each pin (a bulk capacitor on a rail with four pins), name one of
  the supply's pins and list the others: `cap = { min_uf = 2.7, to =
  "VSS", near = ["18", "30", "40"] }`. That one capacitor may then stand
  by any of them. Do not use `near` for per-pin decoupling.

  `to` and `tied` name a pin of the same part, never a net, so the fact
  fits any board. Every rule carries a `why` with the page. Write only
  what the datasheet states. If it asks for nothing around the part, say
  that: `nothing_required = "why, with the page"`. Check
  `kforge/facts/parts/` in kforge first: a part someone has already read
  needs no new fact.

  A fact in the repo for a part kforge already ships one for stands in
  for the shipped fact, and SCH-DATASHEET reports it as
  `fact:<MAKER>__<MPN>`. A part finds its fact by its Manufacturer and MPN
  fields, else by its LCSC number. Fields that point at different facts
  are refused as `unchecked:<ref>` until the wrong one is fixed; an MPN
  that disagrees with its LCSC number's fact is `identity:<ref>`.
  Delete the repo's copy when it asks for the same. When it differs on
  purpose (another revision of the datasheet, say), accept the finding
  with that reason.

**Check:** every part resolves in `kforge source search` with stock, and
each non-obvious choice has a row in `decisions.md` naming the datasheet
and page it rests on. SYM-KLC and FP-KLC check the repo's own libraries
at the schematic and layout gates. SCH-DATASHEET refuses a part with
more than two pins and no fact.

## 4. The golden netlist, before the circuit

`golden.yaml` states what must connect to what:

```yaml
version: 1
boards:
  blinky:
    nets:
      VBUS:   [J1:A4, J1:A9, U2:IN]
      I2C_SDA: [U1:SDA, J3:3, R4:1]
no_connect:
  blinky: [U1:17]
```

A member is `REF:PIN`, the pin by number or by its datasheet name.
`kforge.toml` names the file under `[golden]`, and `[golden.boards]` maps
a schematic to its board name when the folder name will not do.

Write it from the datasheets and the decisions, **never from the SKiDL**.
That is its whole value: it is a second, independent statement of the
design. The circuit and the golden file can only agree by both being
right or by the same mistake made twice by different routes. Copy one
from the other and it checks nothing. Put the datasheet figure or table
beside each group of nets as a comment.

Write a net here before you write it in the circuit. Cover every pin
whose connection the datasheet dictates: power and ground pins by
number, each decoupling capacitor at the pin it serves, enables, resets,
boot straps, bus pull-ups, feedback dividers, and every connector pin.

**Check:** SCH-GOLDEN, in `kforge gate --stage sch`. A member on a net it
was never listed for is a short and fails at once. A net not yet whole is
partial, which is progress while you capture sheet by sheet; FAB-GOLDEN
refuses anything still partial or missing before fab.
`kforge next` stays at `golden` until the file `kforge.toml` names
exists and lists nets for the board.

## 5. The circuit, in SKiDL

Read "SKiDL circuits" in `notes-kicad.md` first: each line there cost
someone a debugging session.

Layout that has worked on real boards:

- `circuits/board.py`: the entry point. It builds the nets, calls each
  block, checks for open pins, and ends in a plain `generate_netlist()`.
- `circuits/parts.py`: every part, chosen once, as a function that
  returns the SKiDL part with its value, footprint, LCSC number and MPN.
  Change a part here and nowhere else.
- One module per block (`power.py`, `mcu.py`, ...), each a function that
  takes the board's nets and wires its parts to them.

Rules:

- `set_default_tool(KICAD10)`, and add the repo's own library to
  `lib_search_paths[KICAD10]` if it has one.
- Give every part a fixed `tag` (its reference will do). An untagged part
  gets a random one, and the drawn schematic changes on every run.
- Create each net once and pass the object around. Two `Net("GND")`
  calls make `GND` and `GND_1`.
- Mark every unused pin NC, and fail before `generate_netlist()` on any
  pin that is neither connected nor NC. A script that exits non-zero
  stops the render, which is what you want.
- A net with no driver (GND, or a rail fed through a connector) needs a
  `power:PWR_FLAG` part, or ERC reports `power_pin_not_driven`.
- Name nets for what they carry (`I2C_SDA`, `VBAT_SW`), the same names
  the golden file uses.

**Check:** `kforge sch render --circuit circuits/board.py --out . --name
<board>` draws the schematic and proves by a kicad-cli round trip that
the drawing is connected like the netlist. Then `kforge gate --stage
sch`: SCH-ERC, SCH-NETCHECK, SCH-GOLDEN and SCH-SUBUNIT must all pass.

## 6. Review before the board

Passing SCH-ERC and SCH-GOLDEN means the circuit is the one you
described. SCH-DATASHEET then checks it is one the parts can work in: it
holds each part to the rules in its fact, and names the datasheet page
behind every finding. Fix the circuit, not the fact, unless the fact
misreads the datasheet.

It reads the netlist, so three things stay yours to check, citing the
page:

- **Values that depend on the design.** A feedback divider that sets the
  right voltage, a current-limit resistor, a crystal's load capacitors
  from the datasheet's formula.
- **The power tree as a whole.** Each rail has exactly one source and
  its loads sum to less than the source can give; nothing is run past an
  absolute maximum at the highest input voltage.
- **Both ends of an interface.** Logic levels, pin order at a connector,
  series and termination resistors, ESD protection where a cable
  arrives, and exactly one pull-up on a shared bus.

Where a capacitor sits is not in a netlist either: SCH-DATASHEET passes
a decoupling capacitor at the far end of the board. PCB-PLACE checks
that at the layout stage, from the same `cap` rules.

Write what you found as a dated row in `decisions.md`. Anything the
review adds or changes goes into `golden.yaml` first and then into the
circuit, so the fix is checked from then on. A requirement you found in
a datasheet that its fact lacks goes into the fact.

**Check:** `kforge gate --stage sch`, where SCH-DATASHEET must pass, and
the person's read of the three points above.

When the review is done, `kforge next` will point at the board stage.
