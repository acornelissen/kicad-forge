"""Build router.kicad_pcb with KiCad 10's pcbnew and export it as the
router's input: router-10.dsn from pcbnew 10, router-11.dsn from KiCad 11's
kicad-cli (11.0.0-rc1).

    python3 mkdsn.py router.kicad_pcb router-10.dsn            # KiCad 10's Python
    kicad-cli pcb export specctra -o router-11.dsn router.kicad_pcb   # KiCad 11

A 30 x 20 mm outline with a 6 x 4 mm cutout, no project file (so KiCad's
default 0.5 mm copper-to-edge clearance), a GND zone on B.Cu over the
whole outline, a zone with no net on F.Cu, and a rule area on F.Cu that
refuses tracks.
"""

import sys

import pcbnew
from pcbnew import VECTOR2I
from pcbnew import FromMM as M

b = pcbnew.BOARD()
gnd = pcbnew.NETINFO_ITEM(b, "GND")
b.Add(gnd)


def edge_rect(x0, y0, x1, y1):
    o = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_RECTANGLE)
    o.SetStart(VECTOR2I(M(x0), M(y0)))
    o.SetEnd(VECTOR2I(M(x1), M(y1)))
    o.SetLayer(pcbnew.Edge_Cuts)
    o.SetWidth(M(0.05))
    b.Add(o)


def zone(x0, y0, x1, y1, layer, name):
    z = pcbnew.ZONE(b)
    o = z.Outline()
    o.NewOutline()
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        o.Append(M(x), M(y))
    z.SetLayer(layer)
    z.SetZoneName(name)
    b.Add(z)
    return z


edge_rect(0, 0, 30, 20)
edge_rect(12, 8, 18, 12)
zone(0, 0, 30, 20, pcbnew.B_Cu, "kforge:plane:GND").SetNet(gnd)
zone(20, 2, 28, 6, pcbnew.F_Cu, "bare")
k = zone(2, 2, 6, 6, pcbnew.F_Cu, "no-tracks")
k.SetIsRuleArea(True)
k.SetDoNotAllowTracks(True)
k.SetDoNotAllowVias(False)
k.SetDoNotAllowZoneFills(False)
k.SetDoNotAllowPads(False)
k.SetDoNotAllowFootprints(False)
b.Save(sys.argv[1])
if not pcbnew.ExportSpecctraDSN(pcbnew.LoadBoard(sys.argv[1]), sys.argv[2]):
    sys.exit("export failed")
