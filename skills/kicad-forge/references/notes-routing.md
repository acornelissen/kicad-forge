# Field notes: routing

Lessons from real board work. Where a gate or a command now covers one,
the note names it; the rest kforge does not enforce yet. Read
before routing a board.

## Routing

- **Adding a part to a routed board** (2026-11-07, one 0402 pulldown).
  `board place` with every existing placement TOML as `--anchors` packs only
  the new part. It did not see tracks then, and its first spot put a pad on
  a 0.5 mm F.Cu track; it now keeps a packed pad clear of every other net's
  track on its side.
  To route only the new connection, `board route --net NET` for each of
  its nets, then the layout gate. It does what used to be done by hand:
  hold every other track, drop what the router lays on other nets
  (Freerouting also lays plane-net and zero-length stubs), let go, refill.
- **A via lattice on the back walls in fine-pitch pins.** A face of LEDs
  with a through via per cathode, and the logic on the back (2026-11-03,
  a watch board, 149 px at 2.0 mm): with the vias placed as close to each
  IC's pads as clearance allowed, three 0.4 mm-pitch QFN pins sat in
  pockets of about 0.3 mm2 on B.Cu with no via site, and the router failed
  them on every pass. Keep generated vias a fan-out band off every IC's
  pads (0.40 mm beyond clearance left room for one track and a via).
  PCB-ESCAPE now fails a pad whose free region at its net's width holds
  no via site: run the layout gate before a long routing run.
- **Generated escapes wall in the pads they leave to the router.** Same
  board (ICARUS Rev B, 2026-11-04): a greedy search ran each displaced
  cathode out on F.Cu to a via site one at a time and left the ones with
  no site to the router. Three cathodes over the nRF's pin row shared one
  channel; whichever escaped first ran across the others' pads and sealed
  them, and the router reported "no path" to two of them for 120 passes.
  Re-ordering or reserving leads only moved the wall. What worked: after
  the search, flood-fill each pad left to the router; while one is sealed,
  hand the escapes bounding its region to the router as well, which
  negotiates them together. PCB-ESCAPE checks every pad its own net's
  copper does not yet cover, so it finds these too (LED99 and LED100 on
  the board before the fix, and nothing after).
- **Under an LED via lattice a QFN gets half its via sites; count them
  before routing.** Same board (2026-11-05). Counting legal 0.45/0.30 via
  centres (0.35 mm off any pad or face track, 0.58 mm between centres)
  packed within 1 mm of the nRF's courtyard, with only the face copper as
  obstacles: 79 on Rev A.2's routed main board (which used about 27), 35
  anywhere inside the 2.0 mm lattice. On standard vias the router stalled
  at 20+ nets in conflict there, layers 4 or 6. 0.35/0.15 vias in the pins
  nearly closed it but take the drill under 0.3 mm (JLCPCB's Kelvin test
  cliff). Moving the nRF into a via-free rim outside the array (board
  grown 34 to 38 mm) doubled the real count, 22 to 42. `kforge board
  escape-report --pcb B --via 0.45 --clearance 0.13` now prints the count
  for every fine-pitch part in a second: run it after each placement
  change instead of routing for hours, and expect trouble under 1.5x. Also: judge a grid router's last few conflicts in
  KiCad DRC, not on its grid; two 1-cell "conflicts" there were clean.
- **Unrouted nets around fine-pitch parts are usually via size, not layer
  count.** 0.6/0.7 mm vias can't escape a 0.4 mm pitch QFN. Going to
  0.45 mm / 0.25 mm drill vias, 0.15 mm clearance (JLC-safe), plus GND
  stitching vias at the MCU exposed pad cut unrouted nets from 42 to 14.
  Adding plane layers barely moved it. Align the global DRC minimums too.
- Hand-route switching nodes tight per the regulator datasheet; give power
  nets a pour or island instead of leaving them to the autorouter.
- **Size battery and supply paths before routing, not after** (2026-10-10,
  dyad.ink main and half-b). A "Power" class at 0.25 mm left each board's
  VBAT as one 0.25 mm, 35 mm track, about 70 mOhm on 1 oz, on a path the
  spec asks 1.5 A of. `kforge board widen` afterwards halved half-b's, but
  main's run sat in a 0.5 mm-pitch hinge bus and could not grow without
  moving its neighbours. Give such nets their own class at the width their
  current needs, and route them first.
