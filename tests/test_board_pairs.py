"""[boards.<name>] sch and pcb pair each board's files, where several
boards share a repo or a folder."""

from __future__ import annotations

import json
import shlex
import tomllib

import pytest

from kforge import ForgeError
from kforge.cli import main
from kforge.cli.discover import resolve
from kforge.cli.next import survey
from kforge.config import board_config, board_names
from kforge.harness.mise_stubs import sync_repo
from tests.test_next import OUTLINE, _part, _pcb, _sch
from tests.typing_helpers import must

PAIRS = """\
[board]
fab = "jlcpcb"

[boards.main]
sch = "schematic/main.kicad_sch"
pcb = "layout/main.kicad_pcb"

[boards.flex]
sch = "schematic/flex.kicad_sch"
pcb = "layout/flex.kicad_pcb"
fab = "pcbway"
"""


def _repo(tmp_path, draw=("main", "flex")):
    (tmp_path / "schematic").mkdir()
    (tmp_path / "layout").mkdir()
    for name in ("main", "flex"):
        if name in draw:
            (tmp_path / "schematic" / f"{name}.kicad_sch").write_text(
                _sch(["R1", "R2"])
            )
        (tmp_path / "layout" / f"{name}.kicad_pcb").write_text(
            _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5))
        )
    (tmp_path / "kforge.toml").write_text(PAIRS)
    return tmp_path


def test_a_board_answers_first_to_the_table_that_names_it(tmp_path):
    repo = _repo(tmp_path)
    assert board_names(repo, repo / "layout" / "flex.kicad_pcb")[0] == "flex"
    assert board_names(repo, repo / "schematic" / "main.kicad_sch")[0] == "main"


def test_two_boards_in_one_folder_take_their_own_settings(tmp_path):
    """Both boards sit in layout/, so by folder they were one board and
    took the same settings."""
    repo = _repo(tmp_path)
    flex = board_names(repo, repo / "layout" / "flex.kicad_pcb")
    main_ = board_names(repo, repo / "layout" / "main.kicad_pcb")
    assert board_config(repo, flex)["fab"] == "pcbway"
    assert board_config(repo, main_)["fab"] == "jlcpcb"


def test_a_given_file_takes_the_partner_its_table_names(tmp_path):
    repo = _repo(tmp_path)
    sch, pcb = repo / "schematic" / "flex.kicad_sch", repo / "layout" / "flex.kicad_pcb"
    assert resolve(repo, None, pcb) == (sch, pcb)
    assert resolve(repo, sch, None) == (sch, pcb)


def test_each_named_board_gets_tasks_by_its_name_and_pair(tmp_path):
    repo = _repo(tmp_path)
    sync_repo(repo)
    tasks = tomllib.loads((repo / "mise.toml").read_text())["tasks"]
    assert tasks["kforge:gate-fab:flex"]["run"] == (
        "kforge gate --stage fab --sch schematic/flex.kicad_sch"
        " --pcb layout/flex.kicad_pcb"
    )


def test_next_walks_each_named_board_with_its_own_pair(tmp_path, capsys, monkeypatch):
    from kforge import gates

    monkeypatch.setattr(gates, "all_gates", list)
    repo = _repo(tmp_path)
    states = {s.name: must(s.next) for s in survey(repo)}
    assert set(states) == {"main", "flex"}
    main([*shlex.split(states["flex"].check)[1:], "--repo", str(repo), "--json"])
    ran = json.loads(capsys.readouterr().out)
    assert (ran["sch"], ran["pcb"]) == (
        "schematic/flex.kicad_sch",
        "layout/flex.kicad_pcb",
    )


def test_a_named_schematic_that_is_missing_holds_its_board(tmp_path):
    repo = _repo(tmp_path, draw=("main",))
    states = {s.name: must(s.next) for s in survey(repo)}
    assert states["flex"].id in ("circuit", "schematic")
    assert "schematic/flex.kicad_sch is named in kforge.toml" in states["flex"].evidence


def test_a_table_that_names_one_file_alone_is_refused(tmp_path):
    repo = _repo(tmp_path)
    (repo / "kforge.toml").write_text('[boards.flex]\npcb = "layout/flex.kicad_pcb"\n')
    with pytest.raises(ForgeError, match=r"\[boards\.flex\]"):
        resolve(repo, None, repo / "layout" / "flex.kicad_pcb")


def test_two_tables_that_name_one_board_are_refused(tmp_path):
    repo = _repo(tmp_path)
    (repo / "kforge.toml").write_text(
        PAIRS + '\n[boards.again]\nsch = "schematic/main.kicad_sch"\n'
        'pcb = "layout/flex.kicad_pcb"\n'
    )
    with pytest.raises(
        ForgeError, match=r"\[boards\.\w+\] and \[boards\.again\] both name"
    ):
        board_names(repo, repo / "layout" / "flex.kicad_pcb")


def test_a_named_board_not_drawn_yet_is_on_the_ladder(tmp_path):
    """A [boards.<name>] table counts before its board is drawn, as [board]
    does: naming it is how a repo says what it is about to build."""
    repo = _repo(tmp_path)
    (repo / "layout" / "flex.kicad_pcb").unlink()
    assert {s.name for s in survey(repo)} == {"main", "flex"}
