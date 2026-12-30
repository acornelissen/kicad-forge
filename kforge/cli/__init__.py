"""kforge — the agent-facing surface. Subcommands grow in later tasks."""

import argparse
import sys
from pathlib import Path

from kforge import ForgeError, __version__
from kforge.cli.discover import discover, resolve
from kforge.gates import STAGES


def _cmd_gate(args: argparse.Namespace) -> int:
    from kforge import gates
    from kforge.config import board_names, shared_board_names
    from kforge.gates.base import Context
    from kforge.gates.fab_layers import EXPORT_CMD_KEY
    from kforge.gates.overrides import for_board, load_overrides, record_override

    if args.accept and not args.because:
        args._parser.error("--accept requires --because")
    if args.list:
        for gate in gates.all_gates():
            if args.stage in gate.stages:
                print(f"{gate.id:<13} {gates.what(gate)}")
        return 0
    repo = Path(args.repo).resolve()
    notes: list[str] = []  # said before the gates run; kept for either output

    def given(arg: str | None) -> Path | None:
        """A path from the command line: as typed, or under --repo when it
        is relative and only exists there."""
        if not arg:
            return None
        path = Path(arg)
        if not path.exists() and not path.is_absolute() and (repo / path).exists():
            return repo / path
        return path

    sch_given = given(args.sch)
    if sch_given is not None and not sch_given.exists():
        raise ForgeError(
            f"schematic not found: {args.sch} (looked in the current folder "
            f"and under {repo})"
        )
    sch, pcb = resolve(repo, given(args.sch), given(args.pcb))
    if sch is not None and not sch.exists():
        # kforge.toml names the schematic before it is drawn. Running the
        # gates on it had each one report that it could not check, which is
        # true and beside the point: there is nothing to gate yet.
        raise ForgeError(
            f"schematic not found: {sch}. kforge.toml names it and it is not "
            "there yet; `kforge next` says what draws it"
        )
    if pcb is not None and not pcb.exists():
        # Schematic-first capture names the pcb in kforge.toml before it is
        # drawn, so the sch stage carries on without it. Layout and fab
        # must refuse: with no pcb every board gate is NA, and a stage of
        # NAs prints SHIPPABLE - a kforge.toml typo would pass the gate.
        if args.stage != "sch":
            raise ForgeError(f"pcb not found: {pcb}")
        notes.append(f"pcb not found, gating the schematic alone: {pcb}")
        pcb = None
    # With nothing to look at, every gate would be n/a and there is no
    # verdict to give: an empty folder used to print SHIPPABLE.
    if args.stage == "sch" and sch is None:
        raise ForgeError(
            f"no schematic (.kicad_sch) found in {repo}; the sch stage has "
            "nothing to gate"
        )
    if args.stage != "sch" and pcb is None:
        raise ForgeError(
            f"no board (.kicad_pcb) found in {repo}; the {args.stage} stage has "
            "nothing to gate"
        )
    # A board is its KiCad project's folder, known by that folder's path in
    # the repo: one repo can hold several, and two may share a folder name.
    either = pcb or sch
    if either is None:
        raise ForgeError(f"no board or schematic found in {repo}")
    names = board_names(repo, either)
    board = names[0]
    accepts = [a.partition("=") for a in args.accept]
    bad = [g for g, _, key in accepts if not key]
    if bad:
        raise ForgeError(f"--accept expects GATE=KEY, got: {', '.join(bad)}")
    refusals = [f"{g}={key}" for g, _, key in accepts if gates.is_refusal_key(key)]
    if refusals:
        raise ForgeError(
            f"{', '.join(refusals)} cannot be accepted: that is a gate that "
            "could not make its check, not a finding about the board, and an "
            "accept would pass everything it never looked at. Its line in the "
            "gate's output says what stopped it; fix that and run the gate again"
        )
    for g, _, key in accepts:
        record_override(repo, g, key, args.because, board=board)
    recorded = load_overrides(repo)
    ctx = Context(
        repo=repo,
        sch=sch,
        pcb=pcb,
        overrides=for_board(recorded, names),
        extras={EXPORT_CMD_KEY: args.export_cmd},
    )
    results = gates.run_stage(ctx, args.stage)
    warnings = [
        f"override {o.gate}={o.key} for {o.board} matched nothing"
        for o in gates.dead_overrides(ctx.overrides, results)
    ]
    # An override written with a folder name several boards share applies to
    # none of them. Say so, or it reads as an accept that stopped working.
    shared = shared_board_names(repo)
    warnings += [
        f"override {o.gate}={o.key} names board '{o.board}', which "
        f"{shared[o.board]} boards here share; write the board's path, "
        f"such as '{board}'"
        for o in recorded
        if o.board in shared and o.board not in names
    ]
    # A repo fact still filed under its LCSC number is read; say how to
    # move it, so it does not stay that way unnoticed.
    from kforge.facts.identity import legacy_fact_warnings

    warnings += legacy_fact_warnings(repo)
    skipped = [r.gate_id for r in results if r.status == "na"]
    ok = gates.shippable(results)

    if args.json:
        print(_gate_json(args.stage, repo, board, sch, pcb, results, skipped,
                         notes, warnings, ok))  # fmt: skip
        return 0 if ok else 1

    for note in notes:
        print(f"note: {note}")
    for r in results:
        tag = {"pass": "PASS", "fail": "FAIL", "na": "  NA"}[r.status]
        print(f"{tag}  {r.gate_id:<13} {r.evidence}")
        for line in _finding_lines(r.findings, args.all):
            print(f"        {line}")
        # A note explains findings, so one with nothing left to explain
        # (every finding accepted, or none) is not printed. A warning about
        # the run itself, such as a package from another kforge, always is.
        for note in r.notes if r.findings else ():
            print(f"        note: {note}")
        for warning in r.warnings:
            print(f"        warning: {warning}")
        if r.accepted:
            print(f"        {_accepted_line(r.accepted)}")
        if r.status == "fail":
            print(f"        origin: {r.origin}")
    for warning in warnings:
        print(f"WARN  {warning}")
    # Each n/a has its own line above; this is for whoever reads only the end.
    if skipped:
        print(f"not applied ({len(skipped)}): {', '.join(skipped)}")
    failed = [r for r in results if r.status == "fail"]
    # A gate that could not check has no finding to accept: say so, or the
    # hint below sends its reader to record an override that never applies.
    blind = [r.gate_id for r in failed if gates.refused(r)]
    # One that looked at most of the board and could not look at all of it.
    partly = [
        r.gate_id
        for r in failed
        if not gates.refused(r) and any(gates.is_refusal_key(f.key) for f in r.findings)
    ]
    if failed:
        print(f"{len(failed)} gate(s) failed: {', '.join(r.gate_id for r in failed)}")
    if any(not gates.is_refusal_key(f.key) for r in failed for f in r.findings):
        print(
            "fix each finding, or record why it stands: kforge gate --stage "
            f'{args.stage} --accept GATE=KEY --because "why"'
        )
    if blind:
        print(
            f"could not check: {', '.join(blind)}. No accept settles that; "
            "its line above says what stopped it"
        )
    if partly:
        print(
            f"could not check all of: {', '.join(partly)}. No accept settles a "
            "finding keyed unchecked; its line above says what stopped it"
        )
    print("SHIPPABLE" if ok else "NOT SHIPPABLE")
    return 0 if ok else 1


# How many different findings one gate prints before the rest are counted.
FINDINGS_SHOWN = 20


def _accepted_line(accepted) -> str:
    """The keys of a gate's accepted findings, each named once. Two
    findings can share a key (KiCad reports two identical violations, and
    one override accepts both); such a key is written with its count, as
    _finding_lines writes a repeated finding."""
    counts: dict[str, int] = {}
    for f in accepted:
        counts[f.key] = counts.get(f.key, 0) + 1
    keys = ", ".join(k + (f" (x{n})" if n > 1 else "") for k, n in counts.items())
    return f"accepted overrides: {keys}"


def _finding_lines(findings, show_all: bool) -> list[str]:
    """A gate's findings as lines to print: one that repeats word for word
    is written once with its count, and a long list is cut, with what is
    left counted, unless every one is asked for. --json has them all."""
    counts: dict[tuple[str, str], int] = {}
    places: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for f in findings:
        counts[(f.key, f.detail)] = counts.get((f.key, f.detail), 0) + 1
        places.setdefault((f.key, f.detail), []).extend(f.at)
    lines = [
        f"[{key}] {detail}"
        + (f" (x{n})" if n > 1 else "")
        + _places(places[(key, detail)], show_all)
        for (key, detail), n in counts.items()
    ]
    if show_all or len(lines) <= FINDINGS_SHOWN:
        return lines
    more = len(lines) - FINDINGS_SHOWN
    return [
        *lines[:FINDINGS_SHOWN],
        f"... and {more} more finding(s); --all prints every one",
    ]


# How many places one line names before the rest are counted.
PLACES_SHOWN = 4


def _places(at: list[tuple[float, float]], show_all: bool) -> str:
    """Where a finding is, to end its line: millimetres on the page, as
    KiCad's editor shows them."""
    if not at:
        return ""
    shown = at if show_all else at[:PLACES_SHOWN]
    more = len(at) - len(shown)
    return (
        ", at "
        + ", ".join(f"({x:.2f}, {y:.2f})" for x, y in shown)
        + " mm"
        + (f" and {more} more" if more else "")
    )


def _gate_json(stage, repo, board, sch, pcb, results, skipped, notes, warnings, ok):
    """One gate run as a JSON document: what the text output says, for a
    program. Paths are given from the repo where they are inside it."""
    import json

    def rel(path):
        if path is None:
            return None
        try:
            return Path(path).resolve().relative_to(repo).as_posix()
        except ValueError:
            return str(path)

    def listed(findings):
        return [
            {"key": f.key, "detail": f.detail}
            | ({"at": [list(point) for point in f.at]} if f.at else {})
            for f in findings
        ]

    return json.dumps(
        {
            "stage": stage,
            "board": board,
            "sch": rel(sch),
            "pcb": rel(pcb),
            "shippable": ok,
            "gates": [
                {
                    "gate": r.gate_id,
                    "status": r.status,
                    "evidence": r.evidence,
                    "origin": r.origin,
                    "findings": listed(r.findings),
                    "accepted": listed(r.accepted),
                }
                | ({"notes": r.notes} if r.notes else {})
                | ({"warnings": r.warnings} if r.warnings else {})
                for r in results
            ],
            "not_applied": skipped,
            "notes": notes,
            "warnings": warnings,
        },
        indent=2,
    )


def _add_gate_subcommand(subparsers) -> None:
    gate = subparsers.add_parser("gate", help="run gate checks for a stage")
    gate.add_argument(
        "--stage",
        choices=STAGES,
        required=True,
        help="which stage's gates to run: sch after schematic edits, layout "
        "after placement or routing, fab before ordering; --list names them",
    )
    gate.add_argument("--repo", default=".")
    gate.add_argument("--sch")
    gate.add_argument("--pcb")
    gate.add_argument(
        "--export-cmd",
        help="a gerber export command for FAB-LAYERS to check for --layers, "
        "besides those it finds in the repo's task and script files",
    )
    gate.add_argument(
        "--accept",
        metavar="GATE=KEY",
        action="append",
        default=[],
        help="record an override; repeatable, one --because for all",
    )
    gate.add_argument(
        "--because", metavar="TEXT", help="why each --accept stands; required with it"
    )
    gate.add_argument(
        "--json",
        action="store_true",
        help="print the run as one JSON document: every gate, its findings "
        "by key, what was accepted and the verdict",
    )
    gate.add_argument(
        "--list",
        action="store_true",
        help="name the gates the stage runs and what each checks, and run none",
    )
    gate.add_argument(
        "--all",
        action="store_true",
        help="print every finding of a gate, where the first "
        f"{FINDINGS_SHOWN} are shown and the rest counted",
    )
    gate.set_defaults(func=_cmd_gate, _parser=gate)


def _report_fact_written(repo: str, kind: str, filename: str) -> None:
    """Say where the fact just written actually landed - a board repo's
    overlay and kforge's own store are different commitments.

    The upstream case says more than the repo-local one on purpose. ICARUS
    split six facts upstream and one local by accident, having changed
    directory for an unrelated reason, and read past a line that did name
    the destination correctly. Writing into the store every board shares is
    the case worth stopping to read.
    """
    from kforge.facts import fact_dest

    dest, is_overlay = fact_dest(kind, filename, Path(repo))
    if is_overlay:
        print(f"wrote {dest} (this repo)")
        return
    print(f"wrote {dest} (kforge's own store)")
    print(
        "      NOTE: that store ships with kforge and is shared by every board "
        "using it.\n"
        "      To record this against one board instead, run it from a repo "
        "with a\n"
        "      kforge.toml or a kforge.facts/ directory, or point --repo at one."
    )


