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
those houses the gate checks every part has an MPN to be bought by, and
asks each distributor whose credentials are set: Mouser with
MOUSER_API_KEY (kforge.source.mouser), DigiKey with DIGIKEY_CLIENT_ID and
DIGIKEY_CLIENT_SECRET (kforge.source.digikey). A part listed under the
board's manufacturer at any of them passes, as such a house buys from
whoever has it; a part none lists fails (maintainer's decisions,
2026-12-27 and 2026-12-28). A part listed with none on the shelf is named
in the evidence but does not fail: one empty shelf does not say the part
cannot be had. A part every distributor lists only as Obsolete fails; End
of Life, Not Recommended for New Designs, Last Time Buy, and Obsolete at
one distributor while another sells it, are named in the evidence, as
such a part can still be bought. A distributor that cannot be asked
leaves unchecked each part the others do not settle.
With [board] build_qty, stock is judged for that many boards: a JLCPCB
part fails when LCSC holds fewer than build_qty times the parts that
carry it, or fewer than one board needs when build_qty is not set
(maintainer's decision, 2026-12-30: T45 6.2 passed with 1 of a
discontinued LED on the shelf and 4 on the board), and a part whose fullest distributor shelf is that short is
named in the evidence, as an empty one is (maintainer's decision,
2026-12-28). Without credentials the evidence says stock was not
checked - never a pass that reads as one.
A board that names no house is checked at LCSC, as kforge's packages
default to JLCPCB.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from kforge import ForgeError
from kforge.facts import load_fab_profile
from kforge.facts.identity import load_makers, mpn_key, same_maker
from kforge.gates.base import UNCHECKED_KEY, Context, Finding, finish, na
from kforge.source import digikey, mouser
from kforge.source.jlcpcb import SourceError, stock
from kforge.source.listing import Listing

FETCH_KEY = "fetch"  # ctx.extra(FETCH_KEY): injectable jlcpcb.stock() fetch, test seam
# ctx.extra(MOUSER_FETCH_KEY): an injectable mouser.Fetch, test seam; it
# stands in for both the key and the network.
MOUSER_FETCH_KEY = "mouser_fetch"
DIGIKEY_FETCH_KEY = "digikey_fetch"  # likewise, a digikey.Fetch

_MAX_WORKERS = 8
BUILD_KEY = "build_qty"  # [board] build_qty: boards in the next order


