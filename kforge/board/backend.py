"""Which KiCad carries out a board step, behind one interface.

kforge.board turns a request into a plan, a JSON-able dict, and a mode
naming the step. A backend carries the plan out against the board on disk
and returns the step's report. Board operations call select(), never a
backend directly, so a second backend can take steps over one at a time.

SwigBackend runs _swig39.py in KiCad 10's own Python, the only place
pcbnew's SWIG bindings exist. KiCad 11 removes them and edits boards over
its IPC API instead (kicad-cli api-server): IpcBackend (kforge.board.ipc)
carries out the steps that have moved to primitive edits, and refuses the
rest with what to do.
"""

from __future__ import annotations

from typing import Protocol

from kforge.kicad import kicad_major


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


def select() -> BoardBackend:
    """The backend for this KiCad: IPC on KiCad 11 and later, which has no
    pcbnew, and pcbnew on KiCad 10. A KiCad whose version kicad-cli does not
    give is left to pcbnew, which says what is missing if it is."""
    major = kicad_major()
    if major is not None and major >= 11:
        from kforge.board.ipc import IpcBackend

        return IpcBackend()
    return SwigBackend()
