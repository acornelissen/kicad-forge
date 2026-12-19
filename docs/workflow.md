# The pipeline, stage by stage

A board goes from an idea to a fab package in six stages: idea, parts,
schematic, board, routing and fab. At each stage you set the direction
and approve, the agent writes and decides, and kforge does the KiCad work
and checks the result. This page lists who does what at each stage and
which commands kforge runs there. For an overview, see the
[README](../README.md).

## Who does what

| Stage | You | The agent | kforge |
| --- | --- | --- | --- |
| Idea | Say what the board must do | Writes the brief and records each decision | `kforge decisions lint` keeps the decision log in order |
| Parts | Approve the choices | Picks parts against the brief | `kforge source search` gives live stock and price. The facts store holds rotations and land patterns |
| Schematic | Review the drawing | Writes a golden netlist from the datasheets: what must connect to what. Then writes the circuit in SKiDL | `kforge sch render --circuit` runs the SKiDL circuit, draws a readable `.kicad_sch` from its netlist, and proves it with a kicad-cli round trip. Then `kforge gate --stage sch` |
| Board | Draw the outline as DXF in any CAD tool | Places the anchor parts in a small TOML file | `kforge board sync` builds the `.kicad_pcb`: footprints, nets, outline, planes, keep-outs. `kforge board stackup` sets finish, copper and dielectrics. `kforge board rules` raises the design rules to the fab house's floor. `kforge board place` packs every unanchored two-pad part beside the pins it serves |
| Routing | Review power loops and tight escapes | Runs the steps and reads the findings | `kforge board route` runs Freerouting. Then `fanout`, `stitch`, `fixvias`, `widen` and `clean`, all held to KiCad's DRC. Then `kforge gate --stage layout` |
| Fab | Place the order | | `kforge board fab` writes gerbers, BOM and placement file in the house's own format. Then `kforge gate --stage fab` |

What each gate checks, and how to accept a finding, is in
[gates](gates.md).

## The circuit is Python

The agent writes the circuit in SKiDL. This is the regulator from the
[worked example](../examples/qwiic-power/README.md). Each part carries
its LCSC number, and every later check keys on it:

```python
# 3.3 V regulator, with the LCSC number every check keys on.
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

## Without an agent

You can enter at any stage and work without an agent. A board you drew
by hand in KiCad works with the gates, sourcing and fab output just the
same.

## Where a board is: `kforge next`

`kforge next` reads a repo and says, for each board, which stages are
done, what it found, and the commands and gate for the next stage. Use it
to pick work up again, whether you are the agent or a person back after a
month away.

- It only reads. It writes nothing, fetches nothing and does not run
  kicad-cli, so it is quick and works offline.
- It starts at the brief. A repo from `kforge new` stays there until the
  Brief in `decisions.md` says what the board must do.
- A board with no `decisions.md` or no golden netlist entered the
  pipeline further up. `kforge next` says so and does not send it back
  to the start.
- A board with no schematic named and none beside it stands alone, and
  goes on to its board stages. A schematic that kforge.toml names and
  that is not there holds the board until it is drawn.
- Each board gets a fab folder of its own: `fab/` beside a board alone
  in its folder, `fab/<board>/` for each of several boards that share
  one. `kforge board fab` refuses a folder that holds another board's
  package unless given `--force`.
- It measures where a board is, not whether it is right. The gate it
  names decides that.

`kforge next --json` gives the same answer as one JSON document, for an
agent; see [agents](agents.md).
