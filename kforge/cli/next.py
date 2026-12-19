"""kforge next [repo]: where each board is, and what to do next.

The pipeline is a ladder: brief, golden netlist, circuit, schematic,
board, placement, routing, fab. This reads the repo and says, for each
board, which rungs are done (with what it found), which one is next, the
commands that take it, the gate that checks it, the tool behind it and
what is the person's call.

It is the agent's "where am I": an agent that has lost its context, or a
person opening the repo cold, runs this instead of guessing from prose.

Three rules keep it honest:

- It only reads. No file is written, no state is kept, nothing is fetched
  and kicad-cli is not run, so it is quick and works offline.
- Everything is derived from the files as they are, never from timestamps:
  a fresh clone gives every file the same age.
- It measures position, not correctness. "Every net has copper" is not
  "the board is routed"; the gate it names decides that.

The first rung not done is the next one, and nothing after it is shown.
The two rungs before the circuit hold a board back only by what the repo
says of itself: a Brief still the starter's, or a golden netlist that
kforge.toml names and that is not there. A board with no decisions.md or
no golden netlist at all is one that entered the ladder further up, and
its rung says so instead of sending it back to the start.
"""

from __future__ import annotations

import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.board.package import packages
from kforge.cli.decisions import lint_decisions
from kforge.config import (
    CONFIG,
    board_names,
    is_kicad_backup,
    load_repo_toml,
    named_pairs,
)
from kforge.golden import load_golden
from kforge.harness.mise_stubs import _NOT_BOARDS, boards
from kforge.model.from_pcb import load_pcb
from kforge.sch.read import load_hierarchy, to_design

# id, the tool the stage stands on, and what stays the person's decision.
STAGES = (
    ("brief", "decisions.md", "say what the board must do"),
    ("golden", "the datasheets", "approve the blocks and the parts"),
    ("circuit", "SKiDL", "review the circuit against the datasheets"),
    ("schematic", "KiCad (kicad-cli)", "read the drawn schematic"),
    ("board", "KiCad (pcbnew)", "draw the outline as DXF"),
    ("placement", "KiCad (pcbnew)", "place or approve the anchor parts"),
    ("routing", "Freerouting", "review power loops and tight escapes"),
    ("fab", "KiCad (kicad-cli)", "place the order"),
)

_SHOWN = 6  # references or nets named before "and N more"


@dataclass
class Stage:
    id: str
    tool: str
    you: str
    status: str = "later"  # "done" | "next" | "later"
    evidence: str = ""
    run: list[str] = field(default_factory=list)
    check: str = ""


@dataclass
class BoardState:
    name: str
    sch: str | None
    pcb: str | None
    stages: list[Stage]

    @property
    def next(self) -> Stage | None:
        return next((s for s in self.stages if s.status == "next"), None)


def _q(path: Path | str) -> str:
    """A repo path as one shell argument. File names are the repo's data,
    and these lines are printed for someone to run."""
    return shlex.quote(str(path))


def _some(names) -> str:
    names = sorted(names)
    more = f" and {len(names) - _SHOWN} more" if len(names) > _SHOWN else ""
    return ", ".join(names[:_SHOWN]) + more


# The first words of the Brief `kforge new` writes. A Brief that still has
# them is the starter's, whatever else the repo holds.
STARTER_BRIEF = "Replace this paragraph."
_NOTHING_YET = "no circuit, netlist or schematic in this repo"
_BRIEF_HOLDS = "purpose, connections, power, size, quantity, cost"

# A netlist is an output, and build/ is where a SKiDL run usually leaves it.
_NOT_NETLISTS = _NOT_BOARDS - {"build"}


def _kept(repo: Path, pattern: str, skip=_NOT_BOARDS) -> list[Path]:
    """Files matching `pattern`, as repo-relative paths, outside the folders
    that hold copies and outputs rather than sources."""
    out = []
    for p in sorted(repo.rglob(pattern)):
        rel = p.relative_to(repo)
        if not (skip & set(rel.parts[:-1])):
            out.append(rel)
    return out


