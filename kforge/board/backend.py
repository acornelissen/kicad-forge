"""Which KiCad carries out a board step, behind one interface.

kforge.board turns a request into a plan, a JSON-able dict, and a mode
naming the step. A backend carries the plan out against the board on disk
and returns the step's report. Board operations call select(), never a
backend directly, so a second backend can take steps over one at a time.

There is one backend today: SwigBackend, which runs _swig39.py in KiCad
10's own Python, the only place pcbnew's SWIG bindings exist. KiCad 11
removes them and edits boards over its IPC API instead (kicad-cli
api-server); until kforge has a backend for that, a board step on KiCad 11
is refused with what to do, before any search for pcbnew.
"""

from __future__ import annotations

import functools
import re
import subprocess
from typing import Protocol

from kforge import ForgeError
from kforge.kicad import kicad_cli


class BoardBackend(Protocol):
    name: str

    def run(self, plan: dict, mode: str) -> dict:
        """Carry out one step and return its report."""
        ...


class SwigBackend:
    """KiCad 10: the step runs in _swig39.py under KiCad's own Python."""

    name = "pcbnew (SWIG)"

    def run(self, plan: dict, mode: str) -> dict:
        from kforge.board import _run_swig

        return _run_swig(plan, mode)


@functools.lru_cache(maxsize=4)
def _major(cli: str) -> tuple[str, int] | None:
    try:
        r = subprocess.run(
            [cli, "version"], capture_output=True, text=True, check=False, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return None
    said = (r.stdout or "").strip()
    m = re.match(r"(\d+)\.\d+", said)
    if r.returncode != 0 or not m:
        return None
    return said.split()[0], int(m.group(1))


def kicad_major() -> tuple[str, int] | None:
    """(version, major) of the KiCad whose kicad-cli kforge runs, or None
    when there is none or it names no version. Asked once for each kicad-cli
    a run uses."""
    try:
        return _major(kicad_cli())
    except ForgeError:
        return None


def select() -> BoardBackend:
    """The backend for this KiCad. A KiCad whose version kicad-cli does not
    give is left to pcbnew, which says what is missing if it is."""
    found = kicad_major()
    if found is not None and found[1] >= 11:
        raise ForgeError(
            f"KiCad {found[0]} has no pcbnew Python bindings, and kforge's "
            "board commands need them until it drives KiCad's IPC API. Run "
            "board commands with KiCad 10 (KFORGE_KICAD_CLI and "
            "KFORGE_KICAD_PYTHON); kforge doctor says what it found"
        )
    return SwigBackend()
