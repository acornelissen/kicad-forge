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
connector at 0 in LCSC while Farnell, TME and Mouser held thousands. For
those houses the gate checks every part has an MPN to be bought by, and,
when MOUSER_API_KEY holds the user's Mouser Search API key, that Mouser
lists each MPN under the board's manufacturer (kforge.source.mouser). A
part Mouser does not list fails. A part Mouser lists with none on the shelf
is named in the evidence but does not fail: such a house buys from many
distributors, and one empty shelf does not say the part cannot be had
(maintainer's decision, 2026-12-27). A part Mouser lists only as Obsolete
fails; End of Life and Not Recommended for New Designs are named in the
evidence, as such a part can still be bought (same date).
With [board] build_qty, stock is judged for that many boards: a JLCPCB
part fails when LCSC holds fewer than build_qty times the parts that
carry it, and a Mouser shelf that short is named in the evidence, as an
empty one is (maintainer's decision, 2026-12-28). Without a key the evidence says stock
was not checked - never a pass that reads as one.
A board that names no house is checked at LCSC, as kforge's packages
default to JLCPCB.
"""

from __future__ import annotations

import datetime
from concurrent.futures import ThreadPoolExecutor

from kforge import ForgeError
from kforge.facts import load_fab_profile
from kforge.facts.identity import load_makers, mpn_key, same_maker
from kforge.gates.base import UNCHECKED_KEY, Context, Finding, finish, na
from kforge.source import mouser
from kforge.source.jlcpcb import SourceError, stock

FETCH_KEY = "fetch"  # ctx.extra(FETCH_KEY): injectable jlcpcb.stock() fetch, test seam
# ctx.extra(MOUSER_FETCH_KEY): an injectable mouser.Fetch, test seam; it
# stands in for both the key and the network.
MOUSER_FETCH_KEY = "mouser_fetch"

_MAX_WORKERS = 8
BUILD_KEY = "build_qty"  # [board] build_qty: boards in the next order


class SrcLive:
    id = "SRC-LIVE"
    what = "every part to be bought is in stock for the build at JLCPCB, or listed at Mouser for a house buying by MPN"
    stages = frozenset({"fab"})
    origin = "IS31FL3741A: 93 units to 85 in two days"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        config = ctx.board_config()
        build = _build_qty(config.get(BUILD_KEY))
        house = config.get("fab")
        profile = load_fab_profile(house) if house else None
        if profile is not None and profile.parts_by == "mpn":
            return self._by_mpn(ctx, design, profile, build)

        # What the house will buy: in the BOM and fitted. board fab leaves a
        # do-not-populate part out of the BOM, so its stock is nobody's worry.
        bought = {ref: p for ref, p in design.parts.items() if p.in_bom and not p.dnp}
        no_lcsc = sorted(ref for ref, p in bought.items() if not p.lcsc)
        lcscs = sorted({p.lcsc for p in bought.values() if p.lcsc})
        refs_of: dict[str, list[str]] = {}
        for ref, p in bought.items():
            if p.lcsc:
                refs_of.setdefault(p.lcsc, []).append(ref)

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
            if build is not None:
                refs = sorted(refs_of[lcsc])
                need = build * len(refs)
                if s.stock < need:
                    return Finding(
                        key=lcsc,
                        detail=f"{lcsc}: {s.stock} in stock, and a build of {build} "
                        f"needs {need} ({', '.join(refs)})",
                    )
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
            f"{len(no_lcsc)} with no LCSC number; " + _depth_said(build)
        )
        return finish(self, ctx, findings, evidence)

    def _by_mpn(self, ctx: Context, design, profile, build: int | None):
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
        head = f"{mpns} MPN(s) for {profile.name}, {len(no_mpn)} part(s) with none; "
        fetch = ctx.extra(MOUSER_FETCH_KEY)
        key = ""
        if fetch is None:
            key = mouser.api_key() or ""
            if not key:
                evidence = head + (
                    f"stock not checked: {profile.name} buys from global distributors; "
                    f"set {mouser.KEY_ENV} to check each MPN at Mouser"
                )
                return finish(self, ctx, findings, evidence)
            fetch = mouser.http_fetch(key)
        more, said = self._at_mouser(
            ctx, [p for p in bought if p.mpn], fetch, key, build
        )
        return finish(self, ctx, findings + more, head + said)

    def _at_mouser(self, ctx: Context, parts, fetch, key: str, build: int | None):
        # One question per MPN, however many parts carry it; the makers a
        # board names for it are each checked.
        by_mpn: dict[str, list] = {}
        for p in parts:
            by_mpn.setdefault(p.mpn, []).append(p)
        askable = sorted(m for m in by_mpn if mouser.searchable(m))
        findings = [
            Finding(
                key=f"{UNCHECKED_KEY}:{mpn}",
                detail=f"{mpn}: Mouser cannot be asked for this part number "
                f"({mouser.MIN_LEN} to {mouser.MAX_LEN} characters, no '|')",
            )
            for mpn in sorted(set(by_mpn) - set(askable))
        ]
        listed: dict[str, list[mouser.MouserPart]] = {}
        try:
            for hit in mouser.search(askable, fetch=fetch, key=key):
                listed.setdefault(mpn_key(hit.mpn), []).append(hit)
        except SourceError as e:
            # Not an answer about any part: each is unchecked, so an accept
            # for "Mouser does not list it" cannot cover "never asked".
            findings += [
                Finding(
                    key=f"{UNCHECKED_KEY}:{mpn}",
                    detail=f"{mpn}: could not check Mouser: {e}",
                )
                for mpn in askable
            ]
            return findings, f"Mouser could not be asked: {e}"
        makers = load_makers(ctx.repo)
        empty, unknown, aging, short = [], [], [], []
        for mpn in askable:
            hits = listed.get(mpn_key(mpn), [])
            # Parts that name one maker two ways ("TI", "Texas Instruments")
            # are one question, so the MPN gets one finding at most.
            groups: dict[str, list] = {}
            for p in by_mpn[mpn]:
                maker = p.manufacturer or ""
                groups.setdefault(makers.file_token(maker) if maker else "", []).append(
                    p
                )
            missing, counts, stages = [], [], set()
            dead: list = []
            for group in groups.values():
                maker = group[0].manufacturer or ""
                ours = [
                    h
                    for h in hits
                    if not maker or same_maker(maker, h.manufacturer, makers)
                ]
                if not ours:
                    missing += group
                elif all(_obsolete(h) for h in ours):
                    dead += group
                else:
                    live = [h for h in ours if not _obsolete(h)]
                    counts += [h.stock for h in live]
                    stages |= {h.lifecycle for h in live if _aging(h)}
            if missing:
                refs = ", ".join(sorted(p.ref for p in missing))
                others = sorted({h.manufacturer for h in hits})
                why = (
                    f"Mouser lists it only from {', '.join(others)}; if that is the same "
                    "maker, add the name to kforge.facts/manufacturers.toml"
                    if others
                    else "Mouser does not list it"
                )
                findings.append(Finding(key=mpn, detail=f"{mpn} ({refs}): {why}"))
            elif dead:
                refs = ", ".join(sorted(p.ref for p in dead))
                findings.append(
                    Finding(
                        key=f"obsolete:{mpn}",
                        detail=f"{mpn} ({refs}): Mouser lists it as Obsolete",
                    )
                )
            if missing or dead:
                continue
            if stages:
                aging.append(f"{mpn} ({', '.join(sorted(stages))})")
            if all(c is None for c in counts):
                unknown.append(mpn)
            elif not any(counts):
                empty.append(mpn)
            elif build is not None:
                most = max(c for c in counts if c is not None)
                need = build * len(by_mpn[mpn])
                if most < need:
                    short.append(f"{mpn} ({most} of {need})")
        now = datetime.datetime.now(tz=datetime.UTC)
        said = f"{len(askable)} MPN(s) checked at Mouser at {now:%Y-%m-%d %H:%M} UTC"
        if empty:
            said += f"; none on Mouser's shelf, not failed: {', '.join(empty)}"
        if unknown:
            said += f"; stock unreadable in Mouser's reply: {', '.join(unknown)}"
        if short:
            said += (
                f"; short of a build of {build} at Mouser, not failed: "
                f"{', '.join(short)}"
            )
        if aging:
            said += f"; lifecycle at Mouser, not failed: {', '.join(aging)}"
        return findings, said + "; " + _depth_said(build)


def _build_qty(value: object) -> int | None:
    """kforge.toml's build_qty, or None when it is not set."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ForgeError(
            f"kforge.toml's {BUILD_KEY} is {value!r}; it is how many boards the "
            "next order builds, a whole number from 1"
        )
    return value


def _depth_said(build: int | None) -> str:
    if build is None:
        return (
            f"stock judged as any at all: set [board] {BUILD_KEY} to check for a build"
        )
    return f"stock judged for a build of {build}"


def _obsolete(hit: mouser.MouserPart) -> bool:
    return hit.lifecycle.strip().lower() == "obsolete"


def _aging(hit: mouser.MouserPart) -> bool:
    # Mouser also says "New Product" and "New at Mouser"; those are no
    # warning. End of Life and Not Recommended for New Designs are.
    stage = hit.lifecycle.strip().lower()
    return bool(stage) and not stage.startswith("new") and stage != "obsolete"
