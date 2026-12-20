"""Build zones-10.kicad_pcb with KiCad 10's pcbnew; zones-11 is that file
after KiCad 11's `kicad-cli pcb upgrade --force` (11.0.0-rc1).

    python3 mkzones.py zones-10.kicad_pcb          # KiCad 10's Python
    cp zones-10.kicad_pcb zones-11.kicad_pcb
    kicad-cli pcb upgrade --force zones-11.kicad_pcb   # KiCad 11

Two footprints that own zones: U1 on the front turned 30 degrees, and U2
flipped to the back, turned 90. Each has a GND pad, a rule area beside it
that refuses footprints, tracks and vias, and a copper zone round the pad,
filled. KiCad 11 writes the zones' outlines in the footprint's frame and
their fills on the board.
"""

import sys

import pcbnew
from pcbnew import VECTOR2I
from pcbnew import FromMM as M

b = pcbnew.BOARD()
gnd = pcbnew.NETINFO_ITEM(b, "GND")
b.Add(gnd)


def rect(owner, x0, y0, x1, y1):
    z = pcbnew.ZONE(owner)
    o = z.Outline()
    o.NewOutline()
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        o.Append(M(x), M(y))
    return z


def footprint(ref, x, y, turn, back):
    fp = pcbnew.FOOTPRINT(b)
    fp.SetFPID(pcbnew.LIB_ID("test", "OWNS_ZONES"))
    fp.SetReference(ref)
    fp.SetValue("Z")
    p = pcbnew.PAD(fp)
    p.SetNumber("1")
    p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
    p.SetShape(pcbnew.PAD_SHAPE_RECT)
    p.SetSize(VECTOR2I(M(1), M(1)))
    p.SetLayerSet(p.SMDMask())
    p.SetPosition(VECTOR2I(M(-3), 0))
    p.SetNet(gnd)
    fp.Add(p)
    # A keepout that refuses footprints, tracks and vias, beside the pad.
    k = rect(fp, 1, -1, 4, 2)
    k.SetIsRuleArea(True)
    k.SetDoNotAllowFootprints(True)
    k.SetDoNotAllowTracks(True)
    k.SetDoNotAllowVias(True)
    k.SetDoNotAllowZoneFills(False)
    k.SetDoNotAllowPads(False)
    k.SetLayer(pcbnew.F_Cu)
    k.SetZoneName("card")
    fp.Add(k)
    # A copper zone on the pad's net, around the pad.
    c = rect(fp, -4.5, -1.5, -1.5, 1.5)
    c.SetLayer(pcbnew.F_Cu)
    c.SetNet(gnd)
    c.SetZoneName("pad_pour")
    fp.Add(c)
    fp.SetPosition(VECTOR2I(M(x), M(y)))
    b.Add(fp)
    if back:
        fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
    fp.SetOrientationDegrees(turn)
    return fp


footprint("U1", 20, 15, 30, False)
footprint("U2", 40, 25, 90, True)
o = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_RECTANGLE)
o.SetStart(VECTOR2I(M(5), M(5)))
o.SetEnd(VECTOR2I(M(55), M(40)))
o.SetLayer(pcbnew.Edge_Cuts)
o.SetWidth(M(0.1))
b.Add(o)
filler = pcbnew.ZONE_FILLER(b)
b.BuildConnectivity()
zs = list(b.Zones()) + [z for f in b.GetFootprints() for z in f.Zones()]
filler.Fill(zs)
b.Save(sys.argv[1])
