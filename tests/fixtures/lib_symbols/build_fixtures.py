"""Derives the lib_symbols regression fixtures for the 2026-08-14 finding.

On 2026-08-14, hands-on experimentation against real KiCad 10.0.3
established that a hand-written symbol CAN be spliced into a .kicad_sch's
lib_symbols block and `kicad-cli sch export netlist` will load it and
resolve its pins correctly - PROVIDED the parent symbol is declared with
a library prefix, e.g. (symbol "phantomlib:ICARUS_TESTPART"), and its
sub-units are declared WITHOUT any prefix, e.g. (symbol
"ICARUS_TESTPART_0_1"). Four variants were probed against real kicad-cli;
this script freezes all four as committed fixtures so the finding can
never silently regress:

  good.kicad_sch                  - correct form: loads, pins resolve
  bad_prefixed_subunits.kicad_sch - sub-units ALSO prefixed: hard fails
                                     ("Failed to load schematic")
  bad_bare_parent.kicad_sch       - parent missing its prefix: loads
                                     CLEANLY, but the pins silently vanish
                                     from the exported netlist (no KiCad
                                     tool reports this - the hazard case)
  good_first_position.kicad_sch   - correct form, symbol moved to the
                                     first position in lib_symbols:
                                     ordering doesn't matter

The SYM (parent + two sub-units: ICARUS_TESTPART_0_1 with no pins,
ICARUS_TESTPART_1_1 with pin "1"=VDD and pin "2"=PHANTOM_OUT) and INST
(the U99 instance block, including its two (pin "1")/(pin "2") sub-blocks
and (instances ...) block) content below is copied verbatim from the
original hand-written blocks used in the 2026-08-14 experiment, not
reinvented. The only change from that experiment is that INST's UUIDs are
fixed literals here instead of `uuid.uuid4()`, so the generated fixtures
are byte-stable across regenerations.

seed.kicad_sch is a minimal, self-contained, valid schematic (version
20260306, one wire, empty lib_symbols, one sheet_instances block) built
fresh for this task - not copied from the archive, which pointed at an
absolute path in a different repo.

A second, unrelated library symbol (DECOY) is added to lib_symbols when
building `good`/`good_first_position` only. Without it, "moved to first
position" would be a no-op on a lib_symbols list of exactly one entry -
DECOY makes the reordering in good_first_position.kicad_sch a genuine
structural difference from good.kicad_sch, so the ordering-is-irrelevant
claim is actually exercised. DECOY is unreferenced by any instance and
correctly follows the same prefix convention (parent prefixed, sub-unit
bare) so it does not itself introduce a confound.

Run: python tests/fixtures/lib_symbols/build_fixtures.py
Writes the five fixtures into this directory. Commit the result alongside
this script - the script is provenance for how the fixtures were derived.
"""

from __future__ import annotations

import pathlib

HERE = pathlib.Path(__file__).parent

SEED_UUID = "c5f1aa7c-1c5e-413c-b32a-6a487d87b3a8"

SEED = f'''(kicad_sch
\t(version 20260306)
\t(generator "eeschema")
\t(generator_version "10.0")
\t(uuid "{SEED_UUID}")
\t(paper "A4")
\t(lib_symbols
\t)
\t(wire
\t\t(pts
\t\t\t(xy 50.8 50.8) (xy 76.2 50.8)
\t\t)
\t\t(stroke
\t\t\t(width 0)
\t\t\t(type default)
\t\t)
\t\t(uuid "5f3e9b7a-0000-4000-8000-000000000001")
\t)
\t(sheet_instances
\t\t(path "/"
\t\t\t(page "1")
\t\t)
\t)
\t(embedded_fonts no)
)
'''