def _found_boards(repo: Path) -> list[tuple[str, Path | None, Path | None]]:
    """(name, schematic, board) for each board, repo-relative. A board named
    in kforge.toml counts before its files exist: naming it is how a repo
    says what it is about to build."""
    named = load_repo_toml(repo, CONFIG).get("board", {})
    if "sch" in named or "pcb" in named:
        sch = Path(named["sch"]) if "sch" in named else None
        pcb = Path(named["pcb"]) if "pcb" in named else None
        either = pcb or sch
        if either is None:
            raise ForgeError(f"{CONFIG}: [board] names no sch or pcb")
        return [(either.stem, sch, pcb)]
    found = [(n, Path(s) if s else None, Path(p)) for n, s, p in boards(repo)]
    # A [boards.<name>] table that names a board's files counts before the
    # board is drawn, as [board] does.
    drawn = {p for _, _, p in found}
    found += [
        (pair.name, pair.sch, pair.pcb)
        for pair in named_pairs(repo)
        if pair.name and pair.pcb not in drawn
    ]
    if found:
        return sorted(found, key=lambda b: b[0])
    # No board yet. A root sheet is the schematic a KiCad project is named for.
    sheets = _kept(repo, "*.kicad_sch")
    roots = [s for s in sheets if (repo / s).with_suffix(".kicad_pro").exists()]
    return [(s.stem, s, None) for s in (roots or sheets[:1])] or [
        (repo.name, None, None)
    ]


def _section(text: str, heading: str) -> str | None:
    """The body under a `## heading`, up to the next heading of that level
    or above, or None when the file has no such heading."""
    body: list[str] | None = None
    for line in text.splitlines():
        if body is None:
            if line.strip().lower() == f"## {heading}".lower():
                body = []
        elif line.startswith(("# ", "## ")):
            break
        else:
            body.append(line)
    return None if body is None else "\n".join(body).strip()


def _brief(repo: Path, brief: Stage, started: bool) -> None:
    found = sorted(_kept(repo, "decisions.md"), key=lambda p: len(p.parts))
    if not found:
        if started:
            brief.status = "done"
            brief.evidence = "this repo has no decisions.md"
            return
        brief.status = "next"
        brief.evidence = "no decisions.md, and nothing built yet"
        brief.run = [
            f"write decisions.md with a `## Brief` section: {_BRIEF_HOLDS}",
            "or `kforge new <folder>` for a starter repo that has one",
        ]
        return
    path = found[0]
    lint = f"kforge decisions lint {_q(path)}"
    try:
        text = (repo / path).read_text(errors="replace")
    except OSError as e:
        brief.status = "next"
        brief.evidence = f"could not read {path}: {e.strerror or e}"
        return
    body = _section(text, "Brief")
    if body is not None and (not body or STARTER_BRIEF in body):
        brief.status = "next"
        brief.evidence = (
            f"{path} still has the starter's Brief"
            if body
            else f"the Brief section of {path} is empty"
        )
        brief.run = [f"write the Brief in {_q(path)}: {_BRIEF_HOLDS}"]
        brief.check = lint
        return
    rows = len(lint_decisions(text).numbers)
    brief.status = "done"
    brief.evidence = f"{rows} decisions in {path}" + (
        "" if body is not None else " (it has no Brief section)"
    )
    brief.check = lint


def _golden_names(repo: Path, cfg: dict, sch: Path | None, pcb: Path | None):
    """The names this board may go by in the golden file, as SCH-GOLDEN
    works them out: the one `[golden.boards]` gives its schematic, or else
    the names its project folder answers to."""
    for path, name in cfg.get("boards", {}).items():
        if sch is not None and Path(path) == sch:
            return (name,)
    own = pcb or sch
    return board_names(repo, repo / own) if own else ()


