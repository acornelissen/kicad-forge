# Roadmap

A summary for readers. Open work is tracked in the repository's issues.
This file drifts; the tracker doesn't.

## Where things stand

**Built and tested.** [dyad.ink Rev A](https://github.com/acornelissen/dyad.ink/tree/main/hardware/rev-a)
uses NextPCB for the boards and JLCPCB for the hinge flex. MRBP v3
uses JLCPCB assembly.

**Awaiting hardware tests.** [dyad.ink Rev B](docs/dyadink.md) uses a 30-contact
locking hinge connector. The boards are routed and quoted. The cable still
needs a retention test and a review of copper clearance at the lock notches.
ICARUS Rev A (PCBWay,
laser microvias, a kforge-written HDI stackup) is the first PCBWay and
HDI output and has not been checked in hardware yet.

What exists today:

- **Gates** for the schematic, layout and fab stages, plus live sourcing
  (SRC-LIVE) and harness freshness (HARNESS-SYNC). See [docs/gates.md](docs/gates.md) for
  the list.
- **Facts store** keyed by LCSC part number, with provenance: placement
  rotations, land patterns, and fab-house capability profiles for
  JLCPCB, PCBWay and NextPCB, with flex profiles for JLCPCB and NextPCB.
  Board repos can add an overlay.
- **Schematic:** `kforge sch render` runs a SKiDL circuit, or takes a
  KiCad or SKiDL netlist, and draws it as a
  readable schematic and proves it by a kicad-cli round trip.
- **Board operations,** all headless: `sync`, `stackup`, `place`
  (passives), `route` (Freerouting), `fanout`, `stitch`, `join`,
  `fixvias`, `widen`, `clean`, `unroute`, `labels`, `step`, `diff` and
  `fab`.
- **Starting a board:** `kforge new` writes a starter repo whose small
  board runs every stage and passes every gate as written.
- **Datasheet rules:** part facts state what a datasheet requires around
  a part, with the page, and SCH-DATASHEET holds every board to them.
- **A worked example:** `examples/qwiic-power` takes one board from an
  idea to a fab package, and a test rebuilds it from its circuit.
- **Where am I:** `kforge next` reads a repo and says which stage each
  board is at, what it found, and the commands and gate for the next one.
- **Reports:** BOM diffing, an interactive HTML BOM and placement
  viewer, per-layer visual board diffs, and a real-copper ampacity
  check.
- **Agent harness:** a Claude Code plugin with the skill, field
  notes and a hook against known mistakes, generated mise tasks, and a reusable GitHub Actions gate.

## Now: open source release

The release covers the whole pipeline, from idea to fab, not only the
half from schematic to fab that is proven today.

- **Part facts.** SCH-DATASHEET checks a circuit against each part's
  datasheet requirements, but a part needs a fact first and the store
  starts nearly empty. Facts for the parts the tutorial and reference
  boards use come next.
- **Placement for main parts:** the skill has the method, and PCB-PLACE
  holds each capacitor a datasheet asks for to within reach of its pin.
  Still to come: thermal pads with no vias and stitching density. An
  automatic placer is not planned.
- **Toolchain:** one install path for KiCad's Python, SKiDL, Freerouting
  and Java, all checked by `kforge doctor`.
- **Distribution:** PyPI, a Claude Code plugin with a marketplace, and
  tagged releases so the CI workflow can be pinned.
- **Proof:** the proven boards published as reference boards with case
  studies. The tutorial board's full rebuild runs wherever Freerouting
  is installed; CI checks the committed board but does not yet route it.
- **Project hygiene:** CONTRIBUTING and SECURITY files, and a review
  rule for contributed facts (a wrong rotation costs someone a board).

## Later

- Controlled-impedance and stackup verification, extending FAB-STACKUP.
- Multi-supplier sourcing beyond JLCPCB. Open question: the
  facts store keys on LCSC part number, and going multi-supplier
  properly probably means keying on MPN. Decide that on purpose, not as
  a side effect of a second adapter.
- Part lifecycle and stock-depth risk, after multi-supplier sourcing.
- Test-point coverage for bed-of-nails testing (deferred).
- Deeper thermal analysis, building on the copper-fill model. It's a
  project of its own, not a gate.

## Not planned

- Live in-editor features such as search or DRC as you type. kforge is
  a batch CLI that approves or refuses.
- Panelization itself. FAB-PANEL checks readiness and FAB-TABS a
  panel's snap-off tabs; existing tools do the panelizing well.
- IPC-2581 and ODB++ export fidelity, which KiCad now handles upstream.
