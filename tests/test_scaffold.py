"""kforge new: a starter board repo that runs the whole pipeline."""

import importlib.util
import json
import re
import shlex
import tomllib
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board import FREEROUTING_SHA256, FREEROUTING_VERSION
from kforge.board.rules import KICAD_DEFAULTS
from kforge.cli import main
from kforge.cli.decisions import lint_decisions_file
from kforge.cli.doctor import run_doctor
from kforge.cli.next import survey
from kforge.facts import load_fab_profile, load_rotations
from kforge.scaffold import new_board, seed_rules
from tests.typing_helpers import must

FILES = [
    ".github/workflows/kforge-gate.yml",
    ".gitignore",
    "AGENTS.md",
    "CLAUDE.md",
    "README.md",
    "blinky.kicad_dru",
    "blinky.kicad_pro",
    "circuits/board.py",
    "decisions.md",
    "golden.yaml",
    "kforge.toml",
    "mise.toml",
    "outline.dxf",
    "place.toml",
]


@pytest.fixture
def repo(tmp_path) -> Path:
    dest = tmp_path / "blinky"
    new_board(dest)
    return dest


def test_it_writes_the_starter_files_and_nothing_else(tmp_path):
    dest = tmp_path / "blinky"
    assert [p.as_posix() for p in new_board(dest)] == FILES
    on_disk = sorted(
        p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()
    )
    assert on_disk == FILES
    assert sorted(p.name for p in tmp_path.iterdir()) == ["blinky"]


def test_no_placeholder_is_left_in_any_file(repo):
    for path in repo.rglob("*"):
        if path.is_file():
            assert not re.search(r"__[A-Z_]+__", path.read_text()), path


def test_the_board_takes_the_folders_name_unless_told(tmp_path):
    new_board(tmp_path / "amp")
    assert (tmp_path / "amp" / "amp.kicad_pro").is_file()
    new_board(tmp_path / "My Boards", name="preamp")
    assert (tmp_path / "My Boards" / "preamp.kicad_pro").is_file()
    cfg = tomllib.loads((tmp_path / "My Boards" / "kforge.toml").read_text())
    assert cfg["board"]["pcb"] == "preamp.kicad_pcb"


@pytest.mark.parametrize("name", ["my board", "a;b", "-x", "$(id)", "a/b", ""])
def test_a_name_that_would_need_quoting_is_refused(tmp_path, name):
    with pytest.raises(ForgeError, match="cannot be a board name"):
        new_board(tmp_path / "x", name=name or " ")
    assert not (tmp_path / "x").exists()


def test_a_folder_with_anything_in_it_is_refused_and_left_alone(tmp_path):
    (tmp_path / "notes.txt").write_text("mine")
    with pytest.raises(ForgeError, match=r"is not empty \(notes\.txt\)"):
        new_board(tmp_path, name="blinky")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes.txt"]


def test_a_freshly_initialised_git_folder_is_fine(tmp_path):
    (tmp_path / ".git").mkdir()
    new_board(tmp_path, name="blinky")
    assert (tmp_path / "kforge.toml").is_file()


def test_a_file_where_the_folder_should_be_is_refused(tmp_path):
    (tmp_path / "blinky").write_text("")
    with pytest.raises(ForgeError, match="not a folder"):
        new_board(tmp_path / "blinky")


def test_an_unknown_fab_house_is_refused_before_anything_is_written(tmp_path):
    with pytest.raises(ForgeError):
        new_board(tmp_path / "blinky", fab="nosuchhouse")
    assert not (tmp_path / "blinky").exists()


def test_the_projects_rules_are_the_houses_floor_never_below_kicads():
    assert seed_rules(load_fab_profile("jlcpcb")) == {
        "min_clearance": 0.1,  # JLCPCB 1 oz 2-layer; KiCad's own is 0
        "min_connection": 0.1,  # the track floor; KiCad's own is 0
        "min_hole_to_hole": 0.25,  # KiCad's, stricter than JLCPCB's 0.2
        "min_text_height": 1.0,  # JLCPCB's; KiCad's own is 0.8
        "min_through_hole_diameter": 0.3,  # KiCad's, stricter than 0.15
        "min_track_width": 0.2,  # KiCad's, stricter than 0.10
        "min_via_diameter": 0.5,  # KiCad's, stricter than 0.25
    }


@pytest.mark.parametrize("fab", ["jlcpcb", "pcbway", "nextpcb"])
def test_the_rules_arm_every_check_pcb_armed_needs(fab):
    rules = seed_rules(load_fab_profile(fab))
    for rule in ("min_clearance", "min_connection", "min_track_width"):
        assert rules[rule] > 0, rule
    for rule, value in rules.items():
        assert value >= KICAD_DEFAULTS[rule], rule