def _cmd_facts_show(args: argparse.Namespace) -> int:
    from kforge.facts import (
        fab_houses,
        fact_conflicts,
        load_fab_profile,
        load_lands,
        load_rotations,
    )

    if args.what == "rotations":
        for r in load_rotations(Path(args.repo)).all():
            angle = "  -" if r.incompatible else f"{r.rotation:>3}"
            print(f"{r.lcsc:<12} {angle}  resid={r.residual_mm:<6}  {r.measured_by}")
            if r.footprint:
                print(f"             footprint: {r.footprint}")
            if r.incompatible:
                print(f"             incompatible: {r.incompatible}")
            if r.contradicts:
                print(f"             contradicts: {r.contradicts}")
    elif args.what == "lands":
        lands = load_lands(Path(args.repo))
        if not lands:
            print("no land facts recorded yet")
        for mpn, footprint in sorted(lands):
            land = lands[(mpn, footprint)]
            print(f"{mpn:<18} {footprint:<24} {land.pad_count} pads  {land.source}")
        for c in fact_conflicts(Path(args.repo)):
            marker = "redundant" if c.redundant else "OVERRIDES kforge"
            print(f"  [{marker}] {c.detail}")
    elif args.what == "mating":
        from kforge.facts.identity import sorted_facts
        from kforge.facts.mating import KICAD_LIBRARIES, load_mating_facts

        for fact in sorted_facts(load_mating_facts(Path(args.repo)).values()):
            print(f"{fact.ident.listed}: takes {fact.what}")
            print(f"  {fact.source}")
        for library, what in KICAD_LIBRARIES.items():
            print(f"{library + ':*':<33} takes {what} (KiCad's own library)")
    elif args.what == "bias":
        from kforge.facts.bias import load_bias_facts
        from kforge.facts.identity import sorted_facts

        curves = load_bias_facts(Path(args.repo))
        if not curves:
            print("no DC-bias curves recorded yet")
        for curve in sorted_facts(curves.values()):
            at = ", ".join(
                f"{uf:.2g} uF at {v:g} V"
                for v in (1.8, 3.3, 5.0)
                if (uf := curve.uf_at(v)) is not None
            )
            print(f"{curve.ident.listed}: {curve.points[0][1]:g} uF; {at}")
            print(f"  {curve.source}")
    elif args.what == "parts":
        from kforge.facts.identity import sorted_facts
        from kforge.facts.parts import load_part_facts
        from kforge.gates.sch_datasheet import _range, _span, _uh

        for fact in sorted_facts(load_part_facts(Path(args.repo)).values()):
            print(fact.ident.listed)
            print(f"  {fact.source}")
            if fact.nothing_required:
                print(f"  nothing required: {fact.nothing_required}")
            for rule in fact.rules:
                pins = ", ".join(rule.pins)
                if rule.kind == "cap":
                    by = (
                        f"; it may stand by pin {', '.join(rule.near)} instead"
                        if rule.near
                        else ""
                    )
                    size = f"at least {rule.min_uf:g} uF"
                    if rule.max_uf is not None:
                        size = f"{rule.min_uf:g} to {rule.max_uf:g} uF"
                    if rule.effective_uf is not None:
                        size += f" ({rule.effective_uf:g} uF left after DC bias)"
                    how = "capacitors together," if rule.together else "a capacitor,"
                    asks = f"{how} {size}, to pin {rule.to}{by}"
                elif rule.kind == "pull":
                    ranged = rule.min_ohm is not None or rule.max_ohm is not None
                    value = f" of {_range(rule)}" if ranged else ""
                    asks = f"a resistor{value} to pin {rule.to}"
                elif rule.kind == "series":
                    asks = f"a series resistor of {_range(rule)}, alone on the pin"
                elif rule.kind == "pullup":
                    ranged = rule.min_ohm is not None or rule.max_ohm is not None
                    value = f" of {_range(rule)}" if ranged else ""
                    asks = f"a pull-up{value} to a supply (ground is pin {rule.to})"
                elif rule.kind == "inductor":
                    ranged = rule.min_uh is not None or rule.max_uh is not None
                    value = (
                        f" of {_span(rule.min_uh, rule.max_uh, _uh)}" if ranged else ""
                    )
                    asks = f"an inductor{value} to pin {rule.to}"
                elif rule.kind == "tied":
                    asks = f"tied to pin {rule.to}"
                elif rule.kind == "unconnected":
                    asks = "left unconnected"
                else:
                    asks = "connected"
                if rule.when is not None:
                    test, pin, want = rule.when
                    if test == "tied":
                        asks += f", where pin {pin} is tied to pin {want}"
                    else:
                        asks += (
                            f", where pin {pin} is {'' if want else 'not '}connected"
                        )
                print(f"  pin {pins}: {asks}")
    elif args.what == "fab":
        for house in fab_houses():
            p = load_fab_profile(house)
            print(f"{p.name} ({p.process})  [{house}]")
            print(f"  source: {p.source}, verified {p.verified_on}")
            for key, val in sorted(p.limits.items()):
                print(f"  {key}: {val}")
            for c in p.copper_classes:
                upto = f", up to {c.max_layers} layers" if c.max_layers else ""
                limits = ", ".join(f"{k}={v}" for k, v in sorted(c.limits.items()))
                print(f"  <={c.max_oz:g}oz{upto}: {limits}")
            for st in p.stiffeners:
                print(f"  stiffener {st.material}: {st.listed()}")
            for lay in p.layups:
                gaps = " | ".join(
                    " + ".join(f"{ply.style} {ply.mm:g}" for ply in gap)
                    for gap in lay.gaps
                )
                print(f"  layup {lay.name}: {gaps} mm")
            for key, text in sorted(p.process_notes.items()):
                print(f"  note {key}: {text}")
            for key in p.open_questions:
                print(f"  {key}: OPEN, not checked")
            if p.hdi:
                print(f"  HDI: {p.hdi.source}, verified {p.hdi.verified_on}")
                for key, val in sorted(p.hdi.limits.items()):
                    print(f"    {key}: {val}")
                for c in p.hdi.copper_classes:
                    limits = ", ".join(f"{k}={v}" for k, v in sorted(c.limits.items()))
                    print(f"    <={c.max_oz:g}oz: {limits}")
                for key, text in sorted(p.hdi.process_notes.items()):
                    print(f"    note {key}: {text}")
                for key in p.hdi.open_questions:
                    print(f"    {key}: OPEN, not checked")
            print()
    return 0


def _cmd_facts_add_rotation(args: argparse.Namespace) -> int:
    from kforge.facts import rotation_fact_filename, write_rotation_fact

    fact = write_rotation_fact(
        repo=Path(args.repo),
        lcsc=args.lcsc,
        rotation=args.rotation,
        measured_by=args.measured_by,
        residual_mm=args.residual,
        footprint=args.footprint,
        note=args.note or "",
        contradicts=args.contradicts or "",
        origin=_parse_origin(args.origin) if args.origin else None,
    )
    _report_fact_written(
        args.repo, "rotations", rotation_fact_filename(fact.lcsc, fact.footprint)
    )
    return 0


def _parse_origin(value: str) -> tuple[float, float]:
    try:
        dx, dy = (float(v) for v in value.split(","))
    except ValueError:
        raise ForgeError(f"--origin expects DX,DY (got {value!r})") from None
    return (dx, dy)


def _parse_pad(value: str) -> tuple[float, float, float, float]:
    parts = value.split(",")
    if len(parts) != 4:
        raise ForgeError(f"--pad expects X,Y,SX,SY (got {value!r})")
    try:
        x, y, sx, sy = (float(p) for p in parts)
    except ValueError:
        raise ForgeError(f"--pad expects four numbers (got {value!r})") from None
    return (x, y, sx, sy)


def _cmd_facts_add_land(args: argparse.Namespace) -> int:
    from kforge.facts import land_fact_filename, write_land_fact

    fact = write_land_fact(
        repo=Path(args.repo),
        mpn=args.mpn,
        footprint=args.footprint,
        pads=tuple(_parse_pad(p) for p in args.pad),
        source=args.source,
        verified_on=args.verified_on,
    )
    _report_fact_written(
        args.repo, "lands", land_fact_filename(fact.mpn, fact.footprint)
    )
    return 0


def _cmd_facts_coverage(args: argparse.Namespace) -> int:
    from kforge.facts import rotation_coverage
    from kforge.model.from_pcb import load_pcb

    design = load_pcb(Path(args.pcb))
    covered, missing = rotation_coverage(design, Path(args.repo))
    total = len(covered) + len(missing)
    print(f"rotations: {len(covered)}/{total} parts have a measured rotation")
    if missing:
        print(f"missing: {', '.join(missing)}")
    return 0


def _cmd_facts_generate_land(args: argparse.Namespace) -> int:
    from kforge.facts import LandFact, land_fact_filename, write_land_fact
    from kforge.facts.land_pattern import TwoPadLand, check_land_pattern

    land = TwoPadLand(pad_w_mm=args.pad_w, pad_h_mm=args.pad_h, pad_dx_mm=args.pad_dx)
    provisional = LandFact(
        mpn=args.mpn,
        footprint=args.footprint,
        pad_count=2,
        pads=land.pads(),
        source=args.source,
        verified_on=args.verified_on or "",
    )
    problems = check_land_pattern(
        provisional,
        body_x_mm=args.body_x,
        body_y_mm=args.body_y,
        expect_outer_fillet=args.fillet == "out",
        pitch_mm=args.pitch,
        min_gap_mm=args.min_gap,
    )
    print(
        f"{args.mpn}: {land.overall_x_mm:.3f} x {land.overall_y_mm:.3f} mm land, "
        f"pads {land.pads()}"
    )
    if problems:
        print("NOT WRITTEN - independent check failed:")
        for p in problems:
            print(f"  - {p}")
        return 1

    fact = write_land_fact(
        repo=Path(args.repo),
        mpn=args.mpn,
        footprint=args.footprint,
        pads=land.pads(),
        source=args.source,
        verified_on=args.verified_on,
    )
    _report_fact_written(
        args.repo, "lands", land_fact_filename(fact.mpn, fact.footprint)
    )
    return 0


