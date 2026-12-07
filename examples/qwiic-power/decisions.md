# qwiic-power: decisions

What this board must do, and every choice made on the way, in the order
it was made. Add a row when something is decided; never renumber. An open
question says where its answer will be written.

`kforge decisions lint decisions.md` checks the numbering and the open
questions.

## Brief

A small board that powers a chain of Qwiic (STEMMA QT) sensor boards from
a USB-C cable. It takes 5 V from any USB-C source, regulates it to 3.3 V,
and puts that on two Qwiic connectors with the I2C lines passed straight
through between them, so it can sit anywhere in a chain. A light shows
that 3.3 V is present. It carries no data over USB. It should be about
the size of a stamp, cost under a pound in parts, and be built and
assembled by JLCPCB ten at a time.

## Decisions

| # | Decision | Reasoning |
| --- | --- | --- |
| 1 | Built and assembled by JLCPCB: 2 layers, 1.6 mm, 1 oz copper, HASL | The house's standard process. `kforge.toml` and the board's stackup say the same |
| 2 | USB-C receptacle HRO TYPE-C-31-M-12 (C165948), with 5.1 k from each CC pin to ground | The cheapest 16-pin receptacle JLCPCB stocks, and kforge has its placement rotation measured. A USB-C source supplies 5 V only once it sees Rd on a CC pin; 5.1 k is the value the USB Type-C specification gives for Rd. One per CC pin, so either cable orientation works |
| 3 | USB D+, D- and SBU are left unconnected; the shell goes to ground | Power only, as the brief says |
| 4 | Regulator TLV75533PDBVR (C404027), SOT-23-5, fixed 3.3 V | 5.5 V maximum input covers USB's 5.25 V. Its datasheet asks for only two 1 uF capacitors, and kforge has both its rotation and its datasheet requirements as facts |
| 5 | 1 uF 0603 on the regulator's input and on its output (C15849) | TLV755P datasheet SBVS320D, Table 4-1 p3: 1 uF or larger required from IN and from OUT to ground. SCH-DATASHEET checks it |
| 6 | The regulator's EN pin is tied to its input | Always on: the board has no switch. The datasheet's EN is an input that must be driven (Table 4-1 p3) |
| 7 | Rated for 150 mA of 3.3 V, not the regulator's 500 mA | It drops 5.25 V to 3.3 V, so 150 mA is 0.29 W in a SOT-23-5. At the datasheet's 231 C/W (section 5.4 p5, JEDEC board) that is a 68 C rise, about 93 C at the junction in a 25 C room, under the 125 C limit. 500 mA would be 0.98 W. A Qwiic chain of sensors draws a few tens of mA |
| 8 | Two JST SH 4-pin connectors (C160404), pins 1 GND, 2 3V3, 3 SDA, 4 SCL | The Qwiic pin order. SDA and SCL run from one connector to the other and nowhere else |
| 9 | No I2C pull-ups on this board | Every Qwiic sensor board carries its own; a second pair here would halve the bus pull-up for no gain |
| 10 | Power light: red 0603 LED (C965799) through 1 k (C21190) from 3V3 | About 1 mA at the LED's 2.3 V: visible, and nothing against the budget in row 7 |
| 11 | Board 24 x 18 mm, USB-C on the left edge, one Qwiic connector on the top edge and one on the bottom | The connectors set the size. Cables leave in three directions and do not fight each other |
| 12 | Three 1 mm fiducials on the front, not in a line, each at least 3.85 mm from every edge | A placement machine finds the board by them and corrects for position, rotation and stretch. JLCPCB's Standard assembly needs them and its Economic assembly does not, so with them either can build the board. 3.85 mm from a fiducial's centre to the board edge is the larger of the two figures JLCPCB publishes. They are not bought or placed, so they are out of the BOM. FAB-FIDUCIAL checks there are three |

## Open

- Should the board carry mounting holes? Not for the first ten; revisit in `decisions.md` if it is ever fixed into a case.
