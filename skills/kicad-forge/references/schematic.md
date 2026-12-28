# The schematic

Drawing a schematic from the circuit, and the few edits made to one as
text. Notes from real boards on KiCad's files and on SKiDL are in
`notes-kicad.md`.

## Drawing the schematic from the circuit

`kforge sch render --circuit circuits/board.py --out sch/ [--sym-lib
NAME=PATH] [--build build/]` runs a SKiDL circuit and draws what it
describes. The script runs with kforge's own Python (install
`kicad-forge[skidl]`) in a new empty folder, so SKiDL's log files never
land in the repo, and `KICAD10_SYMBOL_DIR` is set for it when nothing
else has (SKiDL's KiCad 10 tool reads it, on KiCad 11 too, where kforge
fills it from `KICAD11_SYMBOL_DIR`). End the script with a plain `generate_netlist()`: it leaves
`<script>.net` in that folder, and the one netlist there is what gets
drawn. A file name of your own puts the netlist where kforge cannot see
it, and the render refuses. A script that exits non-zero (an open-pin
check, say) stops the render. `--build` keeps the netlist and SKiDL's
log; without it neither is kept. Have a netlist already? Use
`--netlist board.net` in place of `--circuit`.

The script runs with no arguments. A repo with several boards gives
each its own entry file, `circuits/<board>.py`, that builds that one
board and calls `generate_netlist()`; the boards share the modules the
entry files import. The netlist takes the entry file's name, and the
sheets record it, so name the file after the board. Keep the entry files
in the same folder as those modules: SKiDL writes each part's `SKiDL
Line` field relative to the entry file, so moving them into a subfolder
rewrites that field on every part, and PCB-PARITY then fails the board
until it is synced again.

Either way it draws .kicad_sch files: one sheet per sheet
path, each pin on a short stub ending in a label, unused pins flagged
no-connect. It then exports the drawing's netlist with kicad-cli and
refuses unless connectivity and net names match the input. The output is
generated: change the circuit and re-render; kforge will not overwrite a
sheet it did not draw. A sheet you rename or drop in the circuit is
cleaned up: render deletes the sheets an earlier render of the same
netlist drew and this one does not, and names each. It never deletes a
hand-drawn sheet, or one drawn from a different netlist. A `power:PWR_FLAG` part is drawn as a flag and left
out of the round trip; any other power symbol is refused.

Add `--check` to the same command to ask whether the committed sheets
are still what the circuit draws, without writing anything: it exits 1
and names each sheet that differs in any byte, is missing, or is one the
circuit no longer has. Any difference fails, even one in the `SKiDL
Line` fields alone: a comment added to a module moves the line numbers,
and the sheets go stale with no change to the circuit (MRBP's root sheet
did, for five days). Put it in the repo's check task or CI; `kforge new`
writes it as `mise run capture:check`.

## Schematic text editing

Allowed, and validated by SCH-SUBUNIT. The one rule: parent is
`(symbol "Lib:Name")`, sub-units are `(symbol "Name_0_1")` with no
library prefix. Prefixed sub-units fail to load with no diagnostic; a
bare parent loads with silent pin loss (on KiCad 11 the whole part leaves
the netlist) - and ERC still passes. ERC
passing does not prove connectivity: SCH-NETCHECK asserts the netlist.