- **A track wider than the pad it enters can tombstone a two-pad part**:
  that end heats faster in reflow. `kforge board widen` keeps the last
  stretch into each pad no wider than the pad's narrow side.
- **Use `kforge board route` for the Freerouting round trip.** A real route
  takes minutes, so run it in the background. `kicad-cli pcb export` has no
  Specctra target in KiCad 10, so there the trip goes through pcbnew
  (`ExportSpecctraDSN`, the router, `ImportSpecctraSES`); KiCad 11 exports
  with `kicad-cli pcb export specctra` and imports over its IPC API. The
  command does either. What it guards against, for anyone running the jar by hand:
  Freerouting 2.4.1 can leave a 0-byte SES without `--gui.enabled=false`
  (it logged "Saving", exited 0 and wrote nothing, 2026-11-08), so check
  the SES size and not the exit code; and it needs Java 25 (class file
  69), where Java 21 fails with `UnsupportedClassVersionError`. `kforge
  doctor` says which Java it found, and `kforge new` pins it in
  `mise.toml`.
- **A corner-placed connector's stock silk can cross a rounded outline
  corner** (2026-10-16, MRBP v3: the FPC footprint's pin-8 silk mark hit the
  R1 corner, DRC flagged it with `min_silk_clearance` 0, one re-route
  lost). PCB-SILK now refuses silk past the board's edge
  (`silk_edge_clearance`): run the layout gate when the parts are placed,
  before routing, and read it.
- **`kforge ampacity` reads a track that stops at a pad's edge as the pad's
  narrow side.** Run the track across the whole pad. The sweep stops at
  the net's farthest pad; when a branch runs on past the load, set
  `--r-max` so it ends at the load pad, or past it the sweep measures that
  branch (a 0.5 mm charger branch read as a 1.74 A VBAT bottleneck).
  For PCB-AMPACITY, name the load in kforge.toml (`[nets.VBAT] load =
  "U3"`) and the sweep stops at its nearest pad.
- **Freerouting won't stitch SMD pads to planes.** `kforge board stitch`
  does, and holds each via it adds to KiCad's DRC. A hand-written stitching
  pass must check collisions against rule areas, pads, vias **and tracks**:
  one that skipped tracks shorted 25 nets.
- **A via beside a pad is in it if its ring laps the pad** (2026-10-04,
  dyad.ink main). Stitch kept each 0.2 mm hole 0.05 mm clear of its pad,
  so 0.4 mm rings sat on C8 and C26. With zero mask expansion the pad's
  aperture opens onto the ring and the hole keeps a mask sliver narrower
  than fab registration. On a tented board, keep the whole ring off every
  SMD pad: PCB-VIAPAD now refuses it (key `ring`), and stitch and fixvias
  place and move vias by ring, not hole.
- **Routing through a filled pour splits it.** A fragment with no via or
  plated hole of its own is floating copper that still looks like ground;
  KiCad only says "Missing connection between items". PCB-DRC reports each
  as an unrouted connection on the pour's net, and `kforge board stitch`
  gives every outer-layer island of the nets it is given a via.
- **Re-routing a few nets on a finished board** (2026-10-03, dyad.ink main:
  an inductor moved beside its regulator displaced RTC_INT and a 3V3 feed).
  `kforge board route` without `--fresh` hands every unlocked track to the
  optimiser, which may move any of them, and the outer GND pours block it
  outright. `board route --net RTC_INT --net 3V3` now does the recipe that
  worked: everything else held, the outer pours left out of the router's
  copy, the named nets' copper kept, the pours refilled.
  Freerouting may still leave a net open in a congested pocket: it reported
  "29 unrouted" (plane pads, mostly) and KiCad's DRC showed the one real
  gap. Hand-route that one and let DRC judge.
