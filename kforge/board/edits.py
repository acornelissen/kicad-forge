"""Board edits as data: what a step decides, apart from what carries it out.

A step reads the board with kforge's own reader, decides what changes, and
hands the backend a list of edits to apply in one save (kforge.board's
"apply" mode). Each backend, pcbnew's SWIG bindings on KiCad 10 and
KiCad's IPC API on 11, needs only to carry out these few primitives, not
each step's whole logic: that is what lets one step move to KiCad 11
without the rest.

Items are named by KiCad's own uuid, which both backends can look up.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from kforge.model.from_pcb import _net, _net_names
from kforge.sexpr import Node, parse_file


@dataclass(frozen=True)
class Remove:
    """Delete the items with these uuids: tracks, arcs, vias, or zones (a
    rule area is a zone). Each must be on the board."""

    uuids: tuple[str, ...]


@dataclass(frozen=True)
class Lock:
    """Lock the tracks, arcs and vias with these uuids, or with
    locked=False let them go. Each must be on the board."""

    uuids: tuple[str, ...]
    locked: bool = True


Edit = Remove | Lock


def to_json(edits: Sequence[Edit]) -> list[dict]:
    out = []
    for e in edits:
        if isinstance(e, Remove):
            out.append({"op": "remove", "uuids": list(e.uuids)})
        else:
            out.append({"op": "lock", "uuids": list(e.uuids), "locked": e.locked})
    return out


@dataclass(frozen=True)
class Routed:
    """One track, arc or via on the board, as an edit names it."""

    uuid: str
    kind: str  # "segment", "arc" or "via"
    net: str  # "" when on no net, as pcbnew's GetNetname() gives it
    locked: bool
    # In nanometres, as KiCad counts: a via's centre, a track's two ends.
    at: tuple[int, int] | None = None
    ends: tuple[int, int, int, int] | None = None


def _nm(node: Node | None) -> tuple[int, int] | None:
    if node is None or len(node.atoms()) < 2:
        return None
    return round(float(node.atom(0)) * 1e6), round(float(node.atom(1)) * 1e6)


def routed_items(pcb: Path) -> list[Routed]:
    """Every track, arc and via on the board, in file order."""
    root = parse_file(Path(pcb))
    names = _net_names(root)
    out = []
    for item in root.items:
        if not isinstance(item, Node) or item.head not in ("segment", "arc", "via"):
            continue
        uuid = item.first("uuid")
        lock = item.first("locked")
        start, end = _nm(item.first("start")), _nm(item.first("end"))
        out.append(
            Routed(
                uuid=uuid.atom() if uuid is not None and uuid.atoms() else "",
                kind=item.head,
                net=_net(item.first("net"), names) or "",
                # (locked yes) in KiCad 10; a bare `locked` atom in older files.
                locked=(lock is not None and lock.atoms() == ["yes"])
                or "locked" in item.atoms(),
                at=_nm(item.first("at")) if item.head == "via" else None,
                ends=(*start, *end) if start and end else None,
            )
        )
    return out