class SrcLive:
    id = "SRC-LIVE"
    what = "every part to be bought is in stock for the build at JLCPCB, or at a distributor for a house buying by MPN"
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
            refs = sorted(refs_of[lcsc])
            need = (build or 1) * len(refs)
            if s.stock < need:
                whose = "one board" if build is None else f"a build of {build}"
                return Finding(
                    key=lcsc,
                    detail=f"{lcsc}: {s.stock} in stock, and {whose} "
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
            f"{len(no_lcsc)} with no LCSC number; "
            + (
                f"stock judged for one board: set [board] {BUILD_KEY} for more"
                if build is None
                else _depth_said(build)
            )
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
        sources = _distributors(ctx)
        if not sources:
            evidence = head + (
                f"stock not checked: {profile.name} buys from global distributors; "
                f"set {mouser.KEY_ENV}, or {digikey.ID_ENV} and {digikey.SECRET_ENV}, "
                "to check each MPN"
            )
            return finish(self, ctx, findings, evidence)
        more, said = self._at_distributors(
            ctx, [p for p in bought if p.mpn], sources, build
        )
        return finish(self, ctx, findings + more, head + said)

    def _at_distributors(self, ctx: Context, parts, sources, build: int | None):
        # One question per MPN at each distributor, however many parts carry
        # it; the makers a board names for it are each checked. A part listed
        # under its maker at any distributor can be bought (maintainer's
        # decision, 2026-12-28).
        by_mpn: dict[str, list] = {}
        for p in parts:
            by_mpn.setdefault(p.mpn, []).append(p)
        listed: dict[str, list[Listing]] = {}
        asked: dict[str, set[str]] = {}  # MPN -> the distributors that answered
        down: dict[str, str] = {}  # distributor -> why it could not be asked
        for source in sources:
            askable = sorted(m for m in by_mpn if source.searchable(m))
            try:
                hits = source.search(askable)
            except SourceError as e:
                down[source.name] = str(e)
                continue
            for hit in hits:
                listed.setdefault(mpn_key(hit.mpn), []).append(hit)
            for mpn in askable:
                asked.setdefault(mpn, set()).add(source.name)
        names = " and ".join(s.name for s in sources)
        findings = []
        if len(down) == len(sources):
            # Not an answer about any part: each is unchecked, so an accept
            # for "not listed" cannot cover "never asked".
            why = "; ".join(f"{n}: {e}" for n, e in down.items())
            findings += [
                Finding(
                    key=f"{UNCHECKED_KEY}:{mpn}",
                    detail=f"{mpn}: could not check {names}: {why}",
                )
                for mpn in sorted(by_mpn)
            ]
            return findings, f"{names} could not be asked: {why}"
        makers = load_makers(ctx.repo)
        empty, unknown, aging, short = [], [], [], []
        checked = 0
        for mpn in sorted(by_mpn):
            if mpn not in asked:
                findings.append(
                    Finding(
                        key=f"{UNCHECKED_KEY}:{mpn}",
                        detail=f"{mpn}: no distributor could be asked for it"
                        + (
                            f" ({', '.join(f'{n}: {e}' for n, e in down.items())})"
                            if down
                            else " (not a part number they take)"
                        ),
                    )
                )
                continue
            checked += 1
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
                elif all(h.obsolete for h in ours):
                    dead += group
                else:
                    live = [h for h in ours if not h.obsolete]
                    counts += [h.stock for h in live]
                    stages |= {
                        f"{h.distributor}: {h.lifecycle}" for h in live if h.aging
                    }
                    # A distributor whose every listing is Obsolete, while
                    # another still sells it: shown, not failed.
                    for d in {h.distributor for h in ours}:
                        if all(h.obsolete for h in ours if h.distributor == d):
                            stages.add(f"{d}: Obsolete")
            if (missing or dead) and down:
                # The distributor that could not be asked may list it.
                findings.append(
                    Finding(
                        key=f"{UNCHECKED_KEY}:{mpn}",
                        detail=f"{mpn}: not settled, as "
                        + "; ".join(
                            f"{n} could not be asked: {e}" for n, e in down.items()
                        ),
                    )
                )
                continue
            if missing:
                refs = ", ".join(sorted(p.ref for p in missing))
                others = sorted({f"{h.manufacturer} at {h.distributor}" for h in hits})
                why = (
                    f"listed only from {', '.join(others)}; if that is the same "
                    "maker, add the name to kforge.facts/manufacturers.toml"
                    if others
                    else f"{_neither(asked[mpn])} lists it"
                )
                findings.append(Finding(key=mpn, detail=f"{mpn} ({refs}): {why}"))
            elif dead:
                refs = ", ".join(sorted(p.ref for p in dead))
                findings.append(
                    Finding(
                        key=f"obsolete:{mpn}",
                        detail=f"{mpn} ({refs}): every listing is Obsolete "
                        f"({', '.join(sorted({h.distributor for h in hits if h.obsolete}))})",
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
        up = " and ".join(s.name for s in sources if s.name not in down)
        said = f"{checked} MPN(s) checked at {up} at {now:%Y-%m-%d %H:%M} UTC"
        for name, e in down.items():
            said += f"; {name} could not be asked: {e}"
        if empty:
            said += f"; none on the shelf at {up}, not failed: {', '.join(empty)}"
        if unknown:
            said += f"; stock unreadable in the reply: {', '.join(unknown)}"
        if short:
            said += (
                f"; short of a build of {build} at {up}, not failed: {', '.join(short)}"
            )
        if aging:
            said += f"; lifecycle, not failed: {', '.join(aging)}"
        return findings, said + "; " + _depth_said(build)


@dataclass(frozen=True)
class _Distributor:
    name: str
    searchable: Callable[[str], bool]
    search: Callable[[list[str]], list[Listing]]


def _distributors(ctx: Context) -> list[_Distributor]:
    """Every distributor SRC-LIVE can ask: those whose credentials are set
    (maintainer's decision, 2026-12-28). A test that injects a fetch gets
    only the distributors it injected, whatever the environment holds."""
    m_fetch = ctx.extra(MOUSER_FETCH_KEY)
    d_fetch = ctx.extra(DIGIKEY_FETCH_KEY)
    m_key, d_secrets = "", ()
    if m_fetch is None and d_fetch is None:
        m_key = mouser.api_key() or ""
        if m_key:
            m_fetch = mouser.http_fetch(m_key)
        creds = digikey.credentials()
        if creds:
            d_fetch = digikey.http_fetch(*creds)
            d_secrets = creds
    found = []
    if m_fetch is not None:
        found.append(
            _Distributor(
                mouser.NAME,
                mouser.searchable,
                lambda mpns, f=m_fetch: mouser.search(mpns, fetch=f, key=m_key),
            )
        )
    if d_fetch is not None:
        found.append(
            _Distributor(
                digikey.NAME,
                digikey.searchable,
                lambda mpns, f=d_fetch: digikey.search(
                    mpns, fetch=f, secrets=d_secrets
                ),
            )
        )
    return found


def _neither(names: set[str]) -> str:
    ordered = sorted(names)
    if len(ordered) == 1:
        return f"{ordered[0]} does not"
    return "neither " + " nor ".join(ordered)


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
