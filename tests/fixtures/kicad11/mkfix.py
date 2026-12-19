"""Build placed-10.kicad_pcb with KiCad 10's pcbnew; placed-11 is that file
after KiCad 11's `kicad-cli pcb upgrade --force` (11.0.0-rc1).

    python3 mkfix.py placed-10.kicad_pcb          # KiCad 10's Python
    cp placed-10.kicad_pcb placed-11.kicad_pcb
    kicad-cli pcb upgrade --force placed-11.kicad_pcb   # KiCad 11

Two footprints: R1 on the front turned 90 degrees, and J1 flipped to the
back, turned 30 degrees, drawing a line on Edge.Cuts and naming a model.
"""

import sys

import pcbnew
from pcbnew import VECTOR2I
from pcbnew import FromMM as M

b = pcbnew.BOARD()
gnd = pcbnew.NETINFO_ITEM(b, "GND")
b.Add(gnd)


def seg(fp, x0, y0, x1, y1, layer, w=0.05):
    s = pcbnew.PCB_SHAPE(fp, pcbnew.SHAPE_T_SEGMENT)
    s.SetStart(VECTOR2I(M(x0), M(y0)))
    s.SetEnd(VECTOR2I(M(x1), M(y1)))
    s.SetLayer(layer)
    s.SetWidth(M(w))
    fp.Add(s)


def footprint(name, ref, value, pads, half, edge=False, model=None):
    fp = pcbnew.FOOTPRINT(b)
    fp.SetFPID(pcbnew.LIB_ID("test", name))
    fp.SetReference(ref)
    fp.SetValue(value)
    fp.SetAttributes(pcbnew.FP_SMD)
    hx, hy = half
    for x0, y0, x1, y1 in (
        (-hx, -hy, hx, -hy),
        (hx, -hy, hx, hy),
        (hx, hy, -hx, hy),
        (-hx, hy, -hx, -hy),
    ):
        seg(fp, x0, y0, x1, y1, pcbnew.F_CrtYd)
    if edge:
        seg(fp, -1, 0, 1, 0, pcbnew.Edge_Cuts, 0.1)
    for num, x, sx, sy in pads:
        p = pcbnew.PAD(fp)
        p.SetNumber(num)
        p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        p.SetShape(pcbnew.PAD_SHAPE_RECT)
        p.SetSize(VECTOR2I(M(sx), M(sy)))
        p.SetLayerSet(p.SMDMask())
        p.SetPosition(VECTOR2I(M(x), 0))
        if num == "1":
            p.SetNet(gnd)
        fp.Add(p)
    if model:
        m = pcbnew.FP_3DMODEL()
        m.m_Filename = model
        m.m_Offset = pcbnew.VECTOR3D(0.1, 0.2, 0)
        m.m_Rotation = pcbnew.VECTOR3D(0, 0, 90)
        fp.Add3DModel(m)
    b.Add(fp)
    return fp


r1 = footprint(
    "R_TURNED", "R1", "10k", [("1", -0.8, 0.8, 0.9), ("2", 0.8, 0.8, 0.9)], (1.5, 0.75)
)
r1.SetPosition(VECTOR2I(M(20), M(10)))
r1.SetOrientationDegrees(90)
j1 = footprint(
    "SLOT_BACK",
    "J1",
    "SLOT",
    [("1", -1.2, 1, 1.5), ("2", 1.2, 1, 1.5)],
    (2, 1),
    edge=True,
    model="${KIPRJMOD}/slot.step",
)
j1.SetPosition(VECTOR2I(M(30.5), M(12.25)))
j1.Flip(j1.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
j1.SetOrientationDegrees(30)

o = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_RECTANGLE)
o.SetStart(VECTOR2I(M(10), 0))
o.SetEnd(VECTOR2I(M(40), M(20)))
o.SetLayer(pcbnew.Edge_Cuts)
o.SetWidth(M(0.1))
b.Add(o)
t = pcbnew.PCB_TRACK(b)
t.SetStart(VECTOR2I(M(19.2), M(10)))
t.SetEnd(VECTOR2I(M(25), M(10)))
t.SetWidth(M(0.25))
t.SetLayer(pcbnew.F_Cu)
t.SetNet(gnd)
b.Add(t)
b.Save(sys.argv[1])
