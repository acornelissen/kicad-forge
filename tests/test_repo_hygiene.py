"""What the repository itself must not carry.

A file in the repository reaches every clone. Agent settings that
pre-approve a command approve it for everyone, unasked; a pointer into a
private tracker or a path on one machine means nothing anywhere else.
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The maintainer's tracker and the agent configuration that drives it. They
# sit in the maintainer's checkout and must never be committed: the tracker
# is private, and shared settings would run its hook in every clone.
_MAINTAINER_ONLY = (
    ".beads/",
    ".agents/",
    ".codex/",
    ".claude/settings.json",
    ".claude/settings.local.json",
    "CLAUDE.local.md",
)


def _tracked() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    # Not a git checkout, as an installed copy is not: nothing to hold.
    return listed.stdout.splitlines() if listed.returncode == 0 else []


def test_no_tracker_or_agent_settings_file_is_tracked():
    assert [name for name in _tracked() if name.startswith(_MAINTAINER_ONLY)] == []


def test_tracker_and_agent_settings_are_ignored():
    ignored = (ROOT / ".gitignore").read_text().splitlines()
    assert [name for name in _MAINTAINER_ONLY if name not in ignored] == []


# --- nothing that only works, or only means something, on one machine

# A path into somebody's home folder. `/home/user/` is the placeholder the
# footprint tests use for the very hazard FP-KLC looks for.
_HOME_PATH = re.compile(
    r"""/Users/[^/<\s"']+/ | /home/(?!user/)[^/<\s"']+/ | Path\.home\(\)\s*/\s*["']Development""",
    re.VERBOSE,
)


def _tracked_text_files():
    skip = ("uv.lock", "tests/test_repo_hygiene.py")
    files = []
    for name in _tracked():
        path = ROOT / name
        if name.startswith(skip) or not path.is_file():
            continue
        try:
            files.append((name, path.read_text()))
        except UnicodeDecodeError:
            continue  # an image
    return files


def test_no_tracked_file_names_a_path_in_someones_home_folder():
    found = [
        f"{name}:{n}: {line.strip()[:90]}"
        for name, text in _tracked_text_files()
        for n, line in enumerate(text.splitlines(), start=1)
        if _HOME_PATH.search(line)
    ]
    assert found == []


# KiCad's own footprint libraries, as the shipped facts use them. A fact's
# footprint names one of these or no library at all: a repo's own library
# name is that repo's business and never ships. Add a KiCad library here
# when a fact first needs it.
KICAD_LIBRARIES = {
    "Button_Switch_Keyboard",
    "Button_Switch_SMD",
    "Button_Switch_THT",
    "Buzzer_Beeper",
    "Capacitor_SMD",
    "Connector_FFC-FPC",
    "Connector_JST",
    "Connector_PinHeader_2.54mm",
    "Connector_USB",
    "Crystal",
    "Diode_SMD",
    "Inductor_SMD",
    "LED_SMD",
    "Package_DFN_QFN",
    "Package_SO",
    "Package_SON",
    "Package_TO_SOT_SMD",
    "RF_Module",
    "Resistor_SMD",
}


def test_a_shipped_fact_names_a_kicad_library_or_none():
    import tomllib

    facts = ROOT / "kforge" / "facts"
    wrong = []
    for path in sorted([*facts.glob("rotations/*.toml"), *facts.glob("lands/*.toml")]):
        footprint = tomllib.loads(path.read_text()).get("footprint", "")
        library, colon, _ = footprint.rpartition(":")
        if colon and library not in KICAD_LIBRARIES:
            wrong.append(f"{path.name}: {footprint}")
    assert wrong == []


def test_a_shipped_fact_cites_no_file_path_or_commit():
    """Where a fact was first recorded is worth saying; a path and a commit
    hash in a repo the reader cannot see are not."""
    cited = [
        path.name
        for path in sorted((ROOT / "kforge" / "facts" / "rotations").glob("*.toml"))
        if re.search(
            r'^imported_from = ".*(/|@[0-9a-f]{7})', path.read_text(), re.MULTILINE
        )
    ]
    assert cited == []


# --- no pointer into a tracker the reader cannot open

# An issue id from the private tracker this project grew up in: the repo's
# name, a dash, three letters or digits, perhaps a dot and a number. The
# workflow's checkout folder happens to fit the shape and is not one.
_TRACKER_ID = re.compile(
    r"kicad-forge-(?!src(?![0-9a-z]))[0-9a-z]{3}(?:\.\d+)?(?![0-9a-z-])"
)

# The same from the trackers of the boards kforge was proven on: a short
# prefix, a dash and three letters or digits, perhaps a dot and a number.
_BOARD_TRACKER_ID = re.compile(
    r"\b(?:iden|icarus|dip|mrbp)-[a-z0-9]{3}(?:\.\d+)?\b(?![a-z0-9-])"
)


def test_no_shipped_file_cites_an_issue_in_the_private_tracker():
    """A comment that says "see <id>" sends an outside reader nowhere. What
    the issue established belongs in the comment itself."""
    found = [
        f"{name}:{n}: {line.strip()[:90]}"
        for name, text in _tracked_text_files()
        for n, line in enumerate(text.splitlines(), start=1)
        if _TRACKER_ID.search(line) or _BOARD_TRACKER_ID.search(line)
    ]
    assert found == []
