"""kforge new: a board repo that runs the whole pipeline from its first minute.

It writes a small, complete board - a power LED - with everything the
stages need: the circuit in SKiDL, an outline, placements, the fab house's
design rules, the tasks that run each step and the notes an agent reads
first. Each file is a starting point to edit, not a framework: nothing in
the new repo depends on having come from here.

It only writes files. Nothing is fetched and no tool is run, so it works
on a machine with neither KiCad nor SKiDL installed yet.
"""

from __future__ import annotations

import importlib.resources
import itertools
import json
import re
from pathlib import Path

from kforge import ForgeError, __version__
from kforge.board import FREEROUTING_SHA256, FREEROUTING_VERSION
from kforge.board.rules import (
    KICAD_DEFAULTS,
    TEXT_FLOOR_RULE,
    rule_floors,
    with_text_rule,
)
from kforge.facts import FabProfile, load_fab_profile
from kforge.harness.sync import sync_repo

# A name becomes file names and words in shell commands, so it is held to
# characters that need no quoting anywhere.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")

# Starter file -> where it lands in the new repo.
_FILES = {
    "kforge.toml.tmpl": "kforge.toml",
    "board.py.tmpl": "circuits/board.py",
    "place.toml.tmpl": "place.toml",
    "decisions.md.tmpl": "decisions.md",
    "golden.yaml.tmpl": "golden.yaml",
    "mise.toml.tmpl": "mise.toml",
    "CLAUDE.md.tmpl": "CLAUDE.md",
    "AGENTS.md.tmpl": "AGENTS.md",
    "README.md.tmpl": "README.md",
    "gitignore.tmpl": ".gitignore",
    "gate.yml.tmpl": ".github/workflows/kforge-gate.yml",
}

# The starter board: 30 x 20 mm, origin at its bottom-left corner.
_OUTLINE_MM = (30.0, 20.0)

# The new board's process: what decisions.md, kforge.toml and the stackup
# task all say. One weight and layer count picks the house's track class.
_COPPER_OZ = 1.0
_LAYERS = 2


def seed_rules(profile: FabProfile) -> dict[str, float]:
    """Design rules for a new board at this house: for each rule the house
    publishes a floor for, the stricter of that floor and KiCad's default.
    Never looser than KiCad's own, and never a number the house did not
    publish. The floors are the ones `kforge board rules` raises an existing
    board to and FAB-DFM checks; the one for text strokes goes in the
    .kicad_dru instead."""
    try:
        floors = rule_floors(profile, _LAYERS, _COPPER_OZ)
    except ForgeError as e:
        raise ForgeError(f"{e}, so kforge cannot set the new board's rules") from e
    return {
        rule: max(floor, KICAD_DEFAULTS[rule])
        for rule, (floor, _) in sorted(floors.items())
        if rule != TEXT_FLOOR_RULE
    }


def _rules_file(profile: FabProfile) -> str:
    """The new board's .kicad_dru: the house's floor for silkscreen text,
    held to text only, as `kforge board rules` writes it."""
    floor, _ = rule_floors(profile, _LAYERS, _COPPER_OZ)[TEXT_FLOOR_RULE]
    return with_text_rule("", max(floor, KICAD_DEFAULTS[TEXT_FLOOR_RULE]))


def _project(name: str, profile: FabProfile) -> str:
    """The new board's .kicad_pro: only the rules. KiCad fills in everything
    it does not find, and `kforge board sync` keeps a project file that is
    there before the board is."""
    return (
        json.dumps(
            {
                "board": {"design_settings": {"rules": seed_rules(profile)}},
                "meta": {"filename": f"{name}.kicad_pro", "version": 3},
            },
            indent=2,
        )
        + "\n"
    )


def _outline() -> str:
    """A rectangle of four LINEs on the OUTLINE layer, as board sync reads."""
    w, h = _OUTLINE_MM
    corners = [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h), (0.0, 0.0)]
    lines = ["  0", "SECTION", "  2", "ENTITIES"]
    for (x1, y1), (x2, y2) in itertools.pairwise(corners):
        lines += ["  0", "LINE", "  8", "OUTLINE"]
        lines += [" 10", f"{x1}", " 20", f"{y1}", " 30", "0.0"]
        lines += [" 11", f"{x2}", " 21", f"{y2}", " 31", "0.0"]
    lines += ["  0", "ENDSEC", "  0", "EOF"]
    return "\n".join(lines) + "\n"


def _usable(dest: Path) -> None:
    """Refuse a folder with anything in it but a .git: new never overwrites."""
    if not dest.exists():
        return
    if not dest.is_dir():
        raise ForgeError(f"{dest} exists and is not a folder")
    there = sorted(p.name for p in dest.iterdir() if p.name != ".git")
    if there:
        raise ForgeError(
            f"{dest} is not empty ({', '.join(there[:4])}"
            f"{', ...' if len(there) > 4 else ''}); kforge new only writes "
            "into a new or empty folder"
        )


def new_board(dest: Path, name: str | None = None, fab: str = "jlcpcb") -> list[Path]:
    """Write a starter board repo into `dest` and return the files written,
    relative to it."""
    dest = Path(dest)
    name = name or dest.resolve().name
    if not _NAME.fullmatch(name):
        raise ForgeError(
            f"{name!r} cannot be a board name: use letters, digits, - and _, "
            "starting with a letter or digit (--name sets it apart from the "
            "folder's)"
        )
    profile = load_fab_profile(fab)
    _usable(dest)

    tokens = {
        "__NAME__": name,
        "__FAB__": fab,
        "__FAB_NAME__": profile.name,
        "__FREEROUTING_VERSION__": FREEROUTING_VERSION,
        # The release this kforge is, which its workflow pins the repo to.
        "__KFORGE_TAG__": f"v{__version__}",
        "__FREEROUTING_SHA256__": FREEROUTING_SHA256,
    }
    starters = importlib.resources.files("kforge.scaffold").joinpath("files")
    contents = {
        f"{name}.kicad_pro": _project(name, profile),
        f"{name}.kicad_dru": _rules_file(profile),
        "outline.dxf": _outline(),
    }
    for source, target in _FILES.items():
        text = starters.joinpath(source).read_text()
        for token, value in tokens.items():
            text = text.replace(token, value)
        contents[target] = text

    for target, text in contents.items():
        path = dest / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    # The rules block and the gate tasks, as any board repo gets them.
    sync_repo(dest)
    return sorted(Path(t) for t in contents)
