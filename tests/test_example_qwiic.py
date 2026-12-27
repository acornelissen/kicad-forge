"""examples/qwiic-power is a tutorial that is also a test.

Its README shows a board going from an idea to a fab package with every
gate passing. These hold it to that: the files as committed pass the
gates, and the board can be rebuilt from its circuit with the commands its
own task file names. A tutorial nobody runs goes stale without a sound.
"""

import importlib.util
import json
import shlex
import shutil
import tomllib
from pathlib import Path

import pytest

from kforge import gates
from kforge.cli import main
from kforge.cli.decisions import lint_decisions_file
from kforge.gates.base import Context
from kforge.gates.src_live import FETCH_KEY

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "qwiic-power"
SCH, PCB = "qwiic-power.kicad_sch", "qwiic-power.kicad_pcb"


@pytest.fixture
def board(tmp_path, monkeypatch) -> Path:
    """A copy of the example to work in, as the working folder."""
    repo = tmp_path / "qwiic-power"
    shutil.copytree(EXAMPLE, repo)
    monkeypatch.chdir(repo)
    return repo


def _in_stock(url, body):
    """The stock lookup, answered here: a test must not go to JLCPCB."""
    item = {
        "componentCode": json.loads(body)["keyword"],
        "stockCount": 1000,
        "componentLibraryType": "base",
        "describe": "",
    }
    return json.dumps({"code": 200, "data": {"componentPageInfo": {"list": [item]}}})


def _stage(repo: Path, stage: str):
    from kforge.gates.overrides import for_board, load_overrides

    pcb = repo / PCB
    ctx = Context(
        repo=repo,
        sch=repo / SCH,
        pcb=pcb if pcb.exists() else None,  # not yet, straight after capture
        extras={FETCH_KEY: _in_stock},
    )
    ctx.overrides = for_board(load_overrides(repo), ctx.board_names)
    return gates.run_stage(ctx, stage)


def _failures(results) -> dict:
    return {
        r.gate_id: [f"[{f.key}] {f.detail}" for f in r.findings]
        for r in results
        if r.status == "fail"
    }


def test_the_decisions_log_is_in_order():
    result = lint_decisions_file(EXAMPLE / "decisions.md")
    assert result.ok and len(result.numbers) == 12


def test_every_ic_on_the_board_has_a_shipped_part_fact():
    """The tutorial says kforge already holds the regulator's datasheet
    requirements. It must."""
    from kforge.facts.parts import load_part_facts
    from kforge.sch.read import load_hierarchy, to_design

    parts = to_design(load_hierarchy(EXAMPLE / "qwiic-power.kicad_sch")).parts
    (regulator,) = [p for p in parts.values() if p.lcsc == "C404027"]
    found = load_part_facts().find(regulator)
    assert found.status == "ok" and found.fact is not None
    assert found.fact.ident.label == "Texas Instruments TLV75533PDBVR"


def test_the_readme_names_only_tasks_the_board_has():
    tasks = tomllib.loads((EXAMPLE / "mise.toml").read_text())["tasks"]
    readme = (EXAMPLE / "README.md").read_text()
    named = {
        line.split("mise run ", 1)[1].split()[0]
        for line in readme.splitlines()
        if line.startswith("$ mise run ")
    }
    assert named == {"capture", "board", "route", "fab"}
    assert named <= set(tasks)


# The KiCad whose footprint library the committed board was built from.
# 10.0.8's fiducial footprint marks its pad as a fiducial; 10.0.3's does not.
_BUILT_WITH = (10, 0, 8)


def _kicad_version() -> tuple[int, ...]:
    from kforge.kicad import _run

    return tuple(int(n) for n in _run(["version"]).stdout.strip().split(".")[:3])


@pytest.mark.kicad
@pytest.mark.parametrize("stage", ["sch", "layout", "fab"])
def test_the_board_as_committed_passes_every_gate(board, stage):
    results = _stage(board, stage)
    failures = _failures(results)
    if set(failures) == {"PCB-LIB"} and _kicad_version() < _BUILT_WITH:
        # PCB-LIB doing its job: this machine's library is older than the
        # one the board was built from, so the two differ. Not the board's
        # fault, and the rebuild test below still builds it from here.
        pytest.skip(
            "this KiCad's footprint library is older than the "
            f"{'.'.join(map(str, _BUILT_WITH))} one the tutorial board was built "
            "from: update KiCad"
        )
    assert failures == {}
    assert gates.shippable(results)