# Verbatim from the 2026-08-14 experiment's SYM constant.
SYM = """\t\t(symbol "phantomlib:ICARUS_TESTPART"
\t\t\t(pin_names
\t\t\t\t(offset 1.016)
\t\t\t)
\t\t\t(exclude_from_sim no)
\t\t\t(in_bom yes)
\t\t\t(on_board yes)
\t\t\t(property "Reference" "U"
\t\t\t\t(at 0 5.08 0)
\t\t\t\t(effects
\t\t\t\t\t(font
\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t)
\t\t\t\t)
\t\t\t)
\t\t\t(property "Value" "ICARUS_TESTPART"
\t\t\t\t(at 0 -7.62 0)
\t\t\t\t(effects
\t\t\t\t\t(font
\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t)
\t\t\t\t)
\t\t\t)
\t\t\t(property "Footprint" ""
\t\t\t\t(at 0 0 0)
\t\t\t\t(effects
\t\t\t\t\t(font
\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t)
\t\t\t\t\t(hide yes)
\t\t\t\t)
\t\t\t)
\t\t\t(symbol "ICARUS_TESTPART_0_1"
\t\t\t\t(rectangle
\t\t\t\t\t(start -5.08 3.81)
\t\t\t\t\t(end 5.08 -5.08)
\t\t\t\t\t(stroke
\t\t\t\t\t\t(width 0.254)
\t\t\t\t\t\t(type solid)
\t\t\t\t\t)
\t\t\t\t\t(fill
\t\t\t\t\t\t(type background)
\t\t\t\t\t)
\t\t\t\t)
\t\t\t)
\t\t\t(symbol "ICARUS_TESTPART_1_1"
\t\t\t\t(pin power_in line
\t\t\t\t\t(at -7.62 0 0)
\t\t\t\t\t(length 2.54)
\t\t\t\t\t(name "VDD"
\t\t\t\t\t\t(effects
\t\t\t\t\t\t\t(font
\t\t\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t\t\t)
\t\t\t\t\t\t)
\t\t\t\t\t)
\t\t\t\t\t(number "1"
\t\t\t\t\t\t(effects
\t\t\t\t\t\t\t(font
\t\t\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t\t\t)
\t\t\t\t\t\t)
\t\t\t\t\t)
\t\t\t\t)
\t\t\t\t(pin output line
\t\t\t\t\t(at 7.62 0 180)
\t\t\t\t\t(length 2.54)
\t\t\t\t\t(name "PHANTOM_OUT"
\t\t\t\t\t\t(effects
\t\t\t\t\t\t\t(font
\t\t\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t\t\t)
\t\t\t\t\t\t)
\t\t\t\t\t)
\t\t\t\t\t(number "2"
\t\t\t\t\t\t(effects
\t\t\t\t\t\t\t(font
\t\t\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t\t\t)
\t\t\t\t\t\t)
\t\t\t\t\t)
\t\t\t\t)
\t\t\t)
\t\t)
"""

# Unrelated second library symbol, correctly formed (parent prefixed,
# sub-unit bare), used only to make "first position" a real reordering.
DECOY = """\t\t(symbol "decoylib:DECOY"
\t\t\t(pin_names
\t\t\t\t(offset 1.016)
\t\t\t)
\t\t\t(exclude_from_sim no)
\t\t\t(in_bom yes)
\t\t\t(on_board yes)
\t\t\t(property "Reference" "U"
\t\t\t\t(at 0 5.08 0)
\t\t\t\t(effects
\t\t\t\t\t(font
\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t)
\t\t\t\t)
\t\t\t)
\t\t\t(property "Value" "DECOY"
\t\t\t\t(at 0 -7.62 0)
\t\t\t\t(effects
\t\t\t\t\t(font
\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t)
\t\t\t\t)
\t\t\t)
\t\t\t(property "Footprint" ""
\t\t\t\t(at 0 0 0)
\t\t\t\t(effects
\t\t\t\t\t(font
\t\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t\t)
\t\t\t\t\t(hide yes)
\t\t\t\t)
\t\t\t)
\t\t\t(symbol "DECOY_0_1"
\t\t\t\t(rectangle
\t\t\t\t\t(start -2.54 2.54)
\t\t\t\t\t(end 2.54 -2.54)
\t\t\t\t\t(stroke
\t\t\t\t\t\t(width 0.254)
\t\t\t\t\t\t(type solid)
\t\t\t\t\t)
\t\t\t\t\t(fill
\t\t\t\t\t\t(type background)
\t\t\t\t\t)
\t\t\t\t)
\t\t\t)
\t\t)
"""