def _golden(repo: Path, name: str, sch, pcb, golden: Stage, started: bool) -> None:
    cfg = load_repo_toml(repo, CONFIG).get("golden", {})
    configured = cfg.get("file")
    write = "each net the datasheets dictate, as REF:PIN, never from the circuit"
    if not configured:
        if started:
            golden.status = "done"
            golden.evidence = "kforge.toml names no golden netlist"
            return
        golden.status = "next"
        golden.evidence = "kforge.toml names no golden netlist"
        golden.run = [
            f"write golden.yaml: {write}",
            'name it in kforge.toml: [golden] file = "golden.yaml"',
        ]
        return
    path = Path(configured)
    if not (repo / path).exists():
        # SCH-GOLDEN refuses this, so it holds a board wherever it is.
        golden.status = "next"
        golden.evidence = f"{path} is named in kforge.toml and is not there"
        golden.run = [f"write {_q(path)}: {write}"]
        return
    try:
        boards_in_file = load_golden(repo / path).boards
    except ForgeError as e:
        golden.status = "next"
        golden.evidence = f"could not read the golden netlist: {e}"
        golden.run = [f"fix {_q(path)}"]
        return
    names = _golden_names(repo, cfg, sch, pcb)
    covered = [boards_in_file[n] for n in names if n in boards_in_file]
    if not names:  # no board file yet to take a name from
        covered = [b for b in boards_in_file.values() if b.nets]
    nets = len(covered[0].nets) if covered else 0
    if nets:
        golden.status = "done"
        golden.evidence = f"{nets} nets for {covered[0].name} in {path}"
    elif started:
        golden.status = "done"
        golden.evidence = f"{path} lists no nets for this board"
    else:
        golden.status = "next"
        golden.evidence = f"{path} lists no nets for {(names or (name,))[0]}"
        golden.run = [f"write the board's nets in {_q(path)}: {write}"]


def _circuit_and_schematic(repo: Path, sch: Path | None, circuit, schematic):
    """Returns the schematic's part references, or None without one."""
    if sch is None or not (repo / sch).exists():
        netlists = _kept(repo, "*.net", _NOT_NETLISTS)
        # The circuit's entry point is the script that writes the netlist;
        # the modules it imports mention skidl too.
        scripts = [
            p
            for p in _kept(repo, "*.py")
            if "generate_netlist" in (repo / p).read_text(errors="ignore")
        ]
        out = sch.parent if sch else Path()
        # A schematic the config names must come out under that name.
        named = f" --name {_q(sch.stem)}" if sch else ""
        if netlists:
            circuit.status = "done"
            circuit.evidence = f"netlist {netlists[0]}"
            schematic.status = "next"
            schematic.evidence = "no schematic drawn from the netlist yet"
            schematic.run = [
                f"kforge sch render --netlist {_q(netlists[0])} --out {_q(out)}{named}"
            ]
        elif scripts:
            circuit.status = "next"
            circuit.evidence = f"SKiDL circuit {scripts[0]}, not drawn yet"
            circuit.run = [
                f"kforge sch render --circuit {_q(scripts[0])} --out {_q(out)}{named}"
            ]
        else:
            circuit.status = "next"
            circuit.evidence = _NOTHING_YET
            circuit.run = [
                "write the circuit in SKiDL, ending in generate_netlist()",
                f"kforge sch render --circuit <circuit>.py --out {_q(out)}{named}",
            ]
        return None
    parts = to_design(load_hierarchy(repo / sch)).parts
    circuit.status = schematic.status = "done"
    circuit.evidence = "captured in the schematic"
    schematic.evidence = f"{len(parts)} parts in {sch}"
    schematic.check = f"kforge gate --stage sch --sch {_q(sch)}"
    return set(parts)


def _sync_command(repo: Path, sch: Path, pcb: Path) -> str:
    outline = [p for p in _kept(repo, "*.dxf") if "outline" in p.stem.lower()]
    place = [p for p in _kept(repo, "place.toml")]
    return (
        f"kforge board sync --sch {_q(sch)} --pcb {_q(pcb)}"
        + (
            f" --outline {_q(outline[0])} --layer OUTLINE=Edge.Cuts"
            if outline
            else " --outline <outline.dxf> --layer OUTLINE=Edge.Cuts"
        )
        + (f" --place {_q(place[0])}" if place else "")
    )


def _unplaced(design) -> list[str]:
    """Parts sharing one spot on one side with another part: where a sync
    leaves a footprint nobody has placed."""
    spots: dict[tuple, list[str]] = {}
    for ref, p in design.parts.items():
        spots.setdefault((round(p.x_mm, 3), round(p.y_mm, 3), p.side), []).append(ref)
    return [ref for refs in spots.values() if len(refs) > 1 for ref in refs]