@pytest.mark.kicad
def test_the_accepted_findings_are_still_the_ones_on_the_board(board):
    """The tutorial accepts the USB-C connector standing over the edge, and
    its outline crossing that edge. If either accept ever stops matching,
    the story is wrong."""
    from kforge.gates.overrides import load_overrides

    results = {r.gate_id: r for r in _stage(board, "layout")}
    silk, panel = results["PCB-SILK"], results["FAB-PANEL"]
    assert {f.key for f in silk.accepted} == {"silk_edge_clearance:J1:8a23cd86"}
    assert {f.key for f in panel.accepted} == {"overhang:J1"}
    assert gates.dead_overrides(load_overrides(board), [silk, panel]) == []


def _can_route() -> bool:
    from kforge.board import _java, freerouting_jar, java_major

    return freerouting_jar().is_file() and (java_major(_java()) or 0) >= 25


def _task_commands(repo: Path, task: str) -> list[list[str]]:
    run = tomllib.loads((repo / "mise.toml").read_text())["tasks"][task]["run"]
    commands = [run] if isinstance(run, str) else run
    return [shlex.split(c) for c in commands]


@pytest.mark.kicad
@pytest.mark.pcbnew
@pytest.mark.skipif(not _can_route(), reason="needs Freerouting cached and Java 25")
def test_the_board_rebuilds_from_its_circuit_with_its_own_tasks(board, capsys):
    """Throw away everything the tools made and make it again, running the
    commands the example's task file lists, in the order its README gives."""
    if importlib.util.find_spec("skidl") is None:
        pytest.skip("needs SKiDL (the skidl extra)")
    for made in (SCH, PCB, "pack.toml", "qwiic-power.kicad_prl"):
        (board / made).unlink(missing_ok=True)
    shutil.rmtree(board / "fab")

    def run(task: str) -> None:
        for argv in _task_commands(board, task):
            assert argv[0] == "kforge", argv
            if argv[1] == "gate":
                continue  # the fab task ends in the fab gate, run below offline
            code = main(argv[1:])
            assert code == 0, (argv, capsys.readouterr().out)

    run("capture")
    assert _failures(_stage(board, "sch")) == {}
    run("board")
    run("route")
    assert _failures(_stage(board, "layout")) == {}
    run("fab")
    assert sorted(p.name for p in (board / "fab").iterdir()) == [
        # What to order as SMT and through-hole assembly.
        "assembly.md",
        "bom.csv",
        "cpl.csv",
        "gerbers.zip",
        # What the package was written from: FAB-PACKAGE reads it back.
        "kforge.package.json",
    ]
    results = _stage(board, "fab")
    assert _failures(results) == {}
    assert gates.shippable(results)


def _resaved(repo: Path) -> None:
    """The board and schematic as this KiCad saves them: KiCad 11 writes
    its own format (board 20261031, schematic 20261130), KiCad 10 its own."""
    from kforge.kicad import _run

    _run(["pcb", "upgrade", "--force", str(repo / PCB)])
    _run(["sch", "upgrade", "--force", str(repo / SCH)])


def _unordered(design) -> dict:
    """A Design as a dict, its lists as sets: KiCad 11 saves a board's
    tracks and a footprint's drawings in another order than KiCad 10, and
    no reader or gate depends on the order."""
    import dataclasses

    d = dataclasses.asdict(design)
    d.pop("source")
    for part in d["parts"].values():
        part["courtyard"] = sorted(part["courtyard"])
    for key, value in d.items():
        if isinstance(value, (list, tuple)):
            d[key] = sorted(value, key=repr)
    return d


@pytest.mark.kicad
def test_the_board_saved_by_this_kicad_reads_as_the_board_committed(board):
    """kforge reads a board in the format of the KiCad it runs with. On
    KiCad 11 every part of the resaved board read at (0, 0) until the reader
    learned (transform ...)."""
    from kforge.model.from_pcb import load_pcb

    committed = _unordered(load_pcb(board / PCB))
    _resaved(board)
    assert _unordered(load_pcb(board / PCB)) == committed


@pytest.mark.kicad
@pytest.mark.parametrize("stage", ["sch", "layout", "fab"])
def test_the_board_saved_by_this_kicad_gets_the_same_verdict(board, stage):
    """Every gate says the same of the board in this KiCad's own format as
    of the board committed: the same status and the same finding keys, so
    an accept recorded on one still matches on the other. FAB-PACKAGE is
    left out: the package records the board file's bytes, and a board saved
    again is a new file whose package is stale until it is exported again."""

    def verdict():
        return {
            r.gate_id: (r.status, sorted(f.key for f in r.findings))
            for r in _stage(board, stage)
            if r.gate_id != "FAB-PACKAGE"
        }

    before = verdict()
    _resaved(board)
    assert verdict() == before
