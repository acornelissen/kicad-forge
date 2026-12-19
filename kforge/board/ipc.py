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

import hashlib
import uuid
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
                seed = _seed(plan.get("seed_pcb") or pcb, plan.get("seed_step", mode))
                return import_ses(kicad, kicad.get_board(), plan["ses"], seed)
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


def _seed(pcb, step: str) -> str:
    """What the ids of a step's new items follow from: the board it starts
    from and the step, as KiCad 10's seeded run (_swig39._seed)."""
    digest = hashlib.sha256(step.encode())
    digest.update(Path(pcb).read_bytes())
    return digest.hexdigest()


def import_ses(kicad, board, ses: str, seed: str) -> dict:
    """Apply a Specctra session to the open board and save it: KiCad
    deletes the unlocked tracks and vias and adds the session's, and keeps
    locked ones as they are. kicad-python 0.10 has the command but no
    method for it, so it is sent as its client sends any other.

    KiCad gives what it imports random ids and writes items in id order,
    so two identical routes wrote two different boards. The imported items
    are put back with ids that follow from `seed` and their own content,
    which KiCad keeps when kforge names them."""
    from kipy.proto.board import board_commands_pb2

    def routed():
        return [*board.get_tracks(), *board.get_vias()]

    held = {item.id.value for item in routed()}
    cmd = board_commands_pb2.ImportSpecctraSession()
    cmd.board.CopyFrom(board.document)
    cmd.session_path = str(Path(ses).resolve())
    said = kicad._client.send(cmd, board_commands_pb2.ImportSpecctraSessionResponse)
    if said.skipped_count:
        raise ForgeError(
            f"KiCad could not place {said.skipped_count} of the router's items: "
            f"{said.report.strip()[-400:]}"
        )
    new = [item for item in routed() if item.id.value not in held]
    if new:
        board.remove_items(new)
        board.create_items(named(new, seed))
    board.save()
    return {}


def named(items: list, seed: str) -> list:
    """Copies of `items` with ids that follow from `seed` and what each
    item is (its content without its id); two items exactly alike are
    told apart by a count."""
    keyed = []
    for item in items:
        copy = item.clone()
        # Not what the item is: its own id, and the open board's, which
        # each api-server session draws afresh.
        key = copy.proto.__class__()
        key.CopyFrom(copy.proto)
        key.ClearField("id")
        if key.HasField("parent"):
            key.ClearField("parent")
        keyed.append((key.SerializeToString(deterministic=True), copy))
    keyed.sort(key=lambda k: k[0])
    seen: dict[bytes, int] = {}
    out = []
    for content, copy in keyed:
        n = seen[content] = seen.get(content, -1) + 1
        name = hashlib.sha256(seed.encode() + content + str(n).encode()).digest()
        copy.id.value = str(uuid.UUID(bytes=name[:16], version=4))
        out.append(copy)
    return out