def _cmd_facts_verify_rotation(args: argparse.Namespace) -> int:
    import math

    from kforge.cli.rotation_verify import run_verify_rotation
    from kforge.facts import load_rotations, same_pads
    from kforge.model import same_land
    from kforge.model.from_pcb import load_pcb
    from kforge.model.rotation_match import ORIGIN_AGREE_MM, fact_pads

    repo = Path(args.repo).resolve()
    pcb = Path(args.pcb) if args.pcb else discover(repo)[1]
    if pcb is None:
        print("no pcb found; pass --pcb")
        return 2
    design = load_pcb(pcb)

    part = design.parts.get(args.ref)
    existing = None
    elsewhere = ""
    incompatible = ""
    if part is not None and part.lcsc:
        fact = load_rotations(repo).on(part.lcsc, part.footprint)
        # A fact holds on the land it was measured on. One for another
        # footprint is not this part's fact, and a different angle here
        # does not contradict it.
        if fact and fact.footprint and not same_land(fact.footprint, part.footprint):
            elsewhere = f"{fact.footprint}, another footprint"
        elif fact and fact.pads and not same_pads(fact.pads, fact_pads(part)):
            elsewhere = f"a footprint called {fact.footprint} that is drawn differently"
        elif fact and fact.incompatible:
            incompatible = fact.incompatible
        elif fact:
            existing = fact.rotation

    result = run_verify_rotation(design, args.ref, existing_rotation=existing)
    m = result.match

    print(f"{result.ref} ({result.lcsc}): {m.n_pads} pads matched against EasyEDA")
    if result.pairing:
        print(f"  paired by polarity role: {result.pairing}")
    if result.other_footprints:
        others = "; ".join(
            f"{fp or '(no footprint)'} ({n} part{'s' if n != 1 else ''})"
            for fp, n in result.other_footprints
        )
        print(
            f"  {result.lcsc} also sits on {others}; "
            f"this residual is for {result.footprint or '(no footprint)'}"
        )
    if m.correction_deg is None or m.residual_mm is None:
        print(f"  INCONCLUSIVE: {m.note}")
        if incompatible:
            print(f"  the recorded fact says it does not fit: {incompatible}")
        if result.marks_deg is not None and existing == result.marks_deg:
            print(
                f"  the recorded fact ({existing}) is the angle that puts the "
                "dots together"
            )
        if result.turned_deg is not None and existing == result.turned_deg:
            print(
                f"  the recorded fact ({existing}) is the angle at which every "
                "pad lands"
            )
        if args.record and result.incompatible:
            from kforge.facts import rotation_fact_filename, write_rotation_fact

            written = write_rotation_fact(
                repo=repo,
                lcsc=result.lcsc,
                rotation=0,
                incompatible=result.incompatible,
                measured_by="kforge facts verify-rotation, "
                f"pairing by {result.paired_by}",
                residual_mm=round(m.residual_mm or 0.0, 3),
                footprint=result.footprint or "",
                note=args.note or "",
                contradicts=(
                    f"previous fact: {existing}" if existing is not None else ""
                ),
                pads=result.pads,
            )
            print(f"  recorded as incompatible with {written.footprint}")
            _report_fact_written(
                args.repo,
                "rotations",
                rotation_fact_filename(written.lcsc, written.footprint),
            )
            return 0
        elif args.record:
            print("  not recorded: only a part that fits no angle is recorded here")
        return 2

    print(
        f"  measured rotation {m.correction_deg} "
        f"(residual {m.residual_mm:.3f}mm, margin {m.margin_mm:.3f}mm)"
    )
    if m.worst_pad_fraction is not None:
        print(
            "  every EasyEDA pad centre is on its KiCad pad (worst "
            f"{m.worst_pad_fraction:.0%} of the way to the pad's edge)"
        )
    ox, oy = result.origin
    ex, ey = result.origin_by_extent
    disputed = math.hypot(ox - ex, oy - ey) > ORIGIN_AGREE_MM
    if not disputed:
        print(f"  EasyEDA origin at ({ox:.3f}, {oy:.3f}) mm in the footprint")
    else:
        # The pads' average leans toward the side with more pads, the
        # midpoint of their extent does not, and each is wrong on some
        # lands. Which is right here takes a look at both drawings.
        print(
            f"  EasyEDA origin NOT KNOWN: ({ox:.3f}, {oy:.3f}) mm by the pads' "
            f"average, ({ex:.3f}, {ey:.3f}) mm by the middle of their extent. "
            "Check where each footprint's origin sits on the body (EasyEDA's "
            "is usually the body centre) and give it with --origin DX,DY"
        )
    if m.note != "ok":
        print(f"  {m.note}")

    hint = _record_command(result.ref)
    if elsewhere:
        print(
            f"  the recorded fact was measured on {elsewhere}, and does not hold here"
        )
    elif incompatible:
        print(
            f"  DISAGREES with recorded fact, which says it does not fit: {incompatible}"
        )
    elif result.existing_rotation is None:
        print("  no recorded fact yet")
    elif result.agrees:
        print(f"  OK - agrees with recorded fact ({result.existing_rotation})")
    else:
        print(f"  DISAGREES with recorded fact ({result.existing_rotation})")
    disagrees = not elsewhere and (result.agrees is False or bool(incompatible))

    if args.origin:
        ox, oy = _parse_origin(args.origin)
        disputed = False
    if not args.record:
        print(f"  to record what was measured here: {hint}")
        return 1 if disagrees else 0
    if disputed:
        print("  not recorded: the origin is not known; give it with --origin DX,DY")
        return 2

    from kforge.facts import rotation_fact_filename, write_rotation_fact

    written = write_rotation_fact(
        repo=repo,
        lcsc=result.lcsc,
        rotation=m.correction_deg,
        measured_by="kforge facts verify-rotation",
        residual_mm=round(m.residual_mm, 3),
        footprint=result.footprint or "",
        note=args.note or "",
        contradicts=(
            f"previous fact: {'incompatible' if incompatible else result.existing_rotation}"
            if disagrees
            else ""
        ),
        origin=(ox, oy),
        pads=result.pads,
    )
    _report_fact_written(
        args.repo, "rotations", rotation_fact_filename(written.lcsc, written.footprint)
    )
    return 0


def _record_command(ref: str) -> str:
    """The command that records what verify-rotation measured, for someone
    to run. A reference comes from the board file, so it is quoted as one
    shell word whatever it holds."""
    import shlex

    return shlex.join(["kforge", "facts", "verify-rotation", ref, "--record"])


def _add_facts_subcommand(subparsers) -> None:
    facts = subparsers.add_parser("facts", help="query and record part facts")
    facts_sub = facts.add_subparsers(dest="facts_command", required=True)

    show = facts_sub.add_parser("show", help="print facts to stdout")
    show.add_argument(
        "what",
        choices=["rotations", "lands", "parts", "bias", "mating", "fab"],
        help="rotations, lands, parts and bias list the facts this repo sees"
        " (parts: what each part's datasheet asks for, pin by pin; bias: what"
        " each capacitor keeps under DC bias); fab lists each fab house's"
        " profile",
    )
    show.add_argument("--repo", default=".")
    show.set_defaults(func=_cmd_facts_show)

    coverage = facts_sub.add_parser(
        "coverage", help="report measured-rotation coverage against a board"
    )
    coverage.add_argument("--pcb", required=True)
    coverage.add_argument(
        "--repo",
        default=".",
        help="board repo; facts go to its kforge.facts/ overlay when it has one",
    )
    coverage.set_defaults(func=_cmd_facts_coverage)

    add_rotation = facts_sub.add_parser(
        "add-rotation",
        help="record a rotation measured some other way; "
        "verify-rotation --record writes the one it measures",
    )
    add_rotation.add_argument("lcsc", help="the part's LCSC number, like C25804")
    add_rotation.add_argument(
        "--repo",
        default=".",
        help="board repo; facts go to its kforge.facts/ overlay when it has one",
    )
    add_rotation.add_argument(
        "--rotation",
        type=int,
        required=True,
        help="degrees to add to KiCad's angle for the placement file",
    )
    add_rotation.add_argument(
        "--measured-by", required=True, help="how it was measured: the tool or method"
    )
    add_rotation.add_argument(
        "--residual",
        type=float,
        required=True,
        help="mm: the worst pad mismatch left at that rotation",
    )
    add_rotation.add_argument(
        "--footprint",
        required=True,
        help="the footprint it was measured on, as verify-rotation prints it: "
        "a fact holds on that land and no other",
    )
    add_rotation.add_argument(
        "--origin", default="",
        help="DX,DY mm: where EasyEDA's origin sits in the footprint, Y-up, as "
        "verify-rotation measures it; the CPL names that point",
    )  # fmt: skip
    add_rotation.add_argument(
        "--note", default="", help="anything a reader should know"
    )
    add_rotation.add_argument(
        "--contradicts", default="", help="a source this measurement disagrees with"
    )
    add_rotation.set_defaults(func=_cmd_facts_add_rotation)

    add_land = facts_sub.add_parser(
        "add-land", help="record a measured land-pattern fact"
    )
    add_land.add_argument("mpn", help="the manufacturer's part number")
    add_land.add_argument(
        "--repo",
        default=".",
        help="board repo; facts go to its kforge.facts/ overlay when it has one",
    )
    add_land.add_argument(
        "--footprint",
        required=True,
        help="footprint this land was measured for; one MPN can have several",
    )
    add_land.add_argument(
        "--pad",
        action="append",
        required=True,
        metavar="X,Y,SX,SY",
        help="one pad's x,y,size_x,size_y in mm; repeat per pad. "
        "A negative x or y needs --pad=-X,Y,SX,SY (with =), or argparse "
        "reads the leading '-' as a new flag",
    )
    add_land.add_argument(
        "--source", required=True, help="the datasheet and page, or the measurement"
    )
    add_land.add_argument(
        "--verified-on", help="the date it was checked, YYYY-MM-DD (default: today)"
    )
    add_land.set_defaults(func=_cmd_facts_add_land)

    generate_land = facts_sub.add_parser(
        "generate-land",
        help="derive a two-pad chip land from datasheet dimensions, "
        "independently check it, and write it only if the check passes",
    )
    generate_land.add_argument("mpn", help="the manufacturer's part number")
    generate_land.add_argument(
        "--repo",
        default=".",
        help="board repo; facts go to its kforge.facts/ overlay when it has one",
    )
    generate_land.add_argument(
        "--footprint",
        required=True,
        help="footprint this land is generated for; one MPN can have several",
    )
    generate_land.add_argument(
        "--pad-w", type=float, required=True, dest="pad_w", metavar="MM",
        help="pad size along the part's length",
    )  # fmt: skip
    generate_land.add_argument(
        "--pad-h", type=float, required=True, dest="pad_h", metavar="MM",
        help="pad size across the part",
    )  # fmt: skip
    generate_land.add_argument(
        "--pad-dx", type=float, required=True, dest="pad_dx", metavar="MM",
        help="from the part's centre to each pad's centre",
    )  # fmt: skip
    generate_land.add_argument(
        "--body-x", type=float, required=True, dest="body_x", metavar="MM",
        help="the part body's length, from the datasheet",
    )  # fmt: skip
    generate_land.add_argument(
        "--body-y", type=float, required=True, dest="body_y", metavar="MM",
        help="the part body's width, from the datasheet",
    )  # fmt: skip
    generate_land.add_argument(
        "--fillet",
        choices=["in", "out"],
        required=True,
        help="'out' if the land extends past the body outline, 'in' if it "
        "sits inside it (IPC-7351B Level C)",
    )
    generate_land.add_argument(
        "--pitch",
        type=float,
        metavar="MM",
        help="centre-to-centre spacing to the nearest neighbour using this "
        "land, to check for collision; omit to skip that check",
    )
    generate_land.add_argument(
        "--min-gap", type=float, default=0.15, dest="min_gap", metavar="MM",
        help="least copper gap to the neighbour at --pitch (default: 0.15)",
    )  # fmt: skip
    generate_land.add_argument(
        "--source", required=True, help="the datasheet and page the dimensions are from"
    )
    generate_land.add_argument(
        "--verified-on", help="the date it was checked, YYYY-MM-DD (default: today)"
    )
    generate_land.set_defaults(func=_cmd_facts_generate_land)

    verify_rotation = facts_sub.add_parser(
        "verify-rotation",
        help="check a recorded rotation fact against EasyEDA's own footprint",
    )
    verify_rotation.add_argument("ref", help="reference designator, e.g. U2")
    verify_rotation.add_argument("--repo", default=".")
    verify_rotation.add_argument("--pcb")
    verify_rotation.add_argument(
        "--record",
        action="store_true",
        help="write what was measured as this part's rotation fact: angle, "
        "origin, footprint and where its pads sit",
    )
    verify_rotation.add_argument(
        "--note", default="", help="with --record: a note kept in the fact"
    )
    verify_rotation.add_argument(
        "--origin",
        default="",
        help="with --record: DX,DY mm, where EasyEDA's origin sits in the "
        "footprint, Y-up, in place of the measured one; needed when the "
        "measurement cannot settle it",
    )
    verify_rotation.set_defaults(func=_cmd_facts_verify_rotation)


def _cmd_source_search(args: argparse.Namespace) -> int:
    import json

    from kforge.source.jlcpcb import row, search

    keyword = " ".join(args.keyword)
    hits = search(keyword)
    if args.json:
        print(json.dumps(hits, indent=2))
        return 0
    if not hits:
        print(f"no results for {keyword!r}")
        return 1
    print(
        f"{'LCSC':<10} {'library':<8} {'stock':>8}  {'@100':>8}  "
        f"{'brand':<18} {'MPN':<26} description"
    )
    for c in hits:
        print(row(c))
    return 0


def _cmd_source_basic_alt(args: argparse.Namespace) -> int:
    from concurrent.futures import ThreadPoolExecutor

    from kforge.board.place import _refkey
    from kforge.model.from_pcb import load_pcb
    from kforge.source.basic_alt import (
        KINDS,
        alternatives,
        attribute,
        is_extended_passive,
        rating,
    )
    from kforge.source.jlcpcb import SourceError, basic_parts, lookup
    from kforge.source.reply import printable

    design = load_pcb(Path(args.pcb))
    refs: dict[str, list[str]] = {}
    for ref, p in design.parts.items():
        if p.in_bom and not p.dnp and p.lcsc:
            refs.setdefault(p.lcsc, []).append(ref)

    def ask(lcsc):
        try:
            return lcsc, lookup(lcsc), None
        except SourceError as e:
            return lcsc, None, e

    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(ask, sorted(refs)))
    failed = [(lcsc, e) for lcsc, _, e in answers if e is not None]
    extended = [
        (lcsc, hit) for lcsc, hit, _ in answers if hit and is_extended_passive(hit)
    ]

    basics: dict[str, list[dict]] = {}
    shown = 0
    for lcsc, hit in extended:
        package = hit.get("componentSpecificationEn") or ""
        if package not in basics:
            try:
                basics[package] = basic_parts(package)
            except SourceError as e:
                failed.append((f"Basic {package}", e))
                basics[package] = []
                continue
        alts = alternatives(hit, basics[package])
        if not alts:
            continue
        shown += 1
        name = KINDS[hit["componentTypeEn"]]
        who = " ".join(sorted(refs[lcsc], key=_refkey))
        print(
            printable(
                f"{who}: {lcsc} {attribute(hit, name)}{rating(hit)} {package}, Extended"
            )
        )
        for a in alts:
            b = a.hit
            change = "same value" if a.change == 0 else f"{a.change:+.0%}"
            print(
                printable(
                    f"    {b['componentCode']:<10} {attribute(b, name):<8} {change:<11}"
                    f"{rating(b)}  stock {b.get('stockCount', 0):,}"
                )
            )
    print(
        f"{len(refs)} LCSC part(s), {len(extended)} Extended resistor(s) or"
        f" capacitor(s), {shown} with a Basic alternative"
    )
    for what, e in failed:
        print(f"could not look up {what}: {e}", file=sys.stderr)
    return 1 if failed else 0


