"""qwiic-power: the circuit, in SKiDL.

This is the source of the design. The .kicad_sch files are drawn from it
(`mise run capture`); change the circuit here, never in a drawn sheet.

USB-C in, 3.3 V out on two Qwiic connectors, I2C passed through. Each
choice is a numbered decision in decisions.md.
"""

import builtins
import sys

import skidl
from skidl import KICAD10, Net, Part, generate_netlist, set_default_tool
from skidl.part import default_empty_footprint_handler

set_default_tool(KICAD10)
NC = builtins.NC  # SKiDL publishes this through builtins, not its module


def _footprint_check(part):
    # A power flag is drawn and never placed, so it alone has no footprint.
    if not part.ref.startswith("#FLG"):
        default_empty_footprint_handler(part)


skidl.empty_footprint_handler = _footprint_check


def part(lib, name, *, ref, value, footprint, lcsc):
    """A part with the fields the fab buys and places by. The LCSC number is
    what `kforge source search` checks stock for and what a placement
    rotation and a datasheet fact are recorded against."""
    # A fixed tag keeps the drawn schematic identical from run to run.
    p = Part(lib, name, ref=ref, value=value, footprint=footprint, tag=ref)
    p.fields["LCSC"] = lcsc
    return p


def resistor(ref, value, lcsc):
    return part("Device", "R", ref=ref, value=value, lcsc=lcsc,
                footprint="Resistor_SMD:R_0603_1608Metric")  # fmt: skip


def capacitor(ref, value, lcsc):
    return part("Device", "C", ref=ref, value=value, lcsc=lcsc,
                footprint="Capacitor_SMD:C_0603_1608Metric")  # fmt: skip


def qwiic(ref):
    return part(
        "Connector_Generic_MountingPin",
        "Conn_01x04_MountingPin",
        ref=ref,
        value="Qwiic",
        lcsc="C160404",
        footprint="Connector_JST:JST_SH_SM04B-SRSS-TB_1x04-1MP_P1.00mm_Horizontal",
    )


def power_flag(ref):
    # A net fed only through a connector has no driver ERC can see.
    return Part("power", "PWR_FLAG", ref=ref, tag=ref)


# Create each net once and pass the object around: two Net("GND") calls
# make GND and GND_1.
vbus, v3v3, gnd = Net("VBUS"), Net("3V3"), Net("GND")
cc1, cc2 = Net("CC1"), Net("CC2")
sda, scl, led_a = Net("SDA"), Net("SCL"), Net("LED_A")

# USB-C in (decisions 2 and 3).
j1 = part(
    "Connector",
    "USB_C_Receptacle_USB2.0_16P",
    ref="J1",
    value="USB-C",
    lcsc="C165948",
    footprint="Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12",
)
vbus += j1["VBUS"], power_flag("#FLG01")[1]
gnd += j1["GND"], j1["SHIELD"], power_flag("#FLG02")[1]
cc1 += j1["CC1"]
cc2 += j1["CC2"]
for unused in ("D+", "D-", "SBU1", "SBU2"):
    j1[unused] += NC

r1 = resistor("R1", "5.1k", "C23186")
r2 = resistor("R2", "5.1k", "C23186")
cc1 += r1[1]
cc2 += r2[1]
gnd += r1[2], r2[2]

# 3.3 V regulator (decisions 4 to 7). Pins as TLV755P Table 4-1, DBV.
u1 = part(
    "Regulator_Linear",
    "TLV75533PDBV",
    ref="U1",
    value="TLV75533PDBVR",
    lcsc="C404027",
    footprint="Package_TO_SOT_SMD:SOT-23-5",
)
c1 = capacitor("C1", "1uF", "C15849")
c2 = capacitor("C2", "1uF", "C15849")
vbus += u1["IN"], u1["EN"], c1[1]
v3v3 += u1["OUT"], c2[1]
gnd += u1["GND"], c1[2], c2[2]
u1["NC"] += NC

# Two Qwiic connectors, I2C straight through (decisions 8 and 9).
j2, j3 = qwiic("J2"), qwiic("J3")
for j in (j2, j3):
    gnd += j[1], j["MP"]
    v3v3 += j[2]
    sda += j[3]
    scl += j[4]

# Power light (decision 10).
r3 = resistor("R3", "1k", "C21190")
d1 = part("Device", "LED", ref="D1", value="RED", lcsc="C965799",
          footprint="LED_SMD:LED_0603_1608Metric")  # fmt: skip
v3v3 += r3[1]
led_a += r3[2], d1["A"]
gnd += d1["K"]

# Three fiducials for the placement machine (decision 12). A fiducial has
# no pins and is not bought: nothing connects to it and it has no LCSC
# number.
for ref in ("FID1", "FID2", "FID3"):
    fid = Part("Mechanical", "Fiducial", ref=ref, value="Fiducial", tag=ref,
               footprint="Fiducial:Fiducial_1mm_Mask2mm")  # fmt: skip
    fid.exclude_from_bom = True

# Stop here, before a netlist exists, on any pin that is neither wired nor
# marked NC: a forgotten pin should not get as far as a drawing.
open_pins = [
    f"{p.ref}:{pin.num} ({pin.name})"
    for p in builtins.default_circuit.parts
    for pin in p.pins
    if not pin.is_connected() and NC not in pin.nets
]
if open_pins:
    sys.exit("open pins, neither connected nor NC:\n  " + "\n  ".join(open_pins))

# No file name: kforge runs this in an empty folder and takes the one
# netlist it leaves there.
generate_netlist()