def test_the_house_s_text_floor_holds_text_only(repo):
    """Intended change: the floor was min_text_thickness, which KiCad 11
    holds every silk line to; KiCad's footprints draw silk at 0.12 mm."""
    from kforge.model.dru import silk_text_floor

    dru = (repo / "blinky.kicad_dru").read_text()
    assert silk_text_floor(dru, None) == (0.15, "kforge: silkscreen text strokes")
    pro = json.loads((repo / "blinky.kicad_pro").read_text())
    assert "min_text_thickness" not in pro["board"]["design_settings"]["rules"]


def test_the_project_file_holds_those_rules(repo):
    pro = json.loads((repo / "blinky.kicad_pro").read_text())
    assert pro["board"]["design_settings"]["rules"] == seed_rules(
        load_fab_profile("jlcpcb")
    )
    assert pro["meta"]["filename"] == "blinky.kicad_pro"


def test_the_config_names_the_board_and_its_house(tmp_path):
    new_board(tmp_path / "amp", fab="pcbway")
    cfg = tomllib.loads((tmp_path / "amp" / "kforge.toml").read_text())
    assert cfg["board"] == {
        "sch": "amp.kicad_sch",
        "pcb": "amp.kicad_pcb",
        "fab": "pcbway",
        "stackup": {"layers": 2, "thickness_mm": 1.6},
    }
    assert cfg["golden"] == {
        "file": "golden.yaml",
        "boards": {"amp.kicad_sch": "amp"},
    }
    assert "PCBWay" in (tmp_path / "amp" / "decisions.md").read_text()


def test_the_tasks_cover_each_step_and_pin_freerouting(repo):
    mise = tomllib.loads((repo / "mise.toml").read_text())
    assert mise["tools"]["java"] == "temurin-25"
    tasks = mise["tasks"]
    assert {"setup", "capture", "board", "route", "fab"} <= set(tasks)
    assert {"kforge:gate-sch", "kforge:gate-layout", "kforge:gate-fab"} <= set(tasks)
    setup = tasks["setup"]["run"]
    assert FREEROUTING_SHA256 in setup
    assert f"/v{FREEROUTING_VERSION}/freerouting-{FREEROUTING_VERSION}.jar" in setup
    # The download is checked before it is moved to where kforge runs it.
    assert setup.index('shasum -a 256 -c -\n  mv "$jar.part"') > 0
    assert tasks["capture"]["run"] == (
        "kforge sch render --circuit circuits/board.py --out . --name blinky"
    )


def test_the_decisions_log_passes_its_own_lint(repo):
    result = lint_decisions_file(repo / "decisions.md")
    assert result.ok and result.numbers == (1, 2, 3)


def test_agents_are_told_where_to_start(repo):
    claude = (repo / "CLAUDE.md").read_text()
    assert "kforge next" in claude and "kforge:begin" in claude
    assert "CLAUDE.md" in (repo / "AGENTS.md").read_text()


def test_doctor_passes_a_new_board_and_says_it_is_not_drawn_yet(repo):
    """`mise run setup` ends in kforge doctor, on a board whose schematic
    does not exist yet: doctor must pass it without claiming to have found
    the files kforge.toml names."""
    checks = {c.name: c for c in run_doctor(repo)}
    board = checks["board files"]
    assert not board.ok and board.needed_for == "kforge gate"
    assert "not there yet" in board.detail
    assert checks["harness sync"].ok


def test_next_starts_at_the_brief_then_the_circuit_with_one_command(repo):
    (state,) = survey(repo)
    assert must(state.next).id == "brief"
    # Once the Brief is the board's own, the golden netlist the starter
    # ships covers its circuit, so the circuit is next.
    decisions = repo / "decisions.md"
    decisions.write_text(
        decisions.read_text().replace(
            "Replace this paragraph.", "A lamp that shows 5 V is present."
        )
    )
    (state,) = survey(repo)
    assert [s.status for s in state.stages[:2]] == ["done", "done"]
    assert must(state.next).id == "circuit"
    assert must(state.next).run == [
        "kforge sch render --circuit circuits/board.py --out . --name blinky"
    ]


def test_the_outline_is_one_that_board_sync_reads(repo):
    from kforge.board.dxf import read_dxf

    lines = read_dxf(repo / "outline.dxf")
    assert [e.kind for e in lines] == ["line"] * 4
    assert {e.layer for e in lines} == {"OUTLINE"}
    xs = {x for e in lines for x in (e.x1, e.x2)}
    ys = {y for e in lines for y in (e.y1, e.y2)}
    assert xs == {0.0, 30.0} and ys == {0.0, 20.0}


def _circuit(repo) -> str:
    return (repo / "circuits" / "board.py").read_text()


def test_the_circuit_is_python_that_leaves_one_netlist(repo):
    source = _circuit(repo)
    compile(source, "board.py", "exec")
    assert source.rstrip().endswith("generate_netlist()")


