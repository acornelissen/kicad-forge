"""The KiCad 11 backend: board edits over KiCad's IPC API, headless.

kicad-cli api-server (KiCad 11 and later) opens the board without the GUI,
and kicad-python (kipy) talks to it. This backend carries out only the
primitive edits of kforge.board.edits ("apply"); a step that still runs
its whole logic in pcbnew (kforge/board/_swig39.py) is refused here, with
what to do. Each step moves over once kforge decides it itself.

kicad-python's headless support is in its 0.10 line, which is not on PyPI
yet; until it is, install it from the commit kforge's CI tests against
(.github/kicad-python.txt). KiCad 11 saves the board in its own format,
which KiCad 10 cannot open.
"""

from __future__ import annotations

from pathlib import Path

from kforge import ForgeError
from kforge.kicad import kicad_cli

# Steps this backend carries out. Any other is refused.
MODES = frozenset({"apply"})
# The commands that run on KiCad 11 because of them, for kforge doctor.
COMMANDS = ("board unroute", "board clean")

# A headless server loads KiCad's libraries before it answers.
_TIMEOUT_MS = 120_000


class IpcBackend:
    """KiCad 11: the step runs over the IPC API of a headless api-server."""

    name = "KiCad IPC API (kicad-cli api-server)"

    def run(self, plan: dict, mode: str) -> dict:
        if mode not in MODES:
            raise ForgeError(
                f"kforge board {mode} does not run on KiCad 11 yet: it still "
                "needs pcbnew, which KiCad 11 removed. Run it with KiCad 10 "
                "(KFORGE_KICAD_CLI and KFORGE_KICAD_PYTHON); kforge doctor "
                "says which steps run on KiCad 11"
            )
        try:
            from kipy import KiCad
        except ImportError as e:
            raise ForgeError(
                "kforge edits boards on KiCad 11 through kicad-python 0.10 or "
                "later, which is not installed; install the version in "
                "kforge's .github/kicad-python.txt"
            ) from e
        pcb = Path(plan["pcb"]).resolve()
        with KiCad(
            headless=True,
            file_path=str(pcb),
            kicad_cli_path=kicad_cli(),
            timeout_ms=_TIMEOUT_MS,
        ) as kicad:
            return apply(kicad.get_board(), plan["edits"])


def apply(board, edits: list[dict]) -> dict:
    """Carry out the edits on an open board and save it. Every item an edit
    names is looked up before any is changed."""
    routed = {item.id.value: item for item in [*board.get_tracks(), *board.get_vias()]}
    for e in edits:
        if e["op"] != "remove":
            raise ForgeError(f"kforge cannot apply an edit of kind {e['op']}")
        missing = [u for u in e["uuids"] if u not in routed]
        if missing:
            raise ForgeError(f"no track or via {missing[0]} on the board")
    doomed = [routed[u] for e in edits for u in e["uuids"]]
    if doomed:
        board.remove_items(doomed)
    board.save()
    return {"applied": len(doomed)}