def _add_source_subcommand(subparsers) -> None:
    source = subparsers.add_parser("source", help="query part supplier catalogues")
    source_sub = source.add_subparsers(dest="source_command", required=True)

    search = source_sub.add_parser("search", help="search JLCPCB's assembly catalogue")
    search.add_argument(
        "keyword", nargs="+", help="a part number, value or description to look for"
    )
    search.add_argument(
        "--json", action="store_true", help="print the catalogue's own records as JSON"
    )
    search.set_defaults(func=_cmd_source_search)

    alt = source_sub.add_parser(
        "basic-alt",
        help="list the board's Extended resistors and capacitors that a Basic part"
        " of the same package could replace, and the value change it would take",
    )
    alt.add_argument("--pcb", required=True, help="the board whose BOM to look at")
    alt.set_defaults(func=_cmd_source_basic_alt)


def _cmd_ampacity_check(args: argparse.Namespace) -> int:
    from kforge.cli.ampacity import run_ampacity_check
    from kforge.model.from_pcb import load_pcb

    repo = Path(args.repo).resolve()
    pcb = Path(args.pcb) if args.pcb else discover(repo)[1]
    if pcb is None:
        print("no pcb found; pass --pcb")
        return 2
    design = load_pcb(pcb)
    layers = (
        tuple(args.layers.split(",")) if args.layers else design.stackup.copper_layers
    )
    if not layers:
        print("no copper layers found on this board; pass --layers")
        return 2

    result = run_ampacity_check(
        design,
        layers,
        args.net,
        args.source,
        steady_a=args.steady,
        fault_a=args.fault,
        dt_c=args.dt,
        r_max_mm=args.r_max,
        r_step_mm=args.r_step,
    )

    print(
        f"sweeping r={result.r_min_mm:.2f}..{result.r_max_mm:.1f}mm ({len(layers)} layers)\n"
    )
    print(f"BOTTLENECK at r={result.r_at_mm:.2f}mm")
    print(f"  IPC-2221 ampacity at {args.dt:.0f}K rise: {result.amps:.2f} A\n")
    print(f"  steady  {result.steady_a:.2f} A -> margin {result.steady_margin:.2f}x")
    print(f"  fault   {result.fault_a:.2f} A -> margin {result.fault_margin:.2f}x\n")

    if result.survives_fault:
        print(f"OK - survives fault current ({result.fault_margin:.2f}x margin)")
        return 0
    print(f"FAULT CURRENT NOT SURVIVED ({result.fault_margin:.2f}x margin)")
    return 1


def _add_ampacity_subcommand(subparsers) -> None:
    ampacity = subparsers.add_parser(
        "ampacity", help="measure real copper cross-section against a net's current"
    )
    ampacity_sub = ampacity.add_subparsers(dest="ampacity_command", required=True)

    check = ampacity_sub.add_parser(
        "check", help="sweep a net's source connector for the narrowest copper path"
    )
    check.add_argument("--repo", default=".")
    check.add_argument("--pcb")
    check.add_argument("--net", required=True, help="the net that carries the current")
    check.add_argument(
        "--source",
        required=True,
        help="reference designator forming the source, e.g. J1",
    )
    check.add_argument("--steady", type=float, required=True, help="steady-state amps")
    check.add_argument(
        "--fault", type=float, required=True, help="fault-condition amps"
    )
    check.add_argument("--dt", type=float, default=10.0, help="temperature rise, K")
    check.add_argument("--layers", help="comma-separated; default: all copper layers")
    check.add_argument(
        "--r-max", type=float, default=20.0, dest="r_max", metavar="MM",
        help="how far from the source to look for a narrow place (default: 20)",
    )  # fmt: skip
    check.add_argument(
        # Kept so a script that passes it still runs: each circle's
        # crossings are now worked out exactly, not sampled.
        "--samples", type=int, default=360, help=argparse.SUPPRESS,
    )  # fmt: skip
    check.add_argument(
        "--r-step", type=float, default=0.2, dest="r_step", metavar="MM",
        help="spacing between one circle and the next (default: 0.2)",
    )  # fmt: skip
    check.set_defaults(func=_cmd_ampacity_check)


def _cmd_decisions_lint(args: argparse.Namespace) -> int:
    from kforge.cli.decisions import lint_decisions_file

    r = lint_decisions_file(Path(args.path))
    for gap in r.numbering_gaps:
        print(f"numbering: {gap}")
    for item in r.open_items_missing_location:
        print(f"open item names no answer location: {item}")
    if r.ok:
        print(f"clean: {len(r.numbers)} decisions numbered sequentially")
    return 0 if r.ok else 1


def _add_decisions_subcommand(subparsers) -> None:
    decisions = subparsers.add_parser(
        "decisions", help="check a decisions.md file's format discipline"
    )
    decisions_sub = decisions.add_subparsers(dest="decisions_command", required=True)

    lint = decisions_sub.add_parser(
        "lint", help="check sequential numbering and Open-list location cues"
    )
    lint.add_argument("path", help="the decisions.md file to check")
    lint.set_defaults(func=_cmd_decisions_lint)


def _cmd_doctor(args: argparse.Namespace) -> int:
    from kforge.cli.doctor import run_doctor

    checks = run_doctor(Path(args.repo).resolve())
    passed = all(c.ok or c.needed_for for c in checks)
    if args.json:
        import json

        def status(c):
            return "ok" if c.ok else ("miss" if c.needed_for else "fail")

        listed = [
            {"name": c.name, "status": status(c), "detail": c.detail,
             "needed_for": c.needed_for}
            for c in checks
        ]  # fmt: skip
        print(json.dumps({"ok": passed, "checks": listed}, indent=2))
        return 0 if passed else 1
    for c in checks:
        tag = "OK  " if c.ok else ("MISS" if c.needed_for else "FAIL")
        need = f" (needed for {c.needed_for})" if c.needed_for and not c.ok else ""
        print(f"{tag}  {c.name:<12} {c.detail}{need}")
    return 0 if passed else 1


def _add_doctor_subcommand(subparsers) -> None:
    doctor = subparsers.add_parser(
        "doctor", help="check whether a board repo is ready for kforge"
    )
    doctor.add_argument("repo", nargs="?", default=".")
    doctor.add_argument(
        "--json",
        action="store_true",
        help="print the checks as one JSON document: ok, fail, or miss with "
        "the commands a missing tool blocks",
    )
    doctor.set_defaults(func=_cmd_doctor)


def _cmd_new(args: argparse.Namespace) -> int:
    from kforge.scaffold import new_board

    dest = Path(args.dir)
    written = new_board(dest, name=args.name, fab=args.fab)
    print(f"wrote {len(written)} files to {dest}:")
    for path in written:
        print(f"  {path}")
    print(f"next: cd {dest}, then `mise install`, `mise run setup` and `kforge next`")
    return 0


def _add_new_subcommand(subparsers) -> None:
    new = subparsers.add_parser(
        "new",
        help="start a board repo that runs the whole pipeline",
        description="Write a small, complete starter board into a new or empty"
        " folder: a SKiDL circuit, outline, placements, the fab house's design"
        " rules, mise tasks for each step, a decisions log and agent notes."
        " Only writes files; nothing is fetched or run.",
    )
    new.add_argument("dir", help="the folder to create or fill; must be empty")
    new.add_argument("--name", help="board name (default: the folder's name)")
    new.add_argument(
        "--fab", default="jlcpcb", help="fab house profile (default: jlcpcb)"
    )
    new.set_defaults(func=_cmd_new)


def _cmd_next(args: argparse.Namespace) -> int:
    import json

    from kforge.cli.next import as_json, as_text, survey

    repo = Path(args.repo).resolve()
    states = survey(repo)
    if args.json:
        print(json.dumps(as_json(repo, states), indent=2))
    else:
        print(as_text(states), end="")
    return 0


def _add_next_subcommand(subparsers) -> None:
    nxt = subparsers.add_parser(
        "next",
        help="say where each board is in the pipeline and what to do next",
        description="Read the repo and print, for each board, which stages"
        " are done, which one is next, the commands that take it and the gate"
        " that checks it. Only reads files: nothing is written, fetched or run.",
    )
    nxt.add_argument("repo", nargs="?", default=".")
    nxt.add_argument("--json", action="store_true", help="print JSON for an agent")
    nxt.set_defaults(func=_cmd_next)


def _cmd_bom_diff(args: argparse.Namespace) -> int:
    from kforge.model.diff import bom_diff
    from kforge.model.from_pcb import load_pcb

    a = load_pcb(Path(args.pcb_a))
    b = load_pcb(Path(args.pcb_b))
    d = bom_diff(a, b)

    if not (d.added or d.removed or d.changed):
        print("no BOM differences")
        return 0

    for ref in d.added:
        print(f"+ {ref}")
    for ref in d.removed:
        print(f"- {ref}")
    for ref, diffs in d.changed:
        print(f"~ {ref}: {', '.join(diffs)}")
    return 1


def _cmd_bom_html(args: argparse.Namespace) -> int:
    from kforge.model.from_pcb import load_pcb
    from kforge.report.bom_html import render_bom_html

    repo = Path(args.repo).resolve()
    pcb = Path(args.pcb) if args.pcb else discover(repo)[1]
    if pcb is None:
        print("no .kicad_pcb found; pass one explicitly or write kforge.toml")
        return 2

    design = load_pcb(pcb)
    out = Path(args.output)
    out.write_text(render_bom_html(design))
    print(f"wrote {out} ({len(design.parts)} part(s))")
    return 0


def _add_bom_subcommand(subparsers) -> None:
    bom = subparsers.add_parser("bom", help="inspect and compare board BOMs")
    bom_sub = bom.add_subparsers(dest="bom_command", required=True)

    diff = bom_sub.add_parser(
        "diff", help="diff parts between two .kicad_pcb revisions"
    )
    diff.add_argument("pcb_a", help="the earlier board file (.kicad_pcb)")
    diff.add_argument("pcb_b", help="the later board file (.kicad_pcb)")
    diff.set_defaults(func=_cmd_bom_diff)

    html = bom_sub.add_parser(
        "html", help="write a self-contained interactive BOM/placement HTML report"
    )
    html.add_argument("pcb", nargs="?", help="defaults to the repo's own .kicad_pcb")
    html.add_argument("--repo", default=".")
    html.add_argument(
        "--out", "-o", "--output", dest="output", default="bom.html",
        help="the HTML file to write (default: bom.html)",
    )  # fmt: skip
    html.set_defaults(func=_cmd_bom_html)


def _cmd_harness_sync(args: argparse.Namespace) -> int:
    from kforge.harness.sync import sync_repo

    repos = [Path(r).resolve() for r in (args.repo or ["."])]
    for repo in repos:
        result = sync_repo(repo)
        print(f"{result:<9} {repo}")
    return 0


def _add_harness_subcommand(subparsers) -> None:
    harness = subparsers.add_parser("harness", help="sync generated hardware rules")
    harness_sub = harness.add_subparsers(dest="harness_command", required=True)

    sync = harness_sub.add_parser(
        "sync", help="write the generated CLAUDE.md block and mise tasks"
    )
    sync.add_argument("repo", nargs="*", help="repos to sync (default: cwd)")
    sync.set_defaults(func=_cmd_harness_sync)