def _without_copper(design) -> tuple[list[str], int]:
    """(nets joining two or more pads that no track or pour carries, how
    many such nets there are in all)."""
    pads: dict[str, int] = {}
    for part in design.parts.values():
        for land in part.lands:
            if land.net and not land.net.startswith("unconnected-"):
                pads[land.net] = pads.get(land.net, 0) + 1
    wanted = {net for net, n in pads.items() if n > 1}
    carried = {t.net for t in design.tracks} | {z.net for z in design.zones}
    return sorted(wanted - carried), len(wanted)


def _shares_folder(repo: Path, pcb: Path) -> bool:
    """Whether another board sits in this board's folder. Each then gets a
    fab package of its own, under fab/<board>; a board alone in its folder
    keeps fab/ itself."""
    here = (repo / pcb).resolve()
    return any(
        other.resolve() != here and not is_kicad_backup(other)
        for other in here.parent.glob("*.kicad_pcb")
    )


def _board_stages(repo: Path, sch, pcb, sch_refs, board, placement, routing, fab):
    if sch is None and pcb is None:
        return
    if pcb is None or not (repo / pcb).exists():
        pcb = pcb or sch.with_suffix(".kicad_pcb")
        board.status = "next"
        board.evidence = f"{pcb} does not exist yet"
        board.run = [
            _sync_command(repo, sch, pcb),
            # A new board declares neither; the fab gates refuse it until it does.
            f"kforge board stackup --pcb {_q(pcb)} --copper-oz <oz> --finish <finish>",
            # KiCad's own minimums are not the house's: two are zero.
            f"kforge board rules --pcb {_q(pcb)}",
        ]
        board.check = f"kforge gate --stage layout --pcb {_q(pcb)}"
        return

    design = load_pcb(repo / pcb)
    layout_gate = f"kforge gate --stage layout --pcb {_q(pcb)}"
    # Only parts the board lacks. A footprint with no symbol is normal:
    # mounting holes, fiducials and logos live on the board alone.
    missing = (sch_refs or set()) - set(design.parts)
    if missing:
        board.status = "next"
        board.evidence = (
            f"{len(missing)} schematic parts have no footprint on the board: "
            f"{_some(missing)}"
        )
        board.run = [_sync_command(repo, sch, pcb)]
        board.check = layout_gate
        return
    board.status = "done"
    board.evidence = f"{len(design.parts)} footprints in {pcb}" + (
        "" if sch_refs is not None else " (no schematic to compare)"
    )

    stacked = _unplaced(design)
    if design.outline is None or stacked:
        placement.status = "next"
        placement.evidence = (
            "the board has no outline on Edge.Cuts"
            if design.outline is None
            else f"{len(stacked)} parts sit on top of another: {_some(stacked)}"
        )
        placement.run = [
            "put each anchor part (ICs, connectors) in place.toml",
            f"kforge board place --pcb {_q(pcb)} --anchors place.toml --out pack.toml",
            (_sync_command(repo, sch, pcb) if sch else "kforge board sync ...")
            + " --place pack.toml",
        ]
        placement.check = layout_gate
        return
    placement.status = "done"
    placement.evidence = "an outline, and no two parts on one spot"

    open_nets, total = _without_copper(design)
    if open_nets:
        routing.status = "next"
        routing.evidence = (
            f"{len(open_nets)} of {total} nets have no copper: {_some(open_nets)}"
        )
        routing.run = [f"kforge board route --pcb {_q(pcb)}"]
        # A router treats a plane net as joined by its plane and drops no via.
        planes = sorted({z.net for z in design.zone_outlines if z.net})
        if planes:
            nets = " ".join(f"--net {_q(n)}" for n in planes)
            routing.run.append(f"kforge board stitch --pcb {_q(pcb)} {nets}")
        routing.check = layout_gate
        return
    routing.status = "done"
    routing.evidence = f"all {total} nets have copper; the layout gate finds opens"
    routing.check = layout_gate

    fab_gate = f"kforge gate --stage fab --pcb {_q(pcb)}"
    fab.status = "next"
    fab.check = fab_gate
    found = packages(repo, repo / pcb)
    shared = _shares_folder(repo, pcb)
    own = pcb.parent / "fab" / pcb.stem if shared else pcb.parent / "fab"
    if not found:
        fab.evidence = "no fab package for this board"
        fab.run = [f"kforge board fab --pcb {_q(pcb)} --out {_q(own)}", fab_gate]
        return
    # The one to speak of: a package that is not the board's as it is now,
    # if there is one, since that is the one that must not be uploaded.
    worst = next((p for p in found if p.state != "current"), found[0])
    where = worst.folder.relative_to(repo.resolve())
    # A package with no manifest names no board, so in a folder of several
    # it is taken as each one's. Writing it again where it lies would send
    # every board there, each over the last.
    out = own if worst.state == "unknown" and shared else where
    write = f"kforge board fab --pcb {_q(pcb)} --out {_q(out)}"
    if worst.state == "current":
        fab.evidence = f"the package in {where} was written from the board as it is"
        fab.run = [fab_gate]
    else:
        fab.evidence = f"the package in {where}: {worst.detail}"
        fab.run = [write, fab_gate]


