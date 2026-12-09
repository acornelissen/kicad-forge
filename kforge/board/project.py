"""The KiCad project file beside a board (.kicad_pro), where kforge keeps
what belongs to the board and that the board file cannot hold.

The board's design rules live there (kforge.board.rules). So does the
drawing frame `board sync` places by, as a text variable: KiCad keeps a
project's text variables through every save, and shows them in Board Setup,
where a board property set from Python is overwritten from the project the
next time the board is loaded.
"""

from __future__ import annotations

import json
from pathlib import Path

from kforge import ForgeError

# The drawing frame's origin on the board, "x,y" in nanometres as KiCad
# counts them.
FRAME = "KFORGE_FRAME_NM"


def read_project(pro: Path) -> dict:
    """The whole project file. A board with none gets the least KiCad
    accepts: it fills in everything it does not find."""
    if not pro.exists():
        return {"board": {}, "meta": {"filename": pro.name, "version": 3}}
    try:
        data = json.loads(pro.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ForgeError(f"{pro} is not a KiCad project file: {e}") from e
    if not isinstance(data, dict):
        raise ForgeError(f"{pro} is not a KiCad project file")
    return data


def write_project(pro: Path, data: dict) -> None:
    """Written as KiCad writes it, so nothing else in the file changes: a
    round trip of a project KiCad wrote is byte for byte."""
    end = "\n" if not pro.exists() or pro.read_text().endswith("\n") else ""
    pro.write_text(json.dumps(data, indent=2, ensure_ascii=False) + end)


def kept_frame(pcb: Path) -> list[int] | None:
    """The drawing frame recorded for this board, [x, y] in nanometres, or
    None when no sync has recorded one or it cannot be read."""
    pro = Path(pcb).with_suffix(".kicad_pro")
    if not pro.exists():
        return None
    try:
        stated = read_project(pro).get("text_variables", {}).get(FRAME, "")
        x, y = (int(n) for n in str(stated).split(","))
    except (ForgeError, ValueError, AttributeError):
        return None
    return [x, y]


def keep_frame(pcb: Path, frame: list[int]) -> None:
    """Record the drawing frame for this board, if it is not already."""
    if kept_frame(pcb) == list(frame):
        return
    pro = Path(pcb).with_suffix(".kicad_pro")
    data = read_project(pro)
    variables = data.get("text_variables")
    if not isinstance(variables, dict):
        variables = data["text_variables"] = {}
    variables[FRAME] = f"{int(frame[0])},{int(frame[1])}"
    write_project(pro, data)