# Only the fallback for a board that declares no stackup. The real default is
# computed per board pair by _diff_layer_plan.
_DEFAULT_DIFF_LAYERS = ("F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "Edge.Cuts")
_NON_COPPER_DIFF_LAYERS = ("F.SilkS", "B.SilkS", "Edge.Cuts")


def _diff_layer_plan(design_a, design_b) -> tuple[tuple[str, ...], str | None]:
    """Which layers to diff for these two revisions, and anything the reader
    needs told about the choice.

    Every copper layer both revisions have, not just the outer two. The
    original default (F.Cu, B.Cu, silk, edge) skipped inner layers entirely,
    and the 2026-08-20 ICARUS report found what that costs: a zone clearance
    change that took 209 mm2 - 28.6% - out of an In1.Cu ground plane printed
    0.0% on all five default layers. The one layer PCB-ZONEFILL exists to
    protect was the one the diff omitted.

    Copper only where both revisions have it: plotting a layer one revision
    lacks compares real copper against an empty page, which reads as "all of
    it changed" and tells you nothing about either board.
    """
    a = tuple(design_a.stackup.copper_layers)
    b = tuple(design_b.stackup.copper_layers)
    if not a or not b:
        return _DEFAULT_DIFF_LAYERS, (
            "a revision declares no copper stackup; diffing the default layers"
        )
    common = tuple(layer for layer in a if layer in set(b))
    note = None
    if len(a) != len(b) or set(a) != set(b):
        dropped = sorted(set(a) ^ set(b))
        note = (
            f"revisions have different copper stackups ({len(a)} layer(s) vs "
            f"{len(b)}); diffing the {len(common)} in common, skipping "
            f"{', '.join(dropped)}"
        )
    return common + _NON_COPPER_DIFF_LAYERS, note


def _parse_layers(value: str | None) -> tuple[str, ...]:
    """Strip around the commas: `--layers "F.Cu, B.Cu"` is the natural thing
    to type, and passing " B.Cu" through verbatim makes kicad-cli reject the
    layer halfway through the run, after the first PNG is already on disk."""
    if value is None:
        return _DEFAULT_DIFF_LAYERS
    layers = tuple(part.strip() for part in value.split(",") if part.strip())
    if not layers:
        raise ForgeError("--layers names no layers")
    return layers


def _format_changed_pct(fraction: float) -> str:
    """One differing pixel is enough to exit 1, and on a 2M-pixel plot that
    rounds to 0.0% - which would read as "identical" beside a nonzero exit
    code. Say "<0.1%" instead."""
    pct = 100 * fraction
    if fraction <= 0:
        return "  0.0%"
    if pct < 0.05:
        return " <0.1%"
    return f"{pct:5.1f}%"


def _cmd_board_join(args: argparse.Namespace) -> int:
    from kforge.board import join

    r = join(
        Path(args.work), args.src, args.dst, mirror=args.mirror,
        lead_mm=args.lead, width_mm=args.width, layer=args.layer, pads=args.pad,
    )  # fmt: skip
    print(f"joined: {r.tracks} tracks {_to(args)}")
    return 0


def _cmd_board_diff(args: argparse.Namespace) -> int:
    try:
        from kforge.report.board_diff import diff_layers
    except ImportError as e:
        raise ForgeError(
            f"board diff needs resvg-py and Pillow ({e}); reinstall kforge"
        ) from e

    from kforge.model.from_pcb import load_pcb

    pcb_a, pcb_b = Path(args.pcb_a), Path(args.pcb_b)
    if args.layers:
        layers, note = _parse_layers(args.layers), None
    else:
        layers, note = _diff_layer_plan(load_pcb(pcb_a), load_pcb(pcb_b))
    if note:
        print(f"note: {note}")

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    changed_any = False
    for d in diff_layers(pcb_a, pcb_b, layers):
        png = out_dir / f"{d.layer.replace('.', '_')}.png"
        png.write_bytes(d.png_bytes)
        # Both numbers, because neither is enough on its own: the percentage is
        # of the whole page, so losing 28.6% of a ground plane reads as 0.3%,
        # while an area alone doesn't say whether that is a lot for this board.
        print(
            f"{d.layer:<10} {_format_changed_pct(d.changed_fraction)} "
            f"{d.changed_mm2:9.2f} mm2 changed  -> {png}"
        )
        changed_any = changed_any or d.changed_fraction > 0
    return 1 if changed_any else 0


def _add_board_subcommand(subparsers) -> None:
    board = subparsers.add_parser("board", help="inspect and compare board revisions")
    board_sub = board.add_subparsers(dest="board_command", required=True)

    diff = board_sub.add_parser(
        "diff", help="pixel-diff two .kicad_pcb revisions, per layer"
    )
    diff.add_argument("pcb_a", help="the earlier board file (.kicad_pcb)")
    diff.add_argument("pcb_b", help="the later board file (.kicad_pcb)")
    diff.add_argument(
        "--layers",
        help=f"comma-separated layer list (default: {','.join(_DEFAULT_DIFF_LAYERS)})",
    )
    diff.add_argument(
        "--out", "-o", "--output", dest="output", default="board-diff",
        help="the folder the pictures are written to (default: board-diff)",
    )  # fmt: skip
    diff.set_defaults(func=_cmd_board_diff)

    bsync = board_sub.add_parser(
        "sync",
        help="build or update a .kicad_pcb from a schematic's netlist "
        "(headless Update PCB from Schematic), with outline and placements",
    )
    src = bsync.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--sch", help="root .kicad_sch; its netlist is exported with kicad-cli"
    )
    src.add_argument("--netlist", help="a KiCad netlist file")
    bsync.add_argument("--pcb", required=True)
    bsync.add_argument(
        "--outline", help="DXF with the outline and keep-outs, y up, origin bottom-left"
    )
    bsync.add_argument(
        "--layer",
        action="append",
        default=[],
        metavar="DXF=KICAD",
        help="map a DXF layer to a board layer (default OUTLINE=Edge.Cuts); repeatable",
    )
    bsync.add_argument(
        "--place",
        action="append",
        help="TOML of placements in the outline's frame: [place.U1] x, y, rot, side;"
        " repeatable, a part in at most one file",
    )
    bsync.add_argument(
        "--zone",
        action="append",
        default=[],
        metavar="NET=LAYER",
        help="pour NET over the whole outline on LAYER (or LAYER,LAYER), filled; repeatable",
    )
    bsync.add_argument(
        "--keepout",
        action="append",
        default=[],
        metavar="DXF_LAYER",
        help="no copper on any layer within that DXF layer's extent; repeatable",
    )
    bsync.add_argument(
        "--pours",
        action="append",
        default=[],
        metavar="TOML",
        help="[[pour]] tables, each a net, its layers and an outline of points in the"
        " outline drawing's frame: that net's copper over that outline, above the"
        " planes, pads joined solidly; repeatable",
    )
    bsync.add_argument(
        "--parts-keepout",
        action="append",
        default=[],
        metavar="DXF_LAYER",
        help="no footprints inside each closed loop on that DXF layer, copper allowed; repeatable",
    )
    bsync.add_argument(
        "--power-layer",
        action="append",
        default=[],
        metavar="LAYER",
        help="type a copper layer as power: a plane the router keeps tracks off",
    )
    bsync.add_argument(
        "--refresh",
        action="store_true",
        help="reload every footprint from its library, keeping its place",
    )
    bsync.add_argument(
        "--no-model",
        action="append",
        default=[],
        metavar="REF",
        help="leave this part's 3D model out: for a library footprint whose model"
        " its library does not ship; repeatable, pass on every sync",
    )
    bsync.add_argument(
        "--repo", default=".",
        help="board repo, for its kforge.toml: [board.pour] sets how zones and"
        " pours are filled",
    )  # fmt: skip
    bsync.add_argument("--copper-layers", type=int, help="for a new board only")
    bsync.add_argument(
        "--thickness", type=float, help="board thickness in mm, new board only"
    )
    bsync.set_defaults(func=_cmd_board_sync)

    broute = board_sub.add_parser(
        "route", help="autoroute a .kicad_pcb with Freerouting, replacing its routing"
    )
    broute.add_argument("--pcb", required=True)
    broute.add_argument(
        "--engine", choices=("freerouting", "grid"), default="freerouting",
        help="freerouting (the default), or grid: kforge's own negotiated grid"
        " router, for small dense boards (up to about 50 x 50 mm at 0.025 mm),"
        " set up in kforge.toml's [board.grid_route]",
    )  # fmt: skip
    broute.add_argument(
        "--repo", default=".", help="board repo, for its kforge.toml (--engine grid)"
    )
    broute.add_argument(
        "--freerouting",
        help="Freerouting jar (default: KFORGE_FREEROUTING_JAR or ~/.cache/kforge)",
    )
    broute.add_argument(
        "--passes", type=int, default=None,
        help="the most passes the router may make (default: 20 for Freerouting;"
        " for the grid, its passes setting, else 80)",
    )  # fmt: skip
    broute.add_argument(
        "--fresh", action="store_true", help="delete all tracks and vias before routing"
    )
    broute.add_argument(
        "--net", action="append",
        help="route only this net's unlocked copper, holding all other copper "
        "and its locked copper; a net with nothing unconnected is left as it "
        "is; repeatable",
    )  # fmt: skip
    broute.set_defaults(func=_cmd_board_route)

    bstitch = board_sub.add_parser(
        "stitch",
        help="via each stranded pad, track end and pour island of a plane net to its plane",
    )
    bstitch.add_argument("--pcb", required=True)
    bstitch.add_argument("--net", action="append", required=True, help="repeatable")
    bstitch.add_argument(
        "--clearance", type=float, default=None,
        help="mm, the least clearance to other nets' copper; default: the board's"
        " own rules (net classes, hole, edge, local and custom), which always apply",
    )  # fmt: skip
    bstitch.add_argument(
        "--track", type=float, default=None,
        help="mm, the width of every track it adds; default: each net's class track width",
    )  # fmt: skip
    bstitch.add_argument(
        "--search", type=float, default=3.0, help="mm to look for a spot"
    )
    bstitch.add_argument(
        "--pad", action="append", default=[], metavar="REF:PAD",
        help="a via beside this pad (each pad with this number) even though it is connected; repeatable",
    )  # fmt: skip
    bstitch.add_argument(
        "--in-pad", action="append", default=[], metavar="REF:PAD",
        help="a via at the centre of every pad with this number (plugged,"
        " capped boards only); repeatable",
    )  # fmt: skip
    bstitch.add_argument(
        "--have", type=float, default=1.0,
        help="mm: --pad skips a pad with a via of its net this close already",
    )  # fmt: skip
    _edits_in_place(bstitch, _cmd_board_stitch)

    bfan = board_sub.add_parser(
        "fanout",
        help="locked stub (and via) off each pad of tight parts, before routing",
    )
    bfan.add_argument("--pcb", required=True)
    bfan.add_argument("--ref", action="append", required=True, help="repeatable")
    bfan.add_argument("--net", action="append", default=[], help="only these nets")
    bfan.add_argument(
        "--width", type=float, default=None,
        help="mm, the width of every stub; default: each net's class track width",
    )  # fmt: skip
    bfan.add_argument(
        "--length", type=float, default=0.4, help="stub length past the pad, mm"
    )
    bfan.add_argument("--no-via", action="store_true", help="stubs only")
    bfan.add_argument(
        "--to-pour",
        action="store_true",
        help="join each pad to its own net's pour (sync --pours): a lead --length out,"
        " then to the nearest clear point inside it, with a via if it is on another layer",
    )
    bfan.add_argument(
        "--reach", type=float, default=3.0, help="with --to-pour: how far to look, mm"
    )
    bfan.add_argument(
        "--clearance", type=float, default=None,
        help="mm, the least clearance to other nets' copper; default: the board's"
        " own rules (net classes, hole, edge, local and custom), which always apply",
    )  # fmt: skip
    _edits_in_place(bfan, _cmd_board_fanout)

    bjoin = board_sub.add_parser(
        "join",
        help="pad n of one part to pad n (or N+1-n) of another: out, across, in, on one layer",
    )
    bjoin.add_argument("--pcb", required=True)
    bjoin.add_argument("--from", dest="src", required=True, help="reference")
    bjoin.add_argument("--to", dest="dst", required=True, help="reference")
    bjoin.add_argument("--mirror", action="store_true", help="pad n to pad N+1-n")
    bjoin.add_argument(
        "--lead", type=float, default=1.0, help="straight out of each pad, mm"
    )
    bjoin.add_argument(
        "--width",
        type=float,
        default=None,
        help="mm, the width of every track; default: each net's class track width",
    )
    bjoin.add_argument(
        "--layer", default="F.Cu", help="the copper layer to draw on (default: F.Cu)"
    )
    bjoin.add_argument(
        "--pad",
        action="append",
        default=[],
        help="join only this pad of --from; repeatable",
    )
    _edits_in_place(bjoin, _cmd_board_join)

    bun = board_sub.add_parser("unroute", help="delete every unlocked track and via")
    bun.add_argument("--pcb", required=True)
    bun.add_argument("--all", action="store_true", help="locked fanout too")
    bun.add_argument(
        "--net", action="append", default=[],
        help="only this net's tracks and vias, locked or not; repeatable",
    )  # fmt: skip
    _edits_in_place(bun, _cmd_board_unroute)

    bclean = board_sub.add_parser(
        "clean", help="delete every dangling via, locked fanout vias included"
    )
    bclean.add_argument("--pcb", required=True)
    _edits_in_place(bclean, _cmd_board_clean)

    bfix = board_sub.add_parser(
        "fixvias",
        help="size every via to its net class and move vias out of SMD pads and crowding",
    )
    bfix.add_argument("--pcb", required=True)
    bfix.add_argument(
        "--clearance", type=float, default=None,
        help="mm, the least clearance to other nets' copper; default: the board's"
        " own rules (net classes, hole, edge, local and custom), which always apply",
    )  # fmt: skip
    bfix.add_argument("--search", type=float, default=3.0, help="mm to look for a spot")
    bfix.add_argument(
        "--plane-net", action="append", default=[],
        help="a stuck via on this net is removed and re-stitched; repeatable",
    )  # fmt: skip
    _edits_in_place(bfix, _cmd_board_fixvias)

    bwide = board_sub.add_parser(
        "widen",
        help="widen a net's tracks as far as clearance allows, held to KiCad's DRC",
    )
    bwide.add_argument("--pcb", required=True)
    bwide.add_argument("--net", action="append", required=True, help="repeatable")
    bwide.add_argument(
        "--width", type=float, required=True, help="mm, the width to aim for"
    )
    bwide.add_argument(
        "--step", type=float, default=0.05, help="mm, how far each try steps down"
    )
    bwide.add_argument(
        "--clearance", type=float, default=None,
        help="mm, the least clearance to other nets' copper; KiCad's own rules"
        " (net classes, local and custom rules) always apply",
    )  # fmt: skip
    _edits_in_place(bwide, _cmd_board_widen)

    blab = board_sub.add_parser(
        "labels",
        help="place each reference label clear of pads, silkscreen and the edge,"
        " or move it to Fab",
    )
    blab.add_argument("--pcb", required=True)
    blab.add_argument("--height", type=float, default=1.0, help="mm, text height")
    blab.add_argument("--thickness", type=float, default=0.15, help="mm, stroke")
    _edits_in_place(blab, _cmd_board_labels)

    besc = board_sub.add_parser(
        "escape-report",
        help="count the via sites round each fine-pitch part against the nets"
        " that need one; run before routing",
        description="For each part of 8 pads or more at --pitch or finer: its"
        " signal nets (nets of two pads or more that no declared zone pours),"
        " the vias of those nets already within --reach of its courtyard, and"
        " how many more vias fit there, packed a via plus a clearance apart and"
        " clear of all copper on every layer. ICARUS Rev B's nRF had about one"
        " for each of its 32 nets and never routed on standard vias. A report,"
        " never a gate.",
    )
    besc.add_argument("--pcb", required=True)
    besc.add_argument("--reach", type=float, default=1.0, help="mm round the courtyard")
    besc.add_argument(
        "--pitch", type=float, default=0.5, help="mm, finest pitch to count"
    )
    besc.add_argument(
        "--via", type=float, help="mm, via diameter; default: the Default net class's"
    )
    besc.add_argument(
        "--clearance", type=float, help="mm; default: the Default net class's"
    )
    besc.set_defaults(func=_cmd_board_escape_report)

    bfab = board_sub.add_parser(
        "fab",
        help="write a JLCPCB, PCBWay or NextPCB package: gerbers.zip, bom.csv and"
        " cpl.csv,"
        " for the house kforge.toml names",
    )
    bfab.add_argument("--pcb", required=True)
    bfab.add_argument("--out", required=True, help="directory to write into")
    bfab.add_argument(
        "--force",
        action="store_true",
        help="write even where the folder holds another board's package",
    )
    bfab.add_argument(
        "--repo", default=".", help="board repo, for its kforge.toml and kforge.facts/"
    )
    bfab.add_argument(
        "--fab",
        help="fab house: jlcpcb, pcbway or nextpcb; default: the board's kforge.toml"
        " fab,"
        " else jlcpcb",
    )
    bfab.set_defaults(func=_cmd_board_fab)

    brules = board_sub.add_parser(
        "rules",
        help="raise the board's design rules to its fab house's floor; never"
        " loosens one",
        description="Raise every design rule in the board's project file that is"
        " under the fab house's floor up to it, for the board's own layer count"
        " and copper weight. A rule already at or above the floor is kept, so a"
        " stricter minimum someone chose stays. PCB-ARMED and FAB-DFM check the"
        " same rules.",
    )
    brules.add_argument("--pcb", required=True)
    brules.add_argument("--repo", default=".", help="board repo, for its kforge.toml")
    brules.add_argument(
        "--fab", help="the house to take the floors from; default: kforge.toml's fab"
    )
    brules.add_argument(
        "--dry-run",
        action="store_true",
        help="say what would be raised; the project file is not written",
    )
    brules.set_defaults(func=_cmd_board_rules)

    bstep = board_sub.add_parser(
        "step",
        help="write the fitted board as STEP, refusing scaled models, checking"
        " every modelled part came out at the height its body fact gives, and"
        " adding each connector's mated plug from its plug fact",
    )
    bstep.add_argument("--pcb", required=True)
    bstep.add_argument("--out", required=True, help="the .step file to write")
    bstep.add_argument(
        "--repo",
        default=".",
        help="the board repo, whose own body and plug facts count too (default: here)",
    )
    bstep.add_argument(
        "--no-plugs",
        action="store_true",
        help="leave the mated plugs out: the STEP holds only what KiCad wrote",
    )
    bstep.set_defaults(func=_cmd_board_step)

    bplace = board_sub.add_parser(
        "place",
        help="pack every unanchored two-pad part beside the pins it serves, writing"
        " a placement TOML for sync",
    )
    bplace.add_argument("--pcb", required=True, help="a board synced with its anchors")
    bplace.add_argument(
        "--anchors",
        action="append",
        required=True,
        help="placement TOML(s) of the parts placed by hand; repeatable",
    )
    bplace.add_argument("--out", required=True, help="the placement TOML to write")
    bplace.add_argument(
        "--side", choices=("F", "B"), default="F",
        help="the side of the board to pack onto, front or back (default: F)",
    )  # fmt: skip
    bplace.add_argument(
        "--pin",
        action="append",
        default=[],
        help="REF=REF:PAD aims a part at one pad, e.g. C9=U4:9; repeatable",
    )
    bplace.add_argument(
        "--first", action="append", default=[], help="pack this net's parts first"
    )
    bplace.add_argument(
        "--keepout",
        action="append",
        default=[],
        help="DXF:LAYER, every closed loop on it kept clear of packed parts only"
        " (not written to the board); repeatable",
    )
    bplace.add_argument("--gap", type=float, default=0.05, help="mm between courtyards")
    bplace.add_argument("--edge", type=float, default=0.35, help="mm to the board edge")
    bplace.add_argument(
        "--reach", type=float, default=13.0, help="mm to search from a part's pins"
    )
    bplace.add_argument(
        "--escape",
        type=float,
        default=1.5,
        help="mm kept clear in front of a fine-pitch connector's pads (0: none)",
    )
    bplace.set_defaults(func=_cmd_board_place)

    bstack = board_sub.add_parser(
        "stackup",
        help="set the copper finish, copper weights and dielectric thicknesses,"
        " which pcbnew cannot",
    )
    bstack.add_argument("--pcb", required=True)
    bstack.add_argument("--finish", help='as the fab names it, e.g. "ENIG"')
    bstack.add_argument("--copper-oz", type=float, help="outer layers, oz/ft2")
    bstack.add_argument(
        "--inner-copper-oz",
        type=float,
        help="every inner copper layer, oz/ft2; an existing stackup only",
    )
    bstack.add_argument(
        "--dielectric",
        action="append",
        default=[],
        metavar="N=MM",
        help='thickness of the stackup\'s "dielectric N", repeatable; an existing'
        " stackup only",
    )
    bstack.add_argument(
        "--epsilon-r",
        action="append",
        default=[],
        metavar="N=ER",
        help='relative permittivity of "dielectric N" as the fab quotes it,'
        " e.g. 1=4.4; repeatable",
    )
    bstack.add_argument(
        "--type",
        action="append",
        default=[],
        dest="dielectric_type",
        metavar="N=core|prepreg",
        help='whether "dielectric N" is a core or a prepreg, as the fab builds'
        " it, e.g. 1=prepreg; repeatable",
    )
    bstack.set_defaults(func=_cmd_board_stackup, _parser=bstack)


