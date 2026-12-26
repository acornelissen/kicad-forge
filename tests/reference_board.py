"""Run kforge's gates on the public reference board and snapshot the verdicts.

The reference board is dyad.ink (https://github.com/acornelissen/dyad.ink),
an e-paper reader kforge took from schematic to an assembled order. The
snapshot in tests/fixtures/reference/dyadink.json records, for each of its
boards, every gate's verdict at the fab stage (which runs the schematic and
layout gates too) and the keys of its findings, at the Rev B commit the
PCB-reader tests already pin (docs/dyadink.md). The
test in test_reference_board.py fails when a verdict or a finding changes,
so a change in what kforge says about a real board is reviewed, not missed.

To check a dyad.ink checkout, or rewrite the snapshot after reviewing a
change:

    KFORGE_DYADINK_B=../dyad.ink uv run pytest -m reference -q
    KFORGE_DYADINK_B=../dyad.ink uv run python tests/reference_board.py --update
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SNAPSHOT = Path(__file__).parent / "fixtures" / "reference" / "dyadink.json"

# Gates whose verdict follows something other than kforge and the board:
# SRC-LIVE asks the supplier what is in stock today, and HARNESS-SYNC
# compares the board's CLAUDE.md block with kforge's own version number,
# which moves at every release.
NOT_COMPARED = {
    "SRC-LIVE": "its verdict is the supplier's stock on the day it runs",
    "HARNESS-SYNC": "its verdict follows kforge's version number",
}


def checkout() -> Path | None:
    path = os.environ.get("KFORGE_DYADINK_B")
    return Path(path).resolve() if path else None


def head(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def verdicts(repo: Path, board: str) -> dict[str, dict]:
    """Every gate's status and finding keys for one board, at the fab stage."""
    proj = repo / "hardware" / board
    out = subprocess.run(
        [
            str(Path(sys.executable).with_name("kforge")),
            "gate",
            "--stage",
            "fab",
            "--repo",
            str(repo),
            "--sch",
            str(proj / f"{board}.kicad_sch"),
            "--pcb",
            str(proj / f"{board}.kicad_pcb"),
            "--json",
        ],
        capture_output=True,
        text=True,
        # A failing gate exits non-zero; the JSON is the result either way.
        check=False,
    )
    try:
        report = json.loads(out.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(
            f"kforge gate gave no JSON for {board} (exit {out.returncode}):\n"
            f"{out.stderr[-2000:]}"
        ) from None
    result = {}
    for gate in report["gates"]:
        if gate["gate"] in NOT_COMPARED:
            continue
        result[gate["gate"]] = {
            "status": gate["status"],
            "findings": sorted(f["key"] for f in gate["findings"]),
        }
    return result


def load() -> dict:
    return json.loads(SNAPSHOT.read_text())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--update", action="store_true", help="rewrite the snapshot from the checkout"
    )
    args = parser.parse_args()
    repo = checkout()
    if repo is None:
        print("set KFORGE_DYADINK_B to a dyad.ink checkout", file=sys.stderr)
        return 2
    snap = load()
    got = {board: verdicts(repo, board) for board in snap["boards"]}
    if not args.update:
        print(json.dumps(got, indent=2))
        return 0
    snap["commit"] = head(repo)
    snap["boards"] = got
    SNAPSHOT.write_text(json.dumps(snap, indent=2) + "\n")
    print(f"wrote {SNAPSHOT} at {snap['commit']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
