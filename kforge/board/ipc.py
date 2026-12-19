"""The KiCad 11 backend: board edits over KiCad's IPC API, headless.

kicad-cli api-server (KiCad 11 and later) opens the board without the GUI,
and kicad-python (kipy) talks to it. This backend carries out only
primitives: the edits of kforge.board.edits ("apply"), a Specctra DSN
export (kicad-cli's own, new in KiCad 11) and a Specctra session import.
A step that still runs its whole logic in pcbnew
(kforge/board/_swig39.py) is refused here, with what to do. Each step
moves over once kforge decides it itself.

kicad-python's headless support is in its 0.10 line, which is not on PyPI
yet; until it is, install it from the commit kforge's CI tests against
(.github/kicad-python.txt). KiCad 11 saves the board in its own format,
which KiCad 10 cannot open.
"""

from __future__ import annotations

from pathlib import Path

from kforge import ForgeError
from kforge.kicad import _run as _cli
from kforge.kicad import kicad_cli

# Steps this backend carries out. Any other is refused.
MODES = frozenset({"apply", "export_dsn", "import_ses"})
# The commands that run on KiCad 11 because of them, for kforge doctor.
COMMANDS = ("board unroute", "board clean", "board route")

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
        pcb = Path(plan["pcb"]).resolve()
        if mode == "export_dsn":
            _cli(["pcb", "export", "specctra", "-o", str(plan["dsn"]), str(pcb)])
            return {}
        try:
            from kipy import KiCad
        except ImportError as e:
            raise ForgeError(
                "kforge edits boards on KiCad 11 through kicad-python 0.10 or "
                "later, which is not installed; install the version in "
                "kforge's .github/kicad-python.txt"
            ) from e
        with KiCad(
            headless=True,
            file_path=str(pcb),
            kicad_cli_path=kicad_cli(),
            timeout_ms=_TIMEOUT_MS,
        ) as kicad:
            if mode == "import_ses":
                return import_ses(kicad, kicad.get_board(), plan["ses"])
            return apply(kicad.get_board(), plan["edits"])


def apply(board, edits: list[dict]) -> dict:
    """Carry out the edits on an open board and save it. Every item an edit
    names is looked up before any is changed."""
    items = {
        item.id.value: item
        for item in [*board.get_tracks(), *board.get_vias(), *board.get_zones()]
    }
    for e in edits:
        if e["op"] not in ("remove", "lock"):
            raise ForgeError(f"kforge cannot apply an edit of kind {e['op']}")
        missing = [u for u in e["uuids"] if u not in items]
        if missing:
            raise ForgeError(f"no track, via or zone {missing[0]} on the board")
    locked = []
    for e in edits:
        if e["op"] == "lock":
            for u in e["uuids"]:
                items[u].locked = e["locked"]
                locked.append(items[u])
    if locked:
        board.update_items(locked)
    doomed = [items[u] for e in edits if e["op"] == "remove" for u in e["uuids"]]
    if doomed:
        board.remove_items(doomed)
    board.save()
    return {"applied": len(locked) + len(doomed)}


def import_ses(kicad, board, ses: str) -> dict:
    """Apply a Specctra session to the open board and save it: KiCad
    deletes the unlocked tracks and vias and adds the session's, and keeps
    locked ones as they are. kicad-python 0.10 has the command but no
    method for it, so it is sent as its client sends any other."""
    from kipy.proto.board import board_commands_pb2

    cmd = board_commands_pb2.ImportSpecctraSession()
    cmd.board.CopyFrom(board.document)
    cmd.session_path = str(Path(ses).resolve())
    said = kicad._client.send(cmd, board_commands_pb2.ImportSpecctraSessionResponse)
    if said.skipped_count:
        raise ForgeError(
            f"KiCad could not place {said.skipped_count} of the router's items: "
            f"{said.report.strip()[-400:]}"
        )
    board.save()
    return {}