def _read_placements(path: Path) -> dict:
    from kforge.config import read_toml

    data = read_toml(path).get("place", {})
    out = {}
    for ref, v in data.items():
        missing = [k for k in ("x", "y") if k not in v]
        if missing:
            raise ForgeError(f"{path.name}: [place.{ref}] has no {', '.join(missing)}")
        side = v.get("side", "F")
        if side not in ("F", "B"):
            raise ForgeError(
                f"{path.name}: [place.{ref}] side must be F or B, not {side!r}"
            )
        out[ref] = (float(v["x"]), float(v["y"]), float(v.get("rot", 0.0)), side)
    return out


def _read_placement_files(paths: list[Path]) -> dict:
    """Placements from several files, e.g. anchors placed by hand and the
    passives kforge board place packed. A part in two files is refused:
    which one wins would be an accident of argument order."""
    out: dict = {}
    seen: dict[str, str] = {}
    for path in paths:
        for ref, place in _read_placements(path).items():
            if ref in out:
                raise ForgeError(f"{ref} is placed by both {seen[ref]} and {path.name}")
            out[ref], seen[ref] = place, path.name
    return out


def _parse_pins(values: list[str]) -> dict[str, tuple[str, str]]:
    out = {}
    for v in values:
        ref, _, target = v.partition("=")
        to, _, pad = target.partition(":")
        if not (ref and to and pad):
            raise ForgeError(f"--pin {v!r}: expected REF=REF:PAD, e.g. C9=U4:9")
        out[ref] = (to, pad)
    return out


def _cmd_board_place(args: argparse.Namespace) -> int:
    from kforge.board.place import board_layout, dxf_keepouts, pack, write_placements

    anchors = set(_read_placement_files([Path(p) for p in args.anchors]))
    layout = board_layout(Path(args.pcb))
    for item in args.keepout:
        dxf, sep, layer = item.rpartition(":")
        if not sep:
            raise ForgeError(f"--keepout {item!r}: expected DXF:LAYER")
        layout.keepouts.setdefault(args.side, []).extend(dxf_keepouts(Path(dxf), layer))
    result = pack(
        layout,
        anchors=anchors,
        side=args.side,
        pins=_parse_pins(args.pin),
        first=args.first,
        gap=args.gap,
        edge=args.edge,
        reach=args.reach,
        escape=args.escape,
    )
    write_placements(Path(args.out), result.placements)
    print(f"packed {len(result.placements)} part(s) beside their pins -> {args.out}")
    if result.locked:
        print(f"  locked on the board, left where they are: {', '.join(result.locked)}")
    if result.unplaced:
        print(f"  no legal spot within {args.reach:g} mm: {', '.join(result.unplaced)}")
        return 1
    return 0


def _cmd_board_sync(args: argparse.Namespace) -> int:
    import tempfile

    from kforge.board import sync
    from kforge.board.pour import TABLE, pour_config
    from kforge.config import board_config, board_names
    from kforge.kicad import export_netlist

    repo = Path(args.repo)
    names = board_names(repo, Path(args.pcb))
    pour = pour_config(board_config(repo, names).get(TABLE))
    layer_map = {}
    for item in args.layer or ["OUTLINE=Edge.Cuts"]:
        dxf, sep, kicad = item.partition("=")
        if not sep:
            raise ForgeError(f"--layer {item!r}: expected DXF=KICAD")
        layer_map[dxf] = kicad
    placements = (
        _read_placement_files([Path(p) for p in args.place]) if args.place else None
    )
    with tempfile.TemporaryDirectory() as td:
        netlist = Path(args.netlist) if args.netlist else Path(td) / "board.net"
        if args.sch:
            export_netlist(Path(args.sch), netlist)
        report = sync(
            netlist,
            Path(args.pcb),
            outline=Path(args.outline) if args.outline else None,
            layer_map=layer_map,
            placements=placements,
            copper_layers=args.copper_layers,
            thickness_mm=args.thickness,
            refresh=args.refresh,
            zones=dict(z.split("=", 1) for z in args.zone),
            keepouts=args.keepout,
            power_layers=args.power_layer,
            parts_keepouts=args.parts_keepout,
            pours=_read_pours([Path(p) for p in args.pours]),
            no_model=args.no_model,
            pour=pour,
        )
    for label, refs in (
        ("added", report.added),
        ("replaced", report.replaced),
        ("removed", report.removed),
        ("placed", report.placed),
        ("parked", report.parked),
    ):
        if refs:
            print(f"{label:9} {len(refs):3}  {' '.join(refs)}")
    print(f"wrote {args.pcb}")
    for line in _model_notes(Path(args.pcb)):
        print(line)
    return 0