# Same structure as splice2.py's `inst`, with fixed (not random) UUIDs so
# the fixtures are byte-stable across regenerations.
INST = f"""\t(symbol
\t\t(lib_id "phantomlib:ICARUS_TESTPART")
\t\t(at 60.96 60.96 0)
\t\t(unit 1)
\t\t(exclude_from_sim no)
\t\t(in_bom yes)
\t\t(on_board yes)
\t\t(dnp no)
\t\t(uuid "a1a2a3a4-0000-4000-8000-000000000099")
\t\t(property "Reference" "U99"
\t\t\t(at 60.96 55.88 0)
\t\t\t(effects
\t\t\t\t(font
\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t)
\t\t\t)
\t\t)
\t\t(property "Value" "ICARUS_TESTPART"
\t\t\t(at 60.96 68.58 0)
\t\t\t(effects
\t\t\t\t(font
\t\t\t\t\t(size 1.27 1.27)
\t\t\t\t)
\t\t\t)
\t\t)
\t\t(pin "1"
\t\t\t(uuid "a1a2a3a4-0000-4000-8000-000000000001")
\t\t)
\t\t(pin "2"
\t\t\t(uuid "a1a2a3a4-0000-4000-8000-000000000002")
\t\t)
\t\t(instances
\t\t\t(project "seed"
\t\t\t\t(path "/{SEED_UUID}"
\t\t\t\t\t(reference "U99")
\t\t\t\t\t(unit 1)
\t\t\t\t)
\t\t\t)
\t\t)
\t)
"""


def _check_balance(name: str, text: str) -> None:
    """Same safety check splice2.py used: parens must net to zero."""
    bal = text.count("(") - text.count(")")
    if bal != 0:
        raise SystemExit(f"{name}: unbalanced parens (delta {bal})")


def seed_with(sym_block: str, inst_block: str, sym_first: bool) -> str:
    """Splice sym_block into lib_symbols (alongside DECOY) and inst_block
    before sheet_instances. sym_first controls ordering within
    lib_symbols."""
    if sym_first:
        lib_content = sym_block.rstrip("\n") + "\n" + DECOY.rstrip("\n")
    else:
        lib_content = DECOY.rstrip("\n") + "\n" + sym_block.rstrip("\n")
    sch = SEED.replace(
        "\t(lib_symbols\n\t)",
        "\t(lib_symbols\n" + lib_content + "\n\t)",
    )
    marker = "\t(sheet_instances"
    idx = sch.index(marker)
    return sch[:idx] + inst_block + sch[idx:]


good = seed_with(SYM, INST, sym_first=False)
good_first = seed_with(SYM, INST, sym_first=True)

# Variant derivations, exact per the task brief:
bad_prefixed = good.replace(
    '(symbol "ICARUS_TESTPART_0_1"', '(symbol "phantomlib:ICARUS_TESTPART_0_1"'
).replace('(symbol "ICARUS_TESTPART_1_1"', '(symbol "phantomlib:ICARUS_TESTPART_1_1"')

bad_bare = good.replace(
    '(symbol "phantomlib:ICARUS_TESTPART"\n', '(symbol "ICARUS_TESTPART"\n', 1
)  # parent line only; lib_id in the instance keeps its prefix

FILES = {
    "seed.kicad_sch": SEED,
    "good.kicad_sch": good,
    "bad_prefixed_subunits.kicad_sch": bad_prefixed,
    "bad_bare_parent.kicad_sch": bad_bare,
    "good_first_position.kicad_sch": good_first,
}


def main() -> None:
    for name, text in FILES.items():
        _check_balance(name, text)
        (HERE / name).write_text(text)
        print(f"{name}: balance ok, {len(text)} bytes")


if __name__ == "__main__":
    main()