- **KiCad's `connection_width` finding says where nothing is** (2026-10-04,
  dyad.ink main after a re-route: a 0.067 mm GND pour neck). kicad-cli's
  JSON and text reports give only the zone's own anchor point, and pcbnew's
  `WriteDRCReport` asserts headless. PCB-DRC now adds the position ("; at
  (x, y) mm", board coordinates) by re-running KiCad's own neck search
  (`kforge.model.necks`, ported from KiCad 10's connection-width check) on
  that net's copper. That one was a via 0.24 mm from a track, under the
  pour's 0.25 mm minimum; moving the via 0.15 mm cleared it.
- **Freerouting is deterministic, the board it reads is not** (2026-10-15,
  MRBP v3). The same DSN gives a byte-identical SES, but two runs of the
  same sync + hand route gave different routes: the DSN lists wires and
  zones in UUID order, and KiCad draws UUIDs at random (kforge's
  parts-keepout zones also came out in a different order each sync). Every
  kforge board step now seeds KiCad's id generator from the board file and
  the step, so the same sync gives the same board and the same route, and
  `board route` leaves part-only rule areas out of the router's input
  (KiCad exported them as copper keep-outs). Any change to the hand route
  still reshuffles the whole result, so expect to re-derive fixes.
- **Freerouting routes plane nets and necks them** (2026-10-15, MRBP v3,
  Freerouting 2.4.1). With In1/In2 typed power and poured, it still ran GND
  and V3V3 as tracks between pads, necked to 0.11 mm at fine-pitch pads
  (track_width errors). Drop its unlocked plane-net copper after the route
  and let the pours and `kforge board stitch` join the pads.
- **Two hand tracks on a plane layer can fence an island** (2026-10-15,
  MRBP v3). Two In2 tracks crossing under a QFN, with vias at both ends
  0.8 mm apart, closed off the strip between them; the filler dropped it
  and the one V3V3 via inside (an IOVDD pin) hung. DRC only says the pad
  and the plane are unconnected. PCB-PLANE now refuses a via on a plane's
  net that misses the plane's main fill, on a layer `kforge.toml` declares
  a plane.
- **Removing a part from a routed board: its copper changes net, it does
  not go** (2026-10-18, MRBP v3: status LED D2 + R20 taken out after
  routing). `kforge board sync` deletes the footprints, but the tracks stay.
  A track between two removed pads keeps the dead net's name (LED_A); a
  track from a removed pad to a pad that stays (the MCU's GPIO) is re-netted
  to that pad's new `unconnected-(U1-GPIO11-Pad15)` net, so deleting by the
  old net name (LED) finds nothing there. List the tracks by position before
  the sync, delete both names after it, refill, then run the layout gate.
  The rest of the route is untouched; no re-route needed for a removal.
- **The 0.25 mm plane pour starves a dense board** (2026-12-29, a 4-layer
  board with 0.10 mm tracks). `board sync --zone` pours at 0.25 mm clearance
  and 0.25 mm minimum width, so nothing filled between tracks routed at
  0.10 mm: a QFN-60's exposed pad had ground copper in 24% of the ring round
  it. A heat model put that pad 118 C over ambient at 0.59 W; re-poured at
  0.10 mm and joined solidly it was about 81 C, while nine vias in the pad
  were worth about 4 C. Set `[board.pour]` in kforge.toml (kforge up to
  0.10.0 has no such table: set the zone after the sync), and look at the
  ring round each exposed pad, not only at its via count.
- **A router that breaks ties by input order needs its input sorted**
  (2026-12-29). KiCad saves tracks in the order of their random UUIDs, so two
  builds of one board gave a home-made grid router the same copper in a
  different order, and different routes: one closed, one did not. Sort tracks
  and vias by content before routing, and check a shuffled input gives the
  same result.
- **A router does not know which capacitor belongs to which pin**
  (2026-12-29, ICARUS Rev B). It joins a net's pads in whatever order is
  cheapest, so a DRC-clean board had a boost's output capacitor 4.5 mm and
  two vias from its pin, and an nRF52's decoupling grounds about 20 mm from
  its exposed pad. PCB-PLACE passed both: it measures a straight line, on the
  supply side only. Lay each such link, supply and ground, as fixed copper
  before routing, and measure pin to capacitor through the real copper after.