def _model_notes(pcb: Path) -> list[str]:
    """What kforge board step would stop on, said while the part is new on
    the board. A note, not a failure: which models a machine has says
    nothing about the board, and a fab package holds none."""
    from kforge.board.models import check_model_files
    from kforge.model.from_pcb import load_pcb

    found = check_model_files(load_pcb(pcb), pcb.resolve().parent)
    notes = []
    if found.no_library:
        notes.append(
            "note: KiCad's 3D model library is not installed here, so kforge "
            "board step cannot run on this machine"
        )
    if found.missing:
        notes.append(
            f"note: {len(found.missing)} 3D model(s) are not on this machine; "
            "kforge board step will stop on them:"
        )
        notes += [f"  {m.line()}" for m in found.missing]
    return notes


# What a KiCad project keeps beside its board under the board's own name:
# the board, the project (design rules and net classes), local settings and
# custom rules. A dry run needs all four to see the board as the real run
# would.
_BOARD_FILES = (".kicad_pcb", ".kicad_pro", ".kicad_prl", ".kicad_dru")


def _edits_in_place(parser: argparse.ArgumentParser, func) -> None:
    """A command that writes its result into the board it was given."""
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="work on a copy and say what would change; the board is not written",
    )
    parser.set_defaults(func=lambda args: _in_place(func, args))


def _in_place(func, args: argparse.Namespace) -> int:
    """Run `func` on the board, or with --dry-run on a copy of it that is
    thrown away. The copy is the whole run, checks included, so what a dry
    run reports is what the real run would do."""
    if not args.dry_run:
        args.work = args.pcb
        return func(args)
    import shutil
    import tempfile

    real = Path(args.pcb)
    if not real.is_file():
        raise ForgeError(f"no such file: {real}")
    with tempfile.TemporaryDirectory(prefix="kforge-dry-run-") as td:
        for suffix in _BOARD_FILES:
            if real.with_suffix(suffix).is_file():
                shutil.copy2(real.with_suffix(suffix), td)
        args.work = str(Path(td) / real.name)
        code = func(args)
    print(f"dry run: {real} was not changed")
    return code


def _to(args: argparse.Namespace) -> str:
    return "(dry run)" if args.dry_run else f"-> {args.pcb}"


def _count(n: int, what: str) -> str:
    return f"{n} {what}" + ("" if n == 1 else "s")


def _cmd_board_stitch(args: argparse.Namespace) -> int:
    from kforge.board import stitch

    report = stitch(
        Path(args.work), args.net, clearance_mm=args.clearance, track_mm=args.track,
        search_mm=args.search,
        pads=args.pad, in_pads=args.in_pad, have_mm=args.have,
    )  # fmt: skip
    print(f"stitched: {report.vias} vias, {report.tracks} tracks {_to(args)}")
    if report.in_exposed_pads:
        print(f"  in exposed pads: {', '.join(report.in_exposed_pads)}")
    for label in report.unplaced:
        print(f"  no clear spot: {label}")
    return 1 if report.unplaced else 0


def _read_pours(paths: list[Path]) -> list[dict]:
    """Every [[pour]] table in the files: net, layers, outline."""
    import tomllib

    out = []
    for path in paths:
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ForgeError(f"{path}: {e}") from e
        for i, pour in enumerate(data.get("pour", [])):
            missing = {"net", "layers", "outline"} - set(pour)
            if missing:
                raise ForgeError(
                    f"{path}: pour {i + 1} has no {', '.join(sorted(missing))}"
                )
            out.append(
                {
                    "net": pour["net"],
                    "layers": list(pour["layers"]),
                    "outline": pour["outline"],
                }
            )
    return out


def _cmd_board_fanout(args: argparse.Namespace) -> int:
    from kforge.board import fanout

    report = fanout(
        Path(args.work), args.ref, nets=args.net or None, width_mm=args.width,
        length_mm=args.length, via=not args.no_via, clearance_mm=args.clearance,
        to_pour=args.to_pour, reach_mm=args.reach,
    )  # fmt: skip
    print(f"fanned out: {report.tracks} stubs, {report.vias} vias {_to(args)}")
    for label in report.unplaced:
        print(f"  not placed: {label}")
    return 0


def _cmd_board_fixvias(args: argparse.Namespace) -> int:
    from kforge.board import fixvias

    report = fixvias(
        Path(args.work), clearance_mm=args.clearance, search_mm=args.search,
        plane_nets=args.plane_net,
    )  # fmt: skip
    print(f"fixed {report.vias} via(s) {_to(args)}")
    for label in report.unplaced:
        print(f"  no clear spot: {label}")
    return 1 if report.unplaced else 0


def _cmd_board_widen(args: argparse.Namespace) -> int:
    from kforge.board import widen

    report = widen(
        Path(args.work), args.net, width_mm=args.width, step_mm=args.step,
        clearance_mm=args.clearance,
    )  # fmt: skip
    print(f"widened {report.tracks} track(s) {_to(args)}")
    for label in report.unplaced:
        print(f"  {label}")
    return 1 if report.unplaced else 0


def _cmd_board_fab(args: argparse.Namespace) -> int:
    from kforge.board.fab import export_fab
    from kforge.board.package import other_board

    # Two boards sent to one folder: the second package went over the first
    # without a word, and the first board's order went out with its files.
    taken = other_board(Path(args.out), Path(args.pcb))
    if taken and not args.force:
        shown = "".join(c if c.isprintable() else repr(c)[1:-1] for c in taken)
        raise ForgeError(
            f"{shown}. Write this board's package to a folder of its own, or "
            "pass --force to replace what is there"
        )
    report = export_fab(Path(args.pcb), Path(args.out), Path(args.repo), args.fab)
    sheets = " and as .xlsx" if report.vendor == "NextPCB" else ""
    assembly = (
        f"bom.csv ({report.bom_lines} lines), cpl.csv ({report.placed} parts){sheets}"
        if report.bom_lines
        else "nothing to assemble, so no bom.csv or cpl.csv"
    )
    print(
        f"wrote {report.vendor} package {report.out}: gerbers.zip"
        f" ({', '.join(report.layers)} and drill {', '.join(report.drills)}),"
        f" {assembly}"
    )
    for note in report.notes:
        print(f"  {note}")
    if report.assembly:
        print("assembly:")
        for line in report.assembly.lines():
            print(f"  {line}")
    return 0


def _cmd_board_step(args: argparse.Namespace) -> int:
    from kforge.board.step import export_step

    report = export_step(
        Path(args.pcb), Path(args.out), Path(args.repo), plugs=not args.no_plugs
    )
    line = f"wrote {report.out}: {report.bodies} of {report.modelled} modelled parts"
    if report.plugs:
        line += f", and {_count(report.plugs, 'mated plug')}"
    print(line)
    return 0


def _cmd_board_escape_report(args: argparse.Namespace) -> int:
    from kforge.board import _net_classes
    from kforge.model.escape import NetClass, escape_supply
    from kforge.model.from_pcb import load_pcb

    pcb = Path(args.pcb)
    design = load_pcb(pcb)
    default = (_net_classes(pcb, [""]) or [{}])[0]
    via = NetClass(
        track_mm=float(default.get("track_width", 0.2)),
        clearance_mm=(
            args.clearance
            if args.clearance is not None
            else float(default.get("clearance", 0.2))
        ),
        via_mm=args.via
        if args.via is not None
        else float(default.get("via_diameter", 0.6)),
    )
    edge = float(design.rules.get("min_copper_edge_clearance", 0.0))
    rows = escape_supply(
        design, via, edge, reach_mm=args.reach, max_pitch_mm=args.pitch
    )
    if not rows:
        print(f"no part of 8 pads or more at {args.pitch:g} mm pitch or finer")
        return 0
    print(
        f"{via.via_mm:g} mm vias, {via.clearance_mm:g} mm clearance, "
        f"within {args.reach:g} mm of each courtyard:"
    )
    wide = max(len(r.ref) for r in rows)
    for r in sorted(rows, key=lambda r: (r.ratio, r.ref)):
        ratio = "-" if not r.signal_nets else f"{r.ratio:.1f}x"
        print(
            f"  {r.ref:<{wide}}  {r.pitch_mm:.2f} mm pitch  "
            f"{r.signal_nets:>3} signal nets  {r.in_use:>3} vias in use  "
            f"{r.sites:>4} free sites  {ratio}"
        )
    print(
        "Under about 1.5x, expect the router to stall at the part's pins: "
        "spread the parts round it, or use smaller vias"
    )
    return 0


def _cmd_board_rules(args: argparse.Namespace) -> int:
    from kforge.board.rules import (
        KICAD_DEFAULTS,
        TEXT_FLOOR_RULE,
        TEXT_RULE_LABEL,
        raise_rules,
    )

    r = raise_rules(
        Path(args.pcb), Path(args.repo), house=args.fab, write=not args.dry_run
    )
    print(f"{r.house}, {_count(r.layers, 'layer')}, {r.oz:g} oz copper:")
    wide = max(len(c.rule) for c in r.raised + r.kept)
    for c in sorted(r.raised + r.kept, key=lambda c: c.rule):
        if c.was is None:
            default = KICAD_DEFAULTS.get(
                TEXT_FLOOR_RULE if c.rule == TEXT_RULE_LABEL else c.rule, 0
            )
            was = f"not set (KiCad takes {default:g})"
        else:
            was = f"{c.was:g}"
        if c in r.raised:
            print(f"  {c.rule:<{wide}}  {was} -> {c.floor:g} mm")
        else:
            print(f"  {c.rule:<{wide}}  {was} kept; the floor is {c.floor:g} mm")
    for note in r.notes:
        print(f"  {note}")
    if not r.changed:
        print(
            f"every rule is at or above {r.house}'s floor; {r.project} was not changed"
        )
        return 0
    n = _count(len(r.raised), "rule")
    if args.dry_run:
        print(f"would raise {n} (dry run: {r.project} was not changed)")
        return 0
    print(f"raised {n} -> {' and '.join(str(f) for f in r.files)}")
    print(
        "KiCad's DRC now holds the board to them: "
        f"kforge gate --stage layout --pcb {args.pcb}"
    )
    return 0


def _cmd_board_stackup(args: argparse.Namespace) -> int:
    from kforge.board.stackup import set_stackup

    def pairs(flag: str, specs: list[str], example: str) -> dict[int, float]:
        out = {}
        for spec in specs:
            n, sep, value = spec.partition("=")
            try:
                out[int(n)] = float(value)
            except ValueError:
                sep = ""
            if not sep:
                args._parser.error(
                    f"{flag} takes N=VALUE, e.g. {example}, not {spec!r}"
                )
        return out

    dielectric_mm = pairs("--dielectric", args.dielectric, "2=0.475")
    dielectric_er = pairs("--epsilon-r", args.epsilon_r, "1=4.4")
    dielectric_type = {}
    for spec in args.dielectric_type:
        n, sep, kind = spec.partition("=")
        if not sep or not n.isdigit() or kind not in ("core", "prepreg"):
            args._parser.error(
                f"--type takes N=core or N=prepreg, e.g. 1=prepreg, not {spec!r}"
            )
        dielectric_type[int(n)] = kind
    if (
        args.finish is None
        and args.copper_oz is None
        and args.inner_copper_oz is None
        and not dielectric_mm
        and not dielectric_er
        and not dielectric_type
    ):
        args._parser.error(
            "give --finish, --copper-oz, --inner-copper-oz, --dielectric, "
            "--epsilon-r or --type"
        )
    r = set_stackup(
        Path(args.pcb),
        finish=args.finish,
        copper_oz=args.copper_oz,
        inner_copper_oz=args.inner_copper_oz,
        dielectric_mm=dielectric_mm,
        dielectric_er=dielectric_er,
        dielectric_type=dielectric_type,
    )
    copper = ", ".join(f"{k} {v:g} mm" for k, v in r.copper_mm.items())
    made = "created a stackup" if r.created else "updated the stackup"
    print(
        f"{made} -> {args.pcb}: finish {r.finish}, {copper}, board "
        f"{r.thickness_mm:g} mm (read back by kicad-cli)"
    )
    for n, er in sorted(dielectric_er.items()):
        print(f"  dielectric {n}: Er {er:g} (read back by kicad-cli)")
    for n, kind in sorted(dielectric_type.items()):
        print(f"  dielectric {n}: {kind} (read back by kicad-cli)")
    return 0


def _cmd_board_labels(args: argparse.Namespace) -> int:
    from kforge.board import labels

    report = labels(Path(args.work), height_mm=args.height, thickness_mm=args.thickness)
    print(f"placed {report.placed} label(s) {_to(args)}")
    if report.fab:
        print(f"  to Fab, no clear spot: {' '.join(report.fab)}")
    return 0


def _cmd_board_clean(args: argparse.Namespace) -> int:
    from kforge.board import clean

    report = clean(Path(args.work))
    print(
        f"removed {report.vias} dangling via(s), {report.tracks} track(s) {_to(args)}"
    )
    if report.kept:
        print(
            f"  kept {len(report.kept)} via(s) DRC calls dangling, each the only "
            f"tie of a pour to its net: {'; '.join(report.kept)}"
        )
    return 0


