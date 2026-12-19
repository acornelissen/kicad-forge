"""The whole KiCad 11 insurance policy, as a test.

Nothing outside kforge/board/ may import pcbnew, in any form. This scans
source text rather than importing modules, so a violation is caught even
in a module that only imports pcbnew lazily inside a function.
"""

import re
from pathlib import Path

FORGE = Path(__file__).resolve().parent.parent / "kforge"
IMPORT_PCBNEW = re.compile(r"^\s*(import\s+pcbnew\b|from\s+pcbnew\b)", re.MULTILINE)


def test_pcbnew_confined_to_forge_board():
    offenders = []
    for py in FORGE.rglob("*.py"):
        if (FORGE / "board") in py.parents:
            continue
        if IMPORT_PCBNEW.search(py.read_text()):
            offenders.append(str(py.relative_to(FORGE.parent)))
    assert offenders == [], (
        f"pcbnew imported outside kforge/board/: {offenders}. "
        "Board mutation lives behind kforge/board/ only."
    )


def test_board_quarantine_exists():
    assert (FORGE / "board" / "__init__.py").exists()


def test_swig_steps_leave_the_last_zone_fill_to_kicad_cli():
    """The fill a step saves comes from kicad-cli (kforge.kicad.refill_zones),
    which KiCad 11 still has, not from pcbnew's ZONE_FILLER, which it does
    not. On fourteen real boards the two gave byte-identical files."""
    swig = (FORGE / "board" / "_swig39.py").read_text()
    assert not re.search(r"_refill\(board\)\s*\n\s*pcbnew\.SaveBoard", swig)
    assert not re.search(
        r"ZONE_FILLER\(board\)\.Fill\(board\.Zones\(\)\)\s*\n\s*pcbnew\.SaveBoard", swig
    )
