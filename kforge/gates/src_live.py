"""SRC-LIVE: every part's JLCPCB stock, checked live, right now.

Origin: IS31FL3741A - stock dropped from 93 units to 85 in two days. Stock
and price are the fastest-decaying facts in this whole system. This gate
never reads a cached figure or a fact recorded on disk - it always
re-queries JLCPCB at gate time, and it fails loudly on any transport error
rather than silently treating a network hiccup as "part not found".

Also flags an in_bom part with no LCSC number at all: the live stock
check only ever ran against parts that already had one, silently skipping
anything missing an LCSC entirely - a part JLCPCB can't source no matter
what its stock check says, since there's no check to run.

The house decides where stock is checked. JLCPCB buys
from LCSC, so LCSC stock is the stock that matters. NextPCB and PCBWay buy
by MPN from global distributors: a NextPCB board failed here on a JST
connector at 0 in LCSC while Farnell, TME and Mouser held thousands. kforge
has no distributor stock adapter yet, so for those
houses the gate checks every part has an MPN to be bought by and says in
its evidence that stock was not checked - never a pass that reads as one.
A board that names no house is checked at LCSC, as kforge's packages
default to JLCPCB.
"""

from __future__ import annotations

import datetime
from concurrent.futures import ThreadPoolExecutor

from kforge.facts import load_fab_profile
from kforge.gates.base import UNCHECKED_KEY, Context, Finding, finish, na
from kforge.source.jlcpcb import SourceError, stock

FETCH_KEY = "fetch"  # ctx.extra(FETCH_KEY): injectable jlcpcb.stock() fetch, test seam

_MAX_WORKERS = 8


class SrcLive:
    id = "SRC-LIVE"
    what = "every part to be bought is in stock at JLCPCB right now"
    stages = frozenset({"fab"})
    origin = "IS31FL3741A: 93 units to 85 in two days"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        house = ctx.board_config().get("fab")
        profile = load_fab_profile(house) if house else None
        if profile is not None and profile.parts_by == "mpn":
            return self._by_mpn(ctx, design, profile)

        # What the house will buy: in the BOM and fitted. board fab leaves a
        # do-not-populate part out of the BOM, so its stock is nobody's worry.
        bought = {ref: p for ref, p in design.parts.items() if p.in_bom and not p.dnp}
        no_lcsc = sorted(ref for ref, p in bought.items() if not p.lcsc)
        lcscs = sorted({p.lcsc for p in bought.values() if p.lcsc})

        fetch = ctx.extra(FETCH_KEY)

        def check(lcsc: str) -> Finding | None:
            try:
                s = stock(lcsc, fetch=fetch)
            except SourceError as e:
                # Not a stock answer, so not under the part's own key: an
                # accept for "none on the shelf" must not cover "never asked".
                return Finding(
                    key=f"{UNCHECKED_KEY}:{lcsc}",
                    detail=f"{lcsc}: could not check stock: {e}",
                )
            if s is None:
                return Finding(key=lcsc, detail=f"{lcsc}: not in JLCPCB catalogue")
            if s.stock == 0:
                return Finding(key=lcsc, detail=f"{lcsc}: 0 in stock")
            return None

        if lcscs:
            # Independent per-part queries, same endpoint - map() preserves
            # lcscs' order in its results regardless of completion order, so
            # findings come out in the same deterministic order the old
            # sequential loop produced.
            with ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, len(lcscs))) as pool:
                results = list(pool.map(check, lcscs))
            findings = [f for f in results if f is not None]
        else:
            findings = []

        findings = [
            Finding(key=ref, detail="no LCSC part number declared - can't be sourced")
            for ref in no_lcsc
        ] + findings

        n = len(lcscs)
        now = datetime.datetime.now(tz=datetime.UTC)
        evidence = (
            f"{n} parts checked live at {now:%Y-%m-%d %H:%M} UTC, "
            f"{len(no_lcsc)} with no LCSC number"
        )
        return finish(self, ctx, findings, evidence)

    def _by_mpn(self, ctx: Context, design, profile):
        bought = [p for p in design.parts.values() if p.in_bom and not p.dnp]
        no_mpn = sorted(p.ref for p in bought if not p.mpn)
        findings = [
            Finding(
                key=ref,
                detail=f"no MPN declared - {profile.name} buys parts by MPN",
            )
            for ref in no_mpn
        ]
        mpns = len({p.mpn for p in bought if p.mpn})
        evidence = (
            f"{mpns} MPN(s) for {profile.name}, {len(no_mpn)} part(s) with none; "
            f"stock not checked: {profile.name} buys from global distributors "
            "and kforge has no stock adapter for them yet"
        )
        return finish(self, ctx, findings, evidence)