def _cmd_board_unroute(args: argparse.Namespace) -> int:
    from kforge.board import unroute

    report = unroute(Path(args.work), everything=args.all, nets=args.net or None)
    print(
        f"removed {_count(report.removed_tracks, 'track')} and "
        f"{_count(report.removed_vias, 'via')}; "
        f"{_count(report.tracks, 'track')} and {_count(report.vias, 'via')} left "
        f"{_to(args)}"
    )
    return 0


def _cmd_board_route(args: argparse.Namespace) -> int:
    from kforge.board import freerouting_jar, route, route_grid

    if args.passes is not None and args.passes < 1:
        raise ForgeError("--passes must be 1 or more")
    if args.engine == "grid":
        if args.freerouting:
            raise ForgeError("--freerouting goes with --engine freerouting")
        report = route_grid(
            Path(args.pcb), repo=Path(args.repo), passes=args.passes,
            fresh=args.fresh, nets=args.net or [],
            progress=lambda line: print(line, flush=True),
        )  # fmt: skip
    else:
        jar = Path(args.freerouting) if args.freerouting else freerouting_jar()
        report = route(
            Path(args.pcb), jar=jar, passes=args.passes or 20, fresh=args.fresh,
            nets=args.net or [],
        )  # fmt: skip
    if report.complete:
        print(
            "nothing unconnected, so left as they are: "
            + ", ".join(report.complete)
            + " (to re-route one, unroute it first: kforge board unroute --net NET)"
        )
    if not report.ran:
        print(f"nothing to route: {args.pcb} is unchanged")
        return 0
    if args.engine != "grid":  # the grid printed its passes as it went
        print(report.log)
    print(f"routed: {report.tracks} tracks, {report.vias} vias -> {args.pcb}")
    if report.closed:
        print("closed with a straight stub: " + ", ".join(report.closed))
    if report.still_open:
        print(
            "the router could not close; lay it by hand: "
            + ", ".join(report.still_open)
        )
    if report.inside_edge:
        print(
            "inside the edge clearance, so out of the router's reach: "
            + ", ".join(report.inside_edge)
            + " (lead them out first: kforge board fanout)"
        )
    if args.engine == "grid":
        print(
            "the grid keeps the net classes' clearances; KiCad's DRC has the "
            f"last word: kforge gate --stage layout --pcb {args.pcb}"
        )
    return 0


def _cmd_sch_render(args: argparse.Namespace) -> int:
    if args.build and not args.circuit:
        args._parser.error("--build goes with --circuit")
    if args.circuit is None:
        return _render(args, Path(args.netlist))

    from kforge.sch.circuit import built_netlist

    keep = Path(args.build) if args.build else None
    with built_netlist(Path(args.circuit), keep) as netlist:
        return _render(args, netlist)


def _render(args: argparse.Namespace, netlist: Path) -> int:
    from kforge.sch.render import render, verify
    from kforge.sch.symbols import parse_sym_lib_args

    if args.check:
        return _render_check(args, netlist)
    drawn = render(
        netlist,
        Path(args.out),
        sym_libs=parse_sym_lib_args(args.sym_lib),
        name=args.name,
    )
    root = drawn.root
    print(f"wrote {root}")
    for sheet in drawn.removed:
        print(f"removed {sheet}: this netlist no longer has that sheet")
    if args.no_verify:
        print("connectivity NOT verified (--no-verify)")
        return 0
    problems = verify(netlist, root)
    for p in problems:
        print(f"        {p}")
    if problems:
        print("FAIL  the drawn schematic is not connected like the netlist")
        return 1
    print("PASS  kicad-cli's netlist of the drawing matches the input")
    return 0


def _render_check(args: argparse.Namespace, netlist: Path) -> int:
    from kforge.sch.render import draw, out_of_date
    from kforge.sch.symbols import parse_sym_lib_args

    drawing = draw(netlist, sym_libs=parse_sym_lib_args(args.sym_lib), name=args.name)
    problems = out_of_date(drawing, Path(args.out))
    for p in problems:
        print(f"        {p}")
    if problems:
        print(
            f"FAIL  the sheets in {args.out} are not what the circuit draws; "
            "run the same command without --check to re-render them"
        )
        return 1
    print(f"PASS  the sheets in {args.out} are what the circuit draws")
    return 0


def _cmd_lib_pins(args: argparse.Namespace) -> int:
    from kforge.sch.pins import set_pins

    spec = set_pins(Path(args.lib), Path(args.spec))
    print(
        f"set {len(spec.pins)} pin(s) of {spec.symbol} in {args.lib} from {spec.source}"
    )
    return 0


def _cmd_lib_footprint(args: argparse.Namespace) -> int:
    from kforge.lib.footprint import fix_footprint

    r = fix_footprint(
        Path(args.fp), repo=Path(args.repo), project=Path(args.project), mpn=args.mpn
    )
    done = [
        "upgraded to KiCad's current format" if r.upgraded else "",
        "3D model path made project-relative" if r.model_fixed else "",
        f"pads set from {r.land}'s land fact" if r.land else "no land fact for it",
    ]
    print(
        f"{args.fp}: " + "; ".join(d for d in done if d) + " (read back by kicad-cli)"
    )
    if r.land:
        print(
            "  pad shapes and corner radii are not in a land fact: check them by hand"
        )
    return 0


def _cmd_lib_courtyard(args: argparse.Namespace) -> int:
    from kforge.lib.footprint import fix_courtyard

    fps = [Path(f) for f in args.fp]
    for lib in args.lib:
        fps += sorted(Path(lib).glob("*.kicad_mod"))
    if not fps:
        raise ForgeError("name a footprint with --fp or a library with --lib")
    changed = [fp for fp in fps if fix_courtyard(fp, args.margin)]
    for fp in changed:
        print(f"{fp}: courtyard grown round its pads (read back by kicad-cli)")
    print(f"{len(changed)} of {len(fps)} footprint(s) changed")
    if changed:
        print(
            "  a bigger courtyard can overlap a neighbour on a placed board: "
            "sync with --refresh and run DRC"
        )
    return 0


def _add_lib_subcommand(subparsers) -> None:
    lib = subparsers.add_parser("lib", help="fix a project's own symbol library")
    lib_sub = lib.add_subparsers(dest="lib_command", required=True)
    pins = lib_sub.add_parser(
        "pins",
        help="set one symbol's pin types and names from a datasheet pin spec (TOML)",
    )
    pins.add_argument("--lib", required=True, help="the .kicad_sym to edit")
    pins.add_argument("--spec", required=True, help="the symbol's pin spec TOML")
    pins.set_defaults(func=_cmd_lib_pins)
    fp = lib_sub.add_parser(
        "footprint",
        help="fix an imported footprint: format, 3D model path, land fact pads",
    )
    fp.add_argument("--fp", required=True, help="the .kicad_mod to fix")
    fp.add_argument(
        "--project",
        required=True,
        help="a KiCad project folder using the library; model paths become "
        "relative to it",
    )
    fp.add_argument(
        "--repo", default=".", help="board repo, for paths and kforge.facts/"
    )
    fp.add_argument("--mpn", help="which land fact, when several name this footprint")
    fp.set_defaults(func=_cmd_lib_footprint)
    crt = lib_sub.add_parser(
        "courtyard",
        help="grow a footprint's courtyard round pads it leaves out (KLC F5.3)",
        description="Replaces the courtyard of each footprint whose pads reach "
        "past it with one rectangle round the old courtyard and every pad plus "
        "--margin. Footprints whose courtyard already covers their pads are "
        "left alone.",
    )
    crt.add_argument(
        "--fp", action="append", default=[], help="a .kicad_mod to fix, repeatable"
    )
    crt.add_argument(
        "--lib", action="append", default=[], help="a .pretty library, repeatable"
    )
    crt.add_argument(
        "--margin",
        type=float,
        default=0.25,
        help="clearance round each pad in mm (default 0.25, KiCad's usual)",
    )
    crt.set_defaults(func=_cmd_lib_courtyard)


def _add_sch_subcommand(subparsers) -> None:
    sch = subparsers.add_parser("sch", help="schematic tools")
    sch_sub = sch.add_subparsers(dest="sch_command", required=True)
    render = sch_sub.add_parser(
        "render",
        help="draw a readable .kicad_sch from a SKiDL circuit or a netlist",
        description="Runs a SKiDL circuit for its netlist (--circuit), or "
        "takes a KiCad or SKiDL netlist as written (--netlist). "
        "Draws one sheet per sheet path, labels on short stubs, "
        "then exports the drawing's netlist with kicad-cli and checks it "
        "matches the input.",
    )
    source = render.add_mutually_exclusive_group(required=True)
    source.add_argument("--netlist", help="kicadsexpr netlist")
    source.add_argument(
        "--circuit",
        help="a SKiDL script to run for the netlist. It runs with kforge's own"
        " Python in an empty folder; call generate_netlist() with no file name",
    )
    render.add_argument(
        "--build",
        help="with --circuit: folder to keep the netlist and SKiDL's log in"
        " (default: neither is kept)",
    )
    render.add_argument("--out", required=True, help="directory for .kicad_sch files")
    render.add_argument(
        "--sym-lib",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="project symbol library, repeatable; wins over a system library",
    )
    render.add_argument(
        "--name", help="root sheet's file name and title (default: netlist stem)"
    )
    render.add_argument(
        "--no-verify", action="store_true", help="skip the kicad-cli round trip"
    )
    render.add_argument(
        "--check",
        action="store_true",
        help="write nothing: exit 1 and name each sheet in --out that differs"
        " in any byte from what the circuit draws now, is missing, or is one"
        " the circuit no longer has",
    )
    render.set_defaults(func=_cmd_sch_render, _parser=render)


EXIT_CODES = """\
Exit codes:
  0  the command did what was asked; for `gate`, the board is shippable
  1  a check found something: `gate` has findings that stand, `doctor` a
     missing tool, `decisions lint` a row out of form
  2  the command could not run as asked: a missing file, a folder that is
     not there, an argument it does not take
"""


def _shared_help(parser: argparse.ArgumentParser) -> None:
    """Say what --repo, --pcb and --sch are on every command that takes one
    and does not say something of its own. They mean the same everywhere,
    and twenty copies of one sentence is twenty places to let it drift."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                _shared_help(sub)
        elif not action.help:
            own = "" if action.required else "; the repo's own when left out"
            action.help = {
                "repo": "the board repo's folder (default: the current folder)",
                "pcb": f"the board file (.kicad_pcb){own}",
                "sch": f"the schematic (.kicad_sch){own}",
            }.get(action.dest)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kforge",
        description="kicad-forge: build and check KiCad boards, from a netlist"
        " to a fab package. Run `kforge doctor` in a board repo to start.",
        epilog=EXIT_CODES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="store_true", help="print version")
    p.set_defaults(func=None)
    subparsers = p.add_subparsers(dest="command")
    _add_gate_subcommand(subparsers)
    _add_facts_subcommand(subparsers)
    _add_source_subcommand(subparsers)
    _add_harness_subcommand(subparsers)
    _add_bom_subcommand(subparsers)
    _add_board_subcommand(subparsers)
    _add_doctor_subcommand(subparsers)
    _add_new_subcommand(subparsers)
    _add_next_subcommand(subparsers)
    _add_decisions_subcommand(subparsers)
    _add_ampacity_subcommand(subparsers)
    _add_sch_subcommand(subparsers)
    _add_lib_subcommand(subparsers)
    _shared_help(p)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"kforge {__version__}")
        return 0
    if args.func is None:
        parser.print_help()
        return 2
    try:
        _repo_is_there(args)
        return args.func(args)
    except ForgeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        said = _unusable(e)
        if said is None:
            raise
        print(f"error: {said}", file=sys.stderr)
        return 2


def _repo_is_there(args: argparse.Namespace) -> None:
    """A command given a repo that does not exist used to carry on: `doctor`
    reported on it, and `facts show` listed the shipped facts as its own."""
    given = getattr(args, "repo", None) or []
    for repo in given if isinstance(given, list) else [given]:
        if Path(repo).is_dir():
            continue
        if Path(repo).exists():
            raise ForgeError(f"{repo} is a file; a board repo is a folder")
        raise ForgeError(f"no such folder: {repo}")


def _unusable(e: OSError) -> str | None:
    """A file or folder the command was pointed at and could not use, in
    one line. None for anything else, which is kforge's own fault and keeps
    its traceback."""
    if e.filename is None:
        return None
    if isinstance(e, FileNotFoundError):
        return f"no such file: {e.filename}"
    if isinstance(e, IsADirectoryError):
        return f"{e.filename} is a folder, where a file was expected"
    if isinstance(e, NotADirectoryError):
        return f"{e.filename} is not a folder"
    if isinstance(e, PermissionError):
        return f"no permission to open {e.filename}"
    return None


if __name__ == "__main__":
    raise SystemExit(main())
