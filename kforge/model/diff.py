"""Diff two Designs' part lists by ref. Pure reads, no board mutation.

Origin: IDEN45's fab_counts.py exists because part counts hard-coded into
a task's closing notes "were right when they were written and wrong by the
next revision" - a J8 swap moved sixteen joints from through-hole to SMD
and nothing noticed.
"""

from __future__ import annotations

from dataclasses import dataclass

from kforge.model import Design

_FIELDS = ("value", "footprint", "lcsc", "in_bom")


@dataclass(frozen=True)
class BomDiff:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[tuple[str, tuple[str, ...]], ...]  # (ref, field-change descriptions)


def bom_diff(a: Design, b: Design) -> BomDiff:
    added = tuple(sorted(set(b.parts) - set(a.parts)))
    removed = tuple(sorted(set(a.parts) - set(b.parts)))

    changed = []
    for ref in sorted(set(a.parts) & set(b.parts)):
        pa, pb = a.parts[ref], b.parts[ref]
        diffs = tuple(
            f"{f}: {getattr(pa, f)!r} -> {getattr(pb, f)!r}"
            for f in _FIELDS
            if getattr(pa, f) != getattr(pb, f)
        )
        if diffs:
            changed.append((ref, diffs))

    return BomDiff(added=added, removed=removed, changed=tuple(changed))
