# A reader with two boards and a moving cable

[dyad.ink](https://dyad.ink/) opens like a book. The main board carries the
processor. Half B carries the battery and second display. Each revision has
both halves. The hinge cable carries power and signals between them.

| | Rev A | Rev B |
| --- | --- | --- |
| KiCad sources | [Assembled pair](https://github.com/acornelissen/dyad.ink/tree/rev-a.2/hardware) | [Reviewed pair](https://github.com/acornelissen/dyad.ink/tree/e23fa2764805a1258f46f20eb6aee0a52614d93e/hardware) |
| Main J6 to Half B J1 | 24 contacts, 1 mates with 24 | 30 contacts, 1 mates with 30 |
| Panel reset | Shared | Independent |
| Evidence | Assembled reader | Layout checks and a quote |

## Follow a contact through the hinge

For signal position *n*, the opposite position is *25 − n* on Rev A and
*31 − n* on Rev B. On Rev B, main pin 26 faces Half B pin 5. Both are
intentionally unused. The two lock contacts and two mounting pads are
grounded on each board and stay out of that numbering rule.

The [Rev B schematic notes](https://github.com/acornelissen/dyad.ink/blob/main/docs/schematic.md#37-hinge-connector-hingekicad_sch)
give the pin map. Compare it with the [trial flex](https://github.com/acornelissen/dyad.ink/blob/main/hardware/hinge-flex/hinge-flex-revb-22.6.kicad_pcb).
Several positions carry battery power on each board. The cable keeps
each conductor separate so a router cannot join them into a tree.

## How the Rev A order went

![dyad.ink, open](https://raw.githubusercontent.com/acornelissen/dyad.ink/main/docs/images/hero.png)

Rev A's main board and Half B were assembled by NextPCB from the
[`rev-a.2`](https://github.com/acornelissen/dyad.ink/tree/rev-a.2/hardware)
sources. The order went through with no DFM queries and no rotation
corrections, and both boards worked at bring-up without rework.

That clean order came after review, not from kforge alone. Five problems
were found before ordering. Four of them got past every gate kforge had
then, and each now has a check of its own:

| Found | What was wrong | Caught by | Check now |
| --- | --- | --- | --- |
| 2026-10-03 | Q1 had moved to another footprint, and its rotation fact no longer applied | `kforge board fab`, which refused it | FAB-ROT refuses it too: a fact holds only on the footprint it was measured on |
| 2026-10-04 | Stitching vias kept their holes 0.05 mm clear of C8 and C26, but their rings lapped onto the pads | Review | PCB-VIAPAD: a ring that reaches an SMD pad needs plugging and capping, like a via inside one |
| 2026-10-09 | Neither board had fiducials, though main carries a 0.4 mm-pitch DSBGA | NextPCB's DFM, at the quote | FAB-FIDUCIAL: a side with assembled SMD parts needs three |
| 2026-10-17 | C35 sat in front of the microSD socket's opening | Review | PCB-MATING: a socket, connector or receptacle keeps parts out of its path |
| 2026-10-17 | Two side switches' knobs stood 0.10 mm past an edge the panel V-cuts | Review | FAB-PANEL: a courtyard past the board edge is a finding |
| 2026-12-29 | Rev B's snap-off rails hung on 3 mm tabs, under JLCPCB's 5 mm for a tab with mouse bites | Review | FAB-TABS: a tab narrower than the house's minimum fails |

Rev B has not been ordered;
[its order review](https://github.com/acornelissen/dyad.ink/blob/main/docs/rev-b-order.md)
lists what still needs the supplier.

## Run the regression tests

From a kicad-forge checkout with [mise installed](install.md), run these
commands together. Git places the snapshots outside your working tree.
The tests use the PCB reader directly and need no KiCad installation.

```sh
boards=$(mktemp -d)
export KFORGE_DYADINK_A="$boards/rev-a"
export KFORGE_DYADINK_B="$boards/rev-b"
git clone --filter=blob:none --no-checkout https://github.com/acornelissen/dyad.ink.git "$KFORGE_DYADINK_B"
git -C "$KFORGE_DYADINK_B" checkout --detach e23fa2764805a1258f46f20eb6aee0a52614d93e
git -C "$KFORGE_DYADINK_B" worktree add --detach "$KFORGE_DYADINK_A" d0ff17498f1e4e66699a370ca17a191b35d2fca9
mise exec -- uv run --locked pytest -q tests/test_dyadink_corpus.py
```

The [tests](../tests/test_dyadink_corpus.py) check both four-layer stacks,
the connectors and their mirrored nets, then check the trial flex and
its two stiffeners. The older snapshot predates the current configuration
format. Use Rev B for the next step.

## Run every gate on Rev B

A second check runs all of kforge's gates on the reviewed Rev B pair, at
the fab stage, which takes in the schematic and layout gates too. This one
needs KiCad 10. It compares each gate's verdict, and the keys of its
findings, with [a reviewed snapshot](../tests/fixtures/reference/dyadink.json).
A change in what kforge says about a real board then fails CI until
someone looks at it. With `KFORGE_DYADINK_B` set as above:

```sh
mise exec -- uv run --locked pytest -q -m reference
```

The snapshot is a record, not a clean bill: at this commit Rev B still
fails SCH-DATASHEET, FAB-ROT and FAB-LAND, and half-b fails FAB-DFM on
one same-net gap: two 3V3 tracks 0.21 mm apart, under JLCPCB's 0.25 mm. Leaving those failures in the
snapshot is the point. After reviewing a changed verdict, rewrite the
snapshot with `uv run python tests/reference_board.py --update`. SRC-LIVE
and HARNESS-SYNC are not compared. The first reports what the supplier
has in stock that day, and the second follows kforge's own version
number.

## Which measurements travel with the part?

The tests load the two Hirose connector patterns and rotations from
kforge alone. They match the pad coordinates on both halves even though
the projects use different KiCad library names. A part number by itself
cannot establish which way a footprint was drawn.

The Rev B snapshot pins kicad-forge 0.5.3. Keep its local measurements
when reproducing that build. When upgrading to a version containing
the [shared measurements](facts.md), review the duplicate findings from
the gates before removing local copies. Compare each footprint, pad map
and placement origin. Keep board-specific measurements in the project.

## Check a layout

With KiCad 10 installed, keep the same shell and run the layout stage on
both Rev B boards. The explicit paths select one project at a time.

```sh
for board in main half-b; do
  base="$KFORGE_DYADINK_B/hardware/$board/$board"
  mise exec -- uv run --locked kforge gate --stage layout --repo "$KFORGE_DYADINK_B" \
    --sch "$base.kicad_sch" --pcb "$base.kicad_pcb"
done
```

Read the accepted findings alongside the [recorded reasons](https://github.com/acornelissen/dyad.ink/blob/main/kforge.overrides.toml).
For example, switches overhang the edge so the case buttons can reach
them. On Rev A the panel score ran under the switches. The Rev B
[order review](https://github.com/acornelissen/dyad.ink/blob/main/docs/rev-b-order.md)
calls for routed edges and review of the actual panel drawing.

The layout verdict includes the project's accepted exceptions. Supplier
approval of the flex notches, physical retention and repeated bending
remain separate checks.
