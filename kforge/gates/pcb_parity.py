"""PCB-PARITY: KiCad's own DRC schematic-parity results - field-level
mismatches (Value, Description, Footprint, ...) between a schematic
symbol and its board footprint.

Origin: 2026-08-16 field report - kforge already runs `pcb drc
--schematic-parity` for every drc_json() call (PCB-SILK and PCB-DRC both
need it), but nothing read the result. KiCad returns it as its own
top-level `schematic_parity` array, not folded into `violations` - same
shape as `unconnected_items`, and just as easy to miss. Real example
from a live board: a capacitor's Description field differed between
schematic ('Unpolarized capacitor') and pcb (blank).

This is deliberately separate from kforge's own SCH-PARITY gate, which
does an independent, forge-native ref/value/mpn/lcsc comparison by
parsing the schematic and pcb itself - no kicad-cli involved. PCB-PARITY
checks what KiCad's own DRC engine thinks parity means (a wider field
set, sourced from the project's own parity engine); SCH-PARITY checks
what kforge thinks it means. Deliberately redundant on the fields they
both cover - two independently-implemented checks agreeing is stronger
evidence than either one alone.
"""

from __future__ import annotations

import re
from collections import Counter

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.gates.drc_types import finding_key, violation_digest
from kforge.kicad import drc_violation_cap

_OWNER_RE = re.compile(r"^Footprint\s+(\S+)")


def _owner(v) -> str | None:
    for item in v.get("items", []):
        m = _OWNER_RE.match(item.get("description", ""))
        if m:
            return m.group(1)
    return None


class PcbParity:
    id = "PCB-PARITY"
    stages = frozenset({"layout", "fab"})
    origin = (
        "2026-08-16: kforge already ran pcb drc --schematic-parity for every "
        "drc_json() call, but nothing read the result"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        try:
            report = ctx.drc_report()
        except ForgeError as e:
            return unchecked(self, f"kicad-cli unavailable: {e}")

        not_run = report.get("parity_not_run")
        if not_run:
            # An empty list from a comparison that never happened is not
            # "no mismatches".
            if ctx.sch is None:
                return na(self, "no schematic to compare the board with")
            return unchecked(
                self,
                f"KiCad did not compare the board with its schematic: "
                f"{not_run} The schematic must sit beside the board, under "
                "the same name, and be annotated",
            )

        items = report.get("schematic_parity", [])

        findings = []

        counts = Counter(v["type"] for v in items)
        for vtype, count in sorted(counts.items()):
            cap = drc_violation_cap(vtype)
            if cap is None:
                findings.append(
                    Finding(
                        key=f"unverifiable:{vtype}",
                        detail=(
                            f"{vtype}: {count} mismatch(es) reported, but "
                            "this type's KiCad truncation cap is not "
                            "reliably known - the true count cannot be "
                            "verified from this report alone"
                        ),
                    )
                )
            elif count == cap:
                findings.append(
                    Finding(
                        key=f"truncated:{vtype}",
                        detail=(
                            f"{vtype}: exactly {count} mismatches reported - "
                            f"KiCad's DRC engine caps this type at {count} and "
                            "silently drops the rest; the true count may be "
                            "higher and can't be trusted at face value"
                        ),
                    )
                )

        for i, v in enumerate(items):
            vtype = v["type"]
            owner = _owner(v)
            digest = violation_digest(vtype, v)
            findings.append(
                Finding(
                    key=finding_key(vtype, owner or "", digest),
                    detail=v.get("description", "")[:120],
                )
            )

        return finish(
            self, ctx, findings, f"{len(items)} schematic-parity mismatch(es)"
        )
