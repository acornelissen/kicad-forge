"""Find a board's schematic and PCB files without being told where they are."""

from __future__ import annotations

from pathlib import Path

from kforge import ForgeError
from kforge.config import CONFIG, COPIES, load_repo_toml, named_pair

# .history/: editor/backup snapshots. fab_*/: fab-export output directories
# (gerbers etc, not source files). *-bak, .autosave: manual/editor backups.
# A board repo whose backup convention doesn't match these gets no exclusion
# rather than a silent guess - write kforge.toml's [board] sch/pcb instead.
EXCLUDE = (".history", "fab_", "-bak", ".autosave", *COPIES)


def _glob_one(repo: Path, pattern: str) -> Path | None:
    hits = [p for p in repo.rglob(pattern) if not any(x in str(p) for x in EXCLUDE)]
    if len(hits) > 1:
        raise ForgeError(
            f"{len(hits)} {pattern} files in {repo}; write kforge.toml with "
            f"[board] sch/pcb paths to disambiguate: "
            f"{sorted(str(h) for h in hits)[:4]}"
        )
    return hits[0] if hits else None


def discover(repo: Path) -> tuple[Path | None, Path | None]:
    board = load_repo_toml(repo, CONFIG).get("board", {})
    sch = repo / board["sch"] if "sch" in board else None
    pcb = repo / board["pcb"] if "pcb" in board else None
    if sch or pcb:
        return sch, pcb
    return _glob_one(repo, "*.kicad_sch"), _glob_one(repo, "*.kicad_pcb")


def _same(a: Path, b: Path) -> bool:
    return Path(a).resolve() == Path(b).resolve()


def _schematic_beside(pcb: Path) -> Path | None:
    own = pcb.with_suffix(".kicad_sch")
    if own.exists():
        return own
    roots = [
        p.with_suffix(".kicad_sch")
        for p in sorted(pcb.parent.glob("*.kicad_pro"))
        if p.with_suffix(".kicad_sch").exists()
    ]
    return roots[0] if len(roots) == 1 else None


def resolve(
    repo: Path, sch: Path | None, pcb: Path | None
) -> tuple[Path | None, Path | None]:
    """The (sch, pcb) pair a command should use.

    Anything given is used as given; only what is missing is looked for. When
    one of the pair is given and kforge.toml's [board] names it with its
    partner, the other is that partner, wherever it is and whether it exists
    yet. Otherwise the other is the file of the same stem beside
    it, never a repo-wide search: a repo with one KiCad
    project per directory has one board per schematic, and a search would
    either refuse the repo as ambiguous or pick a different board.
    """
    pair = named_pair(repo)
    if pair is not None and (sch is None) != (pcb is None):
        named_sch, named_pcb = repo / pair[0], repo / pair[1]
        if sch is not None and _same(sch, named_sch):
            return Path(sch), named_pcb
        if pcb is not None and _same(pcb, named_pcb):
            return named_sch, Path(pcb)
    if sch is not None and pcb is None:
        sibling = Path(sch).with_suffix(".kicad_pcb")
        return Path(sch), sibling if sibling.exists() else None
    if pcb is not None and sch is None:
        # The same the other way round: a board's schematic is the one of
        # its own name beside it, or its folder's one root sheet. In a repo
        # of several boards a search found them all and refused, which made
        # `kforge gate --pcb one-of-them` unusable.
        return _schematic_beside(Path(pcb)), Path(pcb)
    if sch is None or pcb is None:
        d_sch, d_pcb = discover(repo)
        sch, pcb = sch or d_sch, pcb or d_pcb
    return (Path(sch) if sch else None), (Path(pcb) if pcb else None)
