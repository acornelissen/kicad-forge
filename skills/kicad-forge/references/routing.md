# Routing

`board route` and the commands that prepare for it and finish after it.
Notes from real boards are in `notes-routing.md`: read them before the
first route of a board.

## Autorouting

`kforge board route --pcb board.kicad_pcb [--passes 20]` exports a Specctra
DSN, routes it with Freerouting 2.4 headless (Java 25: set KFORGE_JAVA, jar
from KFORGE_FREEROUTING_JAR or ~/.cache/kforge/freerouting-2.4.1.jar), imports
the session and refills the zones. It replaces all existing routing. Set
net classes (track width, clearance) in the .kicad_pro first: the router
takes widths from them. Review power loops and fine-pitch escapes by hand.

`kforge board route --pcb board.kicad_pcb --net EN --net USB_DP` routes
only the nets named, for a finished board's last few. A named net with
nothing unconnected (by kforge's own connectivity, zones as last filled)
is left as it is and named in the output; when every named net is, the
router does not run. To re-route a whole net, `kforge board unroute --net`
it first. Of the rest, their unlocked
tracks and vias go first, their locked ones stay where they are (unlock
them first to have them re-routed), every other track and via is held
where it is, the outer pours are left out of the router's copy (they refill
afterwards), and of what the router brings back only those nets' copper
is kept. Another net still unrouted stays so, and the output names it. A full
re-route of a dense board tends to trade one set of leftovers for another;
this closes them without moving anything else. It does not go with
`--fresh`.

`kforge board fixvias --pcb board.kicad_pcb [--plane-net GND]` sizes every via
to its net class's via and moves any via in an SMD pad, that DRC names in a
spacing finding, or that would collide once grown where it is, to the nearest spot whose ring clears every SMD pad and
that KiCad's DRC would pass, re-joining its tracks. kforge picks the spot from
the board file with the rules KiCad applies to a via: copper and hole
clearances (net classes, local and custom rules), hole to hole, the board
edge and rule areas that forbid vias; `--clearance`, if given, is a floor
on the copper clearances. A via that finds no spot keeps its size and is
reported. DRC decides which vias are wrong, never
kforge's own single clearance (that moved 83 good vias once). It runs on
KiCad 10 and 11. A stuck via on a plane net is removed and re-stitched.
Stitch also joins a stranded pad or track
end straight to nearby same-net copper before placing a new via.

`kforge board widen --pcb board.kicad_pcb --net VBAT --width 1.0` takes a
routed power net's tracks as wide as they fit, up to the width asked: each
track gets the widest 0.05 mm step KiCad's DRC would pass against other
nets' copper, holes, the edge and no-track areas, with the clearances KiCad
applies (net classes, local clearances, custom rules), and the stretch into
each pad stays no wider than the pad. kforge decides the widths from the
board file, so it runs on KiCad 10 and 11. A custom rule kforge cannot
settle for a track (whether it crosses a courtyard) counts as in the way.
KiCad's DRC has the last word (a track it flags, such as one whose refilled
pour necks, steps down again), pours are refilled, and it exits non-zero on
any finding or lost connection left.

