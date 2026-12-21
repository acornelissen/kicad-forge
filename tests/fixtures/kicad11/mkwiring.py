"""Build wiring.kicad_pcb with KiCad 10's pcbnew and export it as the
router's input: wiring-10.dsn from pcbnew 10, wiring-11.dsn from KiCad 11's
kicad-cli (11.0.0-rc1).

    python3 mkwiring.py wiring.kicad_pcb wiring-10.dsn          # KiCad 10's Python
    kicad-cli pcb export specctra -o wiring-11.dsn wiring.kicad_pcb  # KiCad 11

A 30 x 20 mm outline with one rounded corner, a part turned 30 degrees
with a rectangular and a rounded-rectangle pad, existing routing on three
nets (a chain of tracks, an arc, a width change, a locked track carrying
on from an unlocked one), a locked and an unlocked via, coordinates with
seven significant figures, a GND zone with a hole on B.Cu and a zone with
no net on F.Cu.

KiCad 11 names the file it read on the DSN's first line: that line of
wiring-11.dsn was changed from the container's path to the bare name.
"""

import sys

import pcbnew
from pcbnew import VECTOR2I
from pcbnew import FromMM as M

b = pcbnew.BOARD()
nets = {}
for name in ("GND", "SIG", "PWR"):
    nets[name] = pcbnew.NETINFO_ITEM(b, name)
    b.Add(nets[name])


def edge(x0, y0, x1, y1):
    s = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_SEGMENT)
    s.SetStart(VECTOR2I(M(x0), M(y0)))
    s.SetEnd(VECTOR2I(M(x1), M(y1)))
    s.SetLayer(pcbnew.Edge_Cuts)
    s.SetWidth(M(0.05))
    b.Add(s)


edge(0, 0, 27, 0)
a = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_ARC)
a.SetCenter(VECTOR2I(M(27), M(3)))
a.SetStart(VECTOR2I(M(27), M(0)))
a.SetArcAngleAndEnd(pcbnew.EDA_ANGLE(90, pcbnew.DEGREES_T))
a.SetLayer(pcbnew.Edge_Cuts)
a.SetWidth(M(0.05))
b.Add(a)
edge(30, 3, 30, 20)
edge(30, 20, 0, 20)
edge(0, 20, 0, 0)


def track(x0, y0, x1, y1, net, width=0.25, layer=pcbnew.F_Cu, locked=False):
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(VECTOR2I(M(x0), M(y0)))
    t.SetEnd(VECTOR2I(M(x1), M(y1)))
    t.SetWidth(M(width))
    t.SetLayer(layer)
    t.SetNet(nets[net])
    t.SetLocked(locked)
    b.Add(t)


def via(x, y, net, locked=False):
    v = pcbnew.PCB_VIA(b)
    v.SetPosition(VECTOR2I(M(x), M(y)))
    v.SetWidth(M(0.6))
    v.SetDrill(M(0.3))
    v.SetNet(nets[net])
    v.SetLocked(locked)
    b.Add(v)


fp = pcbnew.FOOTPRINT(b)
fp.SetReference("U1")
fp.SetValue("part")
b.Add(fp)
for num, (x, shape) in {
    "1": (-1.25, pcbnew.PAD_SHAPE_RECT),
    "2": (1.25, pcbnew.PAD_SHAPE_ROUNDRECT),
}.items():
    p = pcbnew.PAD(fp)
    p.SetNumber(num)
    p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
    p.SetShape(shape)
    p.SetSize(VECTOR2I(M(1.0), M(1.4)))
    if shape == pcbnew.PAD_SHAPE_ROUNDRECT:
        p.SetRoundRectRadiusRatio(0.25)
    ls = pcbnew.LSET()
    ls.AddLayer(pcbnew.F_Cu)
    p.SetLayerSet(ls)
    p.SetPosition(VECTOR2I(M(x), 0))
    fp.Add(p)
fp.SetPosition(VECTOR2I(M(15.13579), M(10.24681)))
fp.SetOrientationDegrees(30)
fp.Pads()[0].SetNet(nets["SIG"])
fp.Pads()[1].SetNet(nets["PWR"])

# SIG: a chain of three, then a wider track, then a locked one carrying on.
track(2, 2, 5.123456, 2, "SIG")
track(5.123456, 2, 7.5, 4.5, "SIG")
track(7.5, 4.5, 7.5, 8.23456, "SIG")
track(7.5, 8.23456, 9, 8.23456, "SIG", width=0.4)
track(9, 8.23456, 11, 9.5, "SIG", width=0.4, locked=True)
# A locked track carrying on from an unlocked one. pcbnew saves tracks in
# the reverse of the order they were added, so the locked one goes first.
track(16, 3, 18, 3, "SIG")
track(18, 3, 19.5, 3, "SIG", locked=True)
# An arc on PWR.
arc = pcbnew.PCB_ARC(b)
arc.SetStart(VECTOR2I(M(20), M(5)))
arc.SetMid(VECTOR2I(M(21.4142), M(5.5858)))
arc.SetEnd(VECTOR2I(M(22), M(7)))
arc.SetWidth(M(0.3))
arc.SetLayer(pcbnew.F_Cu)
arc.SetNet(nets["PWR"])
b.Add(arc)
track(22, 7, 22, 12.345678, "PWR", width=0.3)
# A locked chain on B.Cu, and the vias.
track(3, 15, 6, 15, "PWR", layer=pcbnew.B_Cu, locked=True)
track(6, 15, 8, 17, "PWR", layer=pcbnew.B_Cu, locked=True)
via(3, 15, "PWR")
via(8, 17, "PWR", locked=True)


def zone(rings, layer, net=None, name=""):
    z = pcbnew.ZONE(b)
    o = z.Outline()
    o.NewOutline()
    for x, y in rings[0]:
        o.Append(M(x), M(y))
    for hole in rings[1:]:
        o.NewHole()
        for x, y in hole:
            o.Append(M(x), M(y), -1, 0)
    z.SetLayer(layer)
    z.SetZoneName(name)
    if net:
        z.SetNet(nets[net])
    b.Add(z)


zone(
    [[(0, 0), (30, 0), (30, 20), (0, 20)], [(10, 5), (14, 5), (14, 9), (10, 9)]],
    pcbnew.B_Cu,
    "GND",
    "kforge:plane:GND",
)
zone([[(24, 14), (28, 14), (28, 18), (24, 18)]], pcbnew.F_Cu, name="bare")
b.Save(sys.argv[1])
if not pcbnew.ExportSpecctraDSN(pcbnew.LoadBoard(sys.argv[1]), sys.argv[2]):
    sys.exit("export failed")
