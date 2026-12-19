"""What SCH-GOLDEN and FAB-GOLDEN share: finding the golden file, picking the
board, and running the comparison.

The two gates differ only in which issue kinds they refuse. SCH-GOLDEN refuses
wrong connections, which are defects from the first sheet onwards. FAB-GOLDEN
refuses incompleteness, which is only a defect when something is about to be
ordered. Everything up to that split lives here.
"""

from __future__ import annotations

from pathlib import Path

from kforge import ForgeError
from kforge.config import CONFIG, load_repo_toml
from kforge.gates.base import Context
from kforge.golden import Issue, check_board, load_golden


def _config(repo: Path) -> dict:
    return load_repo_toml(repo, CONFIG).get("golden", {})


def board_key(ctx: Context, cfg: dict) -> str:
    """Which board in the golden file this schematic is.

    A repo with one KiCad project per directory needs no configuration: the
    directory name is the board name. dyad.ink's hardware/main/main.kicad_sch
    is "main". `[golden.boards]` maps a path explicitly where that does not
    hold.
    """
    return board_keys(ctx, cfg)[-1]


def board_keys(ctx: Context, cfg: dict) -> tuple[str, ...]:
    """The names this schematic's board may go by in the golden file: the
    one `[golden.boards]` gives it, or else every name the board answers to
    (its path in the repo, then its folder's name while that is its alone)."""
    overrides = cfg.get("boards", {})
    for path, name in overrides.items():
        if Path(path) == ctx.sch or (ctx.repo / path) == ctx.sch:
            return (name,)
    return ctx.board_names or (ctx.sch_path().parent.name,)


def _find_board(golden, keys: tuple[str, ...]):
    """(the golden board, the name it was found under), by the first of the
    board's names the file has."""
    for key in keys:
        if key in golden.boards:
            return golden.boards[key], key
    return None, keys[-1]


def golden_board(ctx: Context):
    """The golden board this schematic is checked against, or None when the
    repo has no golden file or the file does not cover this board."""
    if ctx.sch is None:
        return None
    cfg = _config(ctx.repo)
    configured = cfg.get("file")
    if not configured or not (ctx.repo / configured).exists():
        return None
    return _find_board(load_golden(ctx.repo / configured), board_keys(ctx, cfg))[0]


def evaluate(ctx: Context) -> tuple[list[Issue], str] | tuple[None, str]:
    """(issues, board name), or (None, why this gate does not apply)."""
    if ctx.sch is None:
        return None, "no schematic"
    cfg = _config(ctx.repo)
    configured = cfg.get("file")
    if not configured:
        return None, "no [golden] file in kforge.toml"
    path = ctx.repo / configured
    if not path.exists():
        # The repo asked for this check and it cannot be made: a refusal,
        # which run_stage turns into this gate's failure. Reporting n/a
        # would let a renamed or uncommitted golden file pass in silence.
        raise ForgeError(
            f"{configured} is missing; kforge.toml's [golden] file names it"
        )

    golden = load_golden(path)
    board, name = _find_board(golden, board_keys(ctx, cfg))
    if board is None:
        return None, f"{configured} does not cover board {name!r}"

    return check_board(board, ctx.netlist()), name


def tally(issues: list[Issue]) -> str:
    counts: dict[str, int] = {}
    for i in issues:
        counts[i.kind] = counts.get(i.kind, 0) + 1
    if not counts:
        return "no issues"
    return ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items()))