`kforge board clean --pcb board.kicad_pcb` deletes every via DRC reports as
dangling, locked fanout vias included (KiCad's own cleanup skips locked ones).
`kforge board route` also tells Freerouting `(control (via_at_smd off))`, which
KiCad's export leaves unset, so it no longer drops vias inside SMD pads.

The router keeps copper the board's copper-to-edge clearance
(`min_copper_edge_clearance`) off the outline and every cutout. On its own,
Freerouting would keep 0.5 mm from the outline and only the default
clearance from a cutout, whatever the board asks. A custom
`edge_clearance` rule is not passed on. A pad on a net that sits closer to
the edge than that clearance (an edge connector, a part in a notch) cannot
be reached by the router. `route` names those pads after it runs. Lead each
one out of the band first with a locked stub (`kforge board fanout`, or by
hand), and give the stub a rule that lets it sit there.

On KiCad 11, route puts the export back into KiCad 10's form before
Freerouting reads it: existing tracks and vias as routing the router may
move (11 marks them protected), runs of tracks joined into paths, numbers
to six figures, zones as planes with their holes as windows, and no edge
keep-outs. The same board then routes the same on both. A locked track
always reaches the router fixed, also where KiCad joins it into one path
with unlocked ones.

After the router, route closes each pad still open on a net it routed
with one straight stub to the nearest point of a same-net track, if the
stub keeps every rule and KiCad's DRC finds nothing new on it, and only
across a gap too narrow for another track: from the pad's centre, its
half-extent plus a class-width track with its clearance on both sides plus
the target track's half width. A wider gap is routing space, and route
names the pad with the distance. Freerouting
2.4.1 cannot end a connection in the middle of an existing track, so such
a pad came back open every pass. The output lists each pad it closed
("closed with a straight stub") and each one it could not ("the router
could not close; lay it by hand").

Freerouting runs with nothing sent off the machine: `-da` turns off its
usage data, and its release check goes to a proxy on 127.0.0.1 that is
not there.

KiCad's export also drops a pad's own clearance (Pad Properties, Clearance
Overrides). `board route` passes it on: a pad on no net (a fiducial) becomes
a keep-out of the pad grown by its clearance, and a pad on a net gets a
clearance class of its own, so tracks keep that far from it. A pad whose
number its part repeats is not passed on; PCB-DRC still checks it.

`kforge board fanout --pcb board.kicad_pcb --ref U2 [--net VBUS] [--no-via]`
does before routing what a person does for a tight part: a locked stub off
each pad along its escape direction, at its net class's track width, ending
in a via of its net class's size, straight out where that fits and angled
away from the middle of the row where it does not (a dogbone). Each stub
and via is held to the board's own rules, as KiCad's DRC holds them;
`--width` gives one stub width for every net, and `--clearance` is a floor
on those rules. Freerouting keeps locked copper, `kforge board unroute` and
`route --fresh` leave it.

Stitch and fanout hold everything they add to KiCad's own DRC: a via or
track a spacing finding lands on is taken out again and reported.

The commands that write into the board they are given (`stitch`,
`fanout`, `join`, `unroute`, `clean`, `fixvias`, `widen`, `labels`) each
print what they changed and take `--dry-run`: the whole run, KiCad's DRC
included, on a copy that is thrown away, so it reports what the real run
would do and the board is not written. Use it before `unroute` or `clean`
on a board with routing you would not want to redo. `unroute` prints what
it removed and what it left: plain `unroute` keeps locked copper,
`--all` takes it too, and `--net` takes that net's, locked or not.
A `--net`, `--ref`, `--from` or `--to` the board does not have is
refused before anything runs: net names are matched exactly, sheet path
included (`/power/VBUS`, not `VBUS`).

`kforge board stitch --pcb board.kicad_pcb --net GND --net 3V3` finishes what
a router leaves: routers treat a plane net as connected by its plane and
never drop the via. kforge reads which copper of those nets is joined, as
KiCad's connectivity joins it, and takes every piece but the plane (the
one with the most pour) as stranded; KiCad's DRC only checks that reading,
and stitch refuses where the two disagree. From each piece's first pad or
track end, it places a via as near as KiCad's DRC would pass it
(the board's own clearances, hole, edge and no-via rules, as for fixvias;
`--clearance`, if given, is a floor on the copper clearances), its ring
clear of every SMD pad, with a short track, then a via in every outer pour
island that has none, and refills. It also puts a via of the pad's net at
the centre of each exposed pad on those nets that PCB-PLACE finds without
one (printed as "in exposed pads"; a pad narrower than the via is
reported, not filled), only on a board declared plugged and capped, as
for `--in-pad`; on any other it reports each such pad as unplaced. Each via and track is its own net's
class via and track width (`--track` sets one width for all). kforge picks every spot from the board
file, so it runs on KiCad 10 and 11.
It exits non-zero and names any target with no clear spot. DRC never names
a pad that is connected but far from the plane, such as a converter's ground
return reaching it through centimetres of pour: `--pad C13:2` gives such a
pad its own via beside it, and every other pad with that number too, such as
a U.FL's two ground pads (skipped if one is within `--have` mm), and
`--in-pad U1:41` puts a via at the centre of every pad with that number, an
exposed pad's thermal vias, on plugged and capped boards only.
