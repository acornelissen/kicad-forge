"""Run a SKiDL circuit and hand back the netlist it wrote.

`kforge sch render --circuit board.py` is this, then the render. Before it,
every board repo carried its own script for the same four chores: run SKiDL
somewhere its log files can land, point it at KiCad's symbols, find the
netlist, then render.

The circuit needs no kforge convention. It runs in a new, empty folder with
kforge's own Python, and a plain `generate_netlist()` leaves `<script>.net`
there; the one netlist in that folder is the result. A folder that starts
empty is what makes "the one netlist" a fact rather than a guess.

The circuit is the board repo's own program and runs with the caller's
rights, exactly as `python board.py` would. kforge adds no sandbox.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from kforge import ForgeError
from kforge.sch.symbols import system_symbol_dir

# A circuit that has not finished in this long is stuck, not slow: a netlist
# for a few hundred parts takes seconds.
TIMEOUT_S = 600

# SKiDL probes for every KiCad version it knows as it is imported, and warns
# once for each one's missing variable. kforge works with KiCad 10 alone, so
# the lines about the others say nothing. A warning about KiCad 10 is kept.
_OTHER_KICAD = re.compile(
    r"^WARNING: KICAD(?!10_)\d*_SYMBOL_DIR environment variable is missing"
)

# What SKiDL leaves beside the netlist, worth keeping when a folder is asked for.
_KEPT = ("*.net", "*.log", "*.erc")


def _environment() -> dict[str, str]:
    env = dict(os.environ)
    symbols = system_symbol_dir()
    if "KICAD10_SYMBOL_DIR" not in env and symbols.is_dir():
        env["KICAD10_SYMBOL_DIR"] = str(symbols)
    return env


# Lines SKiDL prints on every run that say nothing about the circuit
# (6j4: a reader of a passing capture took them for errors). kforge reads
# footprints from the netlist, not SKiDL's footprint tables; a part whose
# reference starts with # (a power flag) has no footprint by design; a tag
# warning that points into Python's import machinery is about the module,
# not a part. SKiDL's totals are dropped with them: they would count lines
# no longer shown. Every line is still in the log `--out` keeps.
_NOTHING = (
    _OTHER_KICAD,
    re.compile(r"^WARNING: fp-lib-table file was not found\b"),
    re.compile(r"^(ERROR|WARNING): No footprint for [^/\s]+/#"),
    re.compile(r"^WARNING: Missing tag on .* instantiated at .*<frozen importlib"),
    re.compile(r"^INFO: \d+ (warnings|errors) found while generating netlist\.$"),
)


def _said(output: str) -> str:
    lines = [ln for ln in output.splitlines() if not any(r.match(ln) for r in _NOTHING)]
    return "\n".join(lines).strip()


@contextmanager
def built_netlist(circuit: Path, keep: Path | None = None) -> Generator[Path]:
    """Run `circuit` and yield its netlist's path, valid inside the block.

    Whatever the circuit prints is passed on. With `keep`, the netlist and
    SKiDL's log and ERC files are copied there, and the yielded path is the
    copy. Raises ForgeError if the circuit fails, hangs, or leaves no
    netlist or more than one.
    """
    circuit = Path(circuit).resolve()
    if not circuit.is_file():
        raise ForgeError(f"circuit not found: {circuit}")
    with tempfile.TemporaryDirectory(prefix="kforge-circuit-") as tmp:
        try:
            r = subprocess.run(
                [sys.executable, str(circuit)],
                cwd=tmp,
                env=_environment(),
                capture_output=True,
                text=True,
                check=False,
                timeout=TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            raise ForgeError(
                f"{circuit.name} was still running after {TIMEOUT_S} s; stopped it"
            ) from None
        said = _said(r.stdout + r.stderr)
        if said:
            print(said)
        if r.returncode != 0:
            hint = (
                "; SKiDL is not installed beside kforge: install kicad-forge[skidl]"
                if "No module named 'skidl'" in r.stderr
                else ""
            )
            raise ForgeError(f"{circuit.name} failed (exit {r.returncode}){hint}")
        netlists = sorted(Path(tmp).glob("*.net"))
        if len(netlists) != 1:
            found = ", ".join(n.name for n in netlists) or "none"
            raise ForgeError(
                f"{circuit.name} must leave one netlist in its working folder, "
                f"and left {found}. Call generate_netlist() with no file name; "
                "a path of its own puts the netlist where kforge cannot see it"
            )
        if keep is None:
            yield netlists[0]
            return
        keep = Path(keep)
        keep.mkdir(parents=True, exist_ok=True)
        for pattern in _KEPT:
            for f in Path(tmp).glob(pattern):
                shutil.copyfile(f, keep / f.name)
        yield keep / netlists[0].name