def board_state(repo: Path, name: str, sch: Path | None, pcb: Path | None):
    stages = [Stage(id=i, tool=tool, you=you) for i, tool, you in STAGES]
    brief, golden, circuit, schematic, board, placement, routing, fab = stages
    build = stages[2:]
    try:
        sch_refs = _circuit_and_schematic(repo, sch, circuit, schematic)
        if schematic.status == "done":
            _board_stages(repo, sch, pcb, sch_refs, board, placement, routing, fab)
        elif pcb is not None and (repo / pcb).exists() and sch is not None:
            # kforge.toml names a schematic that is not there. That is not a
            # board with no schematic: it holds the board here, and every
            # gate on it refuses until it is drawn.
            held = circuit if circuit.status == "next" else schematic
            held.evidence = f"{sch} is named in kforge.toml and is not there; " + (
                held.evidence
            )
        elif pcb is not None and (repo / pcb).exists():
            # A board drawn with no schematic still has a place on the ladder.
            circuit.status = schematic.status = "done"
            circuit.evidence = schematic.evidence = (
                "no schematic; the board stands alone"
            )
            circuit.run, schematic.run = [], []
            _board_stages(repo, None, pcb, None, board, placement, routing, fab)
    except (ForgeError, OSError, ValueError) as e:
        # One unreadable board must not hide the others.
        stuck = next((s for s in build if s.status != "done"), build[-1])
        stuck.status = "next"
        stuck.evidence = f"could not read this board's files: {e}"
        stuck.run = ["kforge doctor"]
    started = circuit.evidence != _NOTHING_YET
    _brief(repo, brief, started)
    _golden(repo, name, sch, pcb, golden, started)
    # One next: a rung not done hides everything after it.
    held = next((i for i, s in enumerate(stages) if s.status == "next"), None)
    if held is not None:
        for i in range(held + 1, len(stages)):
            if stages[i].status != "later":
                stages[i] = Stage(*STAGES[i])
    return BoardState(
        name=name,
        sch=str(sch) if sch else None,
        pcb=str(pcb) if pcb else None,
        stages=stages,
    )


def survey(repo: Path) -> list[BoardState]:
    repo = Path(repo)
    return [board_state(repo, n, s, p) for n, s, p in _found_boards(repo)]


def as_json(repo: Path, states: list[BoardState]) -> dict:
    return {
        "repo": str(repo),
        "boards": [
            {
                "name": b.name,
                "sch": b.sch,
                "pcb": b.pcb,
                "next": b.next.id if b.next else None,
                "stages": [asdict(s) for s in b.stages],
            }
            for b in states
        ],
    }


def as_text(states: list[BoardState]) -> str:
    lines: list[str] = []
    for b in states:
        where = b.pcb or b.sch or "no board files yet"
        lines.append(f"{b.name}  ({where})")
        for s in b.stages:
            tag = {"done": "done", "next": "NEXT", "later": "    "}[s.status]
            lines.append(f"  {tag}  {s.id:<10} {s.evidence}".rstrip())
            if s.status != "next":
                continue
            for cmd in s.run:
                lines.append(f"        run:   {cmd}")
            if s.check and s.check not in s.run:
                lines.append(f"        check: {s.check}")
            lines.append(f"        tool:  {s.tool}")
            lines.append(f"        you:   {s.you}")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"
