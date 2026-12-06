"""Derives the T45 round-trip fixture from the IDEN45 corpus.

t45.net is `kicad-cli sch export netlist --format kicadsexpr` of
EnlargerTimerv6.0.kicad_sch, a real, shipped board. Its source path and
date lines are blanked so regeneration does not churn the diff.

t45_74HC125.kicad_sym is the one symbol T45 uses that is in no KiCad system
library: its project library is not in the corpus, so the copy cached in the
schematic's lib_symbols is lifted out, renamed from "74HC125:74HC125" back to
a library's bare "74HC125". Sub-unit names are already bare.

Run: uv run python tests/fixtures/render/build_t45.py
Needs the corpus checkout and kicad-cli. Commit the outputs with this script.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from kforge.kicad import kicad_cli
from kforge.sexpr import Node, Quoted, dump, parse

HERE = Path(__file__).parent
CORPUS = Path(os.environ["KFORGE_CORPUS"])  # an IDEN45 checkout
SCH = CORPUS / "KiCAD files/T45 Enlarger Timer/v6/EnlargerTimerv6.0.kicad_sch"


def main() -> None:
    out = HERE / "t45.net"
    subprocess.run(
        [
            kicad_cli(),
            "sch",
            "export",
            "netlist",
            "--format",
            "kicadsexpr",
            "-o",
            str(out),
            str(SCH),
        ],
        check=True,
        capture_output=True,
    )
    text = out.read_text()
    text = re.sub(r'\(source "[^"]*"\)', '(source "EnlargerTimerv6.0.kicad_sch")', text)
    text = re.sub(r'\(date "[^"]*"\)', '(date "")', text)
    out.write_text(text)

    cache = parse(SCH.read_text()).first("lib_symbols")
    sym = next(s for s in cache.all("symbol") if s.atom() == "74HC125:74HC125")
    sym.items[0] = Quoted("74HC125")
    lib = Node(
        "kicad_symbol_lib",
        [
            Node("version", ["20251024"]),
            Node("generator", [Quoted("forge_fixture")]),
            sym,
        ],
    )
    (HERE / "t45_74HC125.kicad_sym").write_text(dump(lib) + "\n")


if __name__ == "__main__":
    main()