def test_every_part_in_the_circuit_is_placed_inside_the_outline(repo):
    circuit = _circuit(repo)
    refs = set(re.findall(r'ref="([A-Z]+\d+)"', circuit))
    # The three fiducials FAB-FIDUCIAL asks for are made in a loop.
    refs |= set(re.findall(r'"(FID\d)"', circuit))
    placed = tomllib.loads((repo / "place.toml").read_text())["place"]
    # R1, the one two-pad passive, is left to `kforge board place`, which
    # the board task runs: the starter shows the pipeline a real board uses.
    assert refs == {"J1", "R1", "D1", "FID1", "FID2", "FID3"}
    assert set(placed) == refs - {"R1"}
    for ref, at in placed.items():
        assert 0 < at["x"] < 30 and 0 < at["y"] < 20, ref


def test_every_part_in_the_circuit_has_a_shipped_rotation_fact(repo):
    # Without one FAB-ROT refuses the starter board's own fab package.
    codes = set(re.findall(r'lcsc="(C\d+)"', _circuit(repo)))
    assert len(codes) == 3
    assert codes <= set(load_rotations())


def test_cli_lists_what_it_wrote_and_what_to_do_next(tmp_path, capsys):
    assert main(["new", str(tmp_path / "blinky"), "--fab", "nextpcb"]) == 0
    out = capsys.readouterr().out
    assert "wrote 14 files" in out and "circuits/board.py" in out
    assert "kforge next" in out
    cfg = tomllib.loads((tmp_path / "blinky" / "kforge.toml").read_text())
    assert cfg["board"]["fab"] == "nextpcb"


def test_cli_refuses_a_folder_in_use(tmp_path, capsys):
    (tmp_path / "keep.me").write_text("")
    assert main(["new", str(tmp_path)]) == 2
    assert "is not empty" in capsys.readouterr().err


def _can_route() -> bool:
    from kforge.board import _java, freerouting_jar, java_major

    return freerouting_jar().is_file() and (java_major(_java()) or 0) >= 25


@pytest.mark.kicad
@pytest.mark.pcbnew
@pytest.mark.skipif(not _can_route(), reason="needs Freerouting cached and Java 25")
def test_the_starter_board_goes_from_circuit_to_a_shippable_fab_package(
    repo, capsys, monkeypatch
):
    """The promise of kforge new: every stage runs, and every gate passes."""
    if importlib.util.find_spec("skidl") is None:
        pytest.skip("needs SKiDL (the skidl extra)")
    from kforge import gates
    from kforge.gates.base import Context
    from kforge.gates.src_live import FETCH_KEY

    monkeypatch.chdir(repo)
    sch, pcb = "blinky.kicad_sch", "blinky.kicad_pcb"

    def run(*args) -> int:
        code = main(list(args))
        assert code == 0, capsys.readouterr().out
        return code

    run(
        "sch",
        "render",
        "--circuit",
        "circuits/board.py",
        "--out",
        ".",
        "--name",
        "blinky",
    )
    run("gate", "--stage", "sch")
    # The starter's golden netlist is checked, not skipped.
    assert "PASS  SCH-GOLDEN" in capsys.readouterr().out
    # The board and route tasks as `mise run` would: what a new board's
    # owner runs is what is proven here.
    tasks = tomllib.loads((repo / "mise.toml").read_text())["tasks"]
    for task in ("board", "route"):
        for command in tasks[task]["run"]:
            run(*shlex.split(command.removeprefix("kforge ")))
    out = capsys.readouterr().out
    assert "packed 1 part(s)" in out and "label(s)" in out
    run("gate", "--stage", "layout")
    run("board", "fab", "--pcb", pcb, "--out", "fab")
    assert (repo / "fab" / "gerbers.zip").is_file()

    # The fab stage with stock answered locally: a test must not go to JLCPCB.
    def in_stock(url, body):
        code = json.loads(body)["keyword"]
        item = {
            "componentCode": code,
            "stockCount": 1000,
            "componentLibraryType": "base",
            "describe": "",
        }
        reply = {"code": 200, "data": {"componentPageInfo": {"list": [item]}}}
        return json.dumps(reply)

    ctx = Context(
        repo=repo, sch=repo / sch, pcb=repo / pcb, extras={FETCH_KEY: in_stock}
    )
    results = gates.run_stage(ctx, "fab")
    failed = {
        r.gate_id: [f.detail for f in r.findings] for r in results if r.status == "fail"
    }
    assert failed == {}
    assert gates.shippable(results)


def test_the_golden_netlist_covers_the_starter_circuit(repo):
    from kforge.golden import load_golden

    board = load_golden(repo / "golden.yaml").boards["blinky"]
    assert set(board.nets) == {"VIN", "LED_A", "GND"}
    members = {m.split(":")[0] for net in board.nets.values() for m in net}
    assert members == {"J1", "R1", "D1"}
