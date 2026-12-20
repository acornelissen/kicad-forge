"""Turn fields of fields-10.kicad_pcb away from their parts, in KiCad 10's
pcbnew. The four boards are sync's own output:

    # KiCad 10: a board of ../render/small.net, J1 and R1 turned 90, U1 on
    # the back turned 30; then this script
    kforge.board.sync(small.net, fields-10.kicad_pcb, placements={
        "J1": (5, 15, 90, "F"), "U1": (20, 15, 30, "B"), "R1": (30, 15, 90, "F")})
    python3 mkfields.py fields-10.kicad_pcb        # KiCad 10's Python
    # fields.net is small.net with J1's, U1's and R1's values changed
    cp fields-10.kicad_pcb fields-10-synced.kicad_pcb
    kforge.board.sync(fields.net, fields-10-synced.kicad_pcb)   # KiCad 10
    cp fields-10.kicad_pcb fields-11.kicad_pcb
    kicad-cli pcb upgrade --force fields-11.kicad_pcb           # KiCad 11
    cp fields-11.kicad_pcb fields-11-synced.kicad_pcb
    kforge.board.sync(fields.net, fields-11-synced.kicad_pcb)   # 11.0.0-rc1

The last sync is from before kforge checked the fields it keeps: it is
what KiCad 11.0.0-rc1 saves when sync updates the three parts.
"""

import sys

import pcbnew
from pcbnew import DEGREES_T, EDA_ANGLE, VECTOR2I
from pcbnew import FromMM as M

b = pcbnew.LoadBoard(sys.argv[1])
fps = {f.GetReference(): f for f in b.GetFootprints()}
j1, u1, r1 = fps["J1"], fps["U1"], fps["R1"]
# J1, turned 90: its reference reads level on the board, beside the part;
# its value is shown at 45 on the board.
j1.Reference().SetTextAngle(EDA_ANGLE(0, DEGREES_T))
j1.Reference().SetPosition(j1.GetPosition() + VECTOR2I(M(2), M(-3)))
j1.Value().SetTextAngle(EDA_ANGLE(45, DEGREES_T))
j1.Value().SetVisible(True)
# U1, on the back turned 30: its reference level on the board, its LCSC
# field shown at 45 to the part.
u1.Reference().SetTextAngle(EDA_ANGLE(0, DEGREES_T))
lcsc = u1.GetField("LCSC")
lcsc.SetVisible(True)
lcsc.SetTextAngle(EDA_ANGLE(30 + 45, DEGREES_T))
lcsc.SetPosition(u1.GetPosition() + VECTOR2I(M(1), M(1)))
# R1, turned 90: its reference level on the board, on the Fab layer.
r1.Reference().SetTextAngle(EDA_ANGLE(0, DEGREES_T))
r1.Reference().SetLayer(pcbnew.F_Fab)
b.Save(sys.argv[1])
