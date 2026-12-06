"""kforge decisions lint <path>: enforce the disciplined decisions.md
format ICARUS's docs/decisions.md established, without pulling any
board-specific decision content into the shared facts store - kforge
lints the FORMAT, never reads the CONTENT.

Two checks:
  - every `| N | Decision | Reasoning |` table row is numbered
    sequentially across the whole file, not restarting per section.
  - every bullet under `## Open` names where its answer will live - a
    heuristic (a "See ..." cross-reference, a backticked path, or a
    `.md` reference), not a check that the named location is correct.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_TABLE_ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|")
_OPEN_HEADING_RE = re.compile(r"^#{2,6}\s+Open\s*$", re.IGNORECASE)
_HEADING_RE = re.compile(r"^#{1,6}\s")
_OPEN_ITEM_RE = re.compile(r"^-\s+")
_LOCATION_CUE_RE = re.compile(r"\bsee\b|\.md\b|`[^`]+`", re.IGNORECASE)


@dataclass(frozen=True)
class DecisionsLintResult:
    numbers: tuple[int, ...]
    numbering_gaps: tuple[str, ...]
    open_items_missing_location: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.numbering_gaps and not self.open_items_missing_location


def _numbering_gaps(numbers: list[int]) -> tuple[str, ...]:
    gaps = []
    expected = 1
    for n in numbers:
        if n != expected:
            gaps.append(f"expected #{expected}, found #{n}")
        expected = n + 1
    return tuple(gaps)


def _open_items(text: str) -> list[str]:
    items: list[str] = []
    current: list[str] = []
    in_open = False

    def flush():
        if current:
            items.append(" ".join(current))

    for line in text.splitlines():
        if _OPEN_HEADING_RE.match(line):
            flush()
            current = []
            in_open = True
            continue
        if not in_open:
            continue
        if _HEADING_RE.match(line):
            break
        if _OPEN_ITEM_RE.match(line):
            flush()
            current = [line.strip()]
        elif line.strip() and current:
            current.append(line.strip())
    flush()
    return items


def lint_decisions(text: str) -> DecisionsLintResult:
    numbers = [
        int(m.group(1))
        for line in text.splitlines()
        if (m := _TABLE_ROW_RE.match(line))
    ]
    missing = tuple(
        item[:80] for item in _open_items(text) if not _LOCATION_CUE_RE.search(item)
    )
    return DecisionsLintResult(
        numbers=tuple(numbers),
        numbering_gaps=_numbering_gaps(numbers),
        open_items_missing_location=missing,
    )


def lint_decisions_file(path: Path) -> DecisionsLintResult:
    return lint_decisions(path.read_text())
