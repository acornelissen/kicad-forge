"""Which board is this?

A board was known by its folder's name alone. "Product A/v1" and
"Product B/v1" shared their overrides, their [boards.v1] settings and their
golden board; and a board at the root of its repo was known by whatever the
checkout folder happened to be called, so a clone under another name lost
its overrides.

A board is now known by its project folder's path inside the repo. The
bare folder name still answers, for what is already written down, as long
as only one board in the repo has it.
"""

import subprocess

import pytest

from kforge import ForgeError
from kforge.cli import main
from kforge.config import board_config, board_names
from kforge.gates.overrides import Override, for_board, load_overrides


def _board(repo, folder):
    d = repo / folder if folder != "." else repo
    d.mkdir(parents=True, exist_ok=True)
    (d / "b.kicad_pcb").write_text("(kicad_pcb)")
    (d / "b.kicad_sch").write_text("(kicad_sch)")
    return d / "b.kicad_pcb"


def test_a_board_is_known_by_its_path_in_the_repo(tmp_path):
    pcb = _board(tmp_path, "Product A/v1")
    assert board_names(tmp_path, pcb)[0] == "Product A/v1"


def test_a_board_at_the_root_is_known_as_dot_whatever_the_folder_is_called(tmp_path):
    for checkout in ("blinky", "blinky-main"):
        repo = tmp_path / checkout
        pcb = _board(repo, ".")
        assert board_names(repo, pcb)[0] == "."


def test_the_bare_folder_name_still_answers_when_it_is_the_only_one(tmp_path):
    pcb = _board(tmp_path, "hw/rev-a")
    _board(tmp_path, "hw/rev-b")
    assert board_names(tmp_path, pcb) == ("hw/rev-a", "rev-a")


def test_a_folder_name_two_boards_share_answers_for_neither(tmp_path):
    a = _board(tmp_path, "Product A/v1")
    b = _board(tmp_path, "Product B/v1")
    assert board_names(tmp_path, a) == ("Product A/v1",)
    assert board_names(tmp_path, b) == ("Product B/v1",)


def test_settings_are_found_by_path_and_by_a_unique_bare_name(tmp_path):
    a = _board(tmp_path, "Product A/v1")
    _board(tmp_path, "Product B/v1")
    flex = _board(tmp_path, "hinge-flex")
    (tmp_path / "kforge.toml").write_text(
        '[board]\nfab = "jlcpcb"\n'
        '[boards."Product A/v1"]\nfab = "pcbway"\n'
        '[boards.v1]\nfab = "nextpcb"\n'
        '[boards.hinge-flex]\nfab = "jlcpcb-flex"\n'
    )
    assert board_config(tmp_path, board_names(tmp_path, a))["fab"] == "pcbway"
    assert board_config(tmp_path, board_names(tmp_path, flex))["fab"] == "jlcpcb-flex"


def test_a_table_named_by_a_shared_folder_name_is_refused_not_dropped(tmp_path):
    """dyad.ink, 2026-12-29: a copy of hardware/main made "main" two boards,
    [boards.main] stopped matching, and the board fell back to [board]'s fab
    house without a word. A table that can no longer say which board it is
    for is refused, for the board it would have applied to."""
    b = _board(tmp_path, "Product B/v1")
    _board(tmp_path, "Product A/v1")
    flex = _board(tmp_path, "hinge-flex")
    (tmp_path / "kforge.toml").write_text(
        '[board]\nfab = "nextpcb"\n'
        '[boards.v1]\nfab = "jlcpcb"\n'
        '[boards.hinge-flex]\nfab = "jlcpcb-flex"\n'
    )
    with pytest.raises(ForgeError, match=r"\[boards\.v1\].*2 boards.*Product B/v1"):
        board_config(tmp_path, board_names(tmp_path, b))
    assert board_config(tmp_path, board_names(tmp_path, flex))["fab"] == "jlcpcb-flex"


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_a_git_ignored_copy_of_a_board_does_not_make_its_name_shared(tmp_path):
    """dyad.ink's publish extracts the release into an ignored folder inside
    the repo; that copy is not a board of the repo."""
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("hardware/releases/\n")
    pcb = _board(tmp_path, "hardware/main")
    _board(tmp_path, "hardware/releases/tmp/hardware/main")
    assert board_names(tmp_path, pcb) == ("hardware/main", "main")


def _override(board):
    return Override(gate="G", key="k", because="x", date="2026-12-06", board=board)


def test_an_override_applies_to_its_own_board_and_no_other(tmp_path):
    a = _board(tmp_path, "Product A/v1")
    b = _board(tmp_path, "Product B/v1")
    recorded = [_override("Product A/v1"), _override(""), _override("v1")]
    for_a = for_board(recorded, board_names(tmp_path, a))
    for_b = for_board(recorded, board_names(tmp_path, b))
    assert [o.board for o in for_a] == ["Product A/v1", ""]
    assert [o.board for o in for_b] == [""]


def test_an_override_written_with_a_unique_bare_name_still_applies(tmp_path):
    pcb = _board(tmp_path, "hw/rev-a")
    assert for_board([_override("rev-a")], board_names(tmp_path, pcb))


class _Fails:
    id, stages, origin = "G", frozenset({"layout"}), "test"
    what = "a test stub"

    def run(self, ctx):
        from kforge.gates.base import Finding, finish

        return finish(self, ctx, [Finding(key="k", detail="d")], "one finding")


def test_a_new_override_is_recorded_under_the_boards_path(tmp_path, monkeypatch):
    from kforge import gates

    monkeypatch.setattr(gates, "all_gates", lambda: [_Fails()])
    pcb = _board(tmp_path, "Product A/v1")
    _board(tmp_path, "Product B/v1")
    args = ["gate", "--stage", "layout", "--repo", str(tmp_path), "--pcb", str(pcb)]
    assert main([*args, "--accept", "G=k", "--because", "why"]) == 0
    assert [o.board for o in load_overrides(tmp_path)] == ["Product A/v1"]
    # The other v1 is not covered by it.
    other = tmp_path / "Product B/v1/b.kicad_pcb"
    assert (
        main(
            ["gate", "--stage", "layout", "--repo", str(tmp_path), "--pcb", str(other)]
        )
        == 1
    )


def test_a_root_board_keeps_its_overrides_under_any_checkout_name(
    tmp_path, monkeypatch
):
    from kforge import gates

    monkeypatch.setattr(gates, "all_gates", lambda: [_Fails()])
    first = tmp_path / "blinky"
    _board(first, ".")
    args = ["gate", "--stage", "layout", "--repo"]
    assert main([*args, str(first), "--accept", "G=k", "--because", "why"]) == 0
    clone = tmp_path / "blinky-main"
    first.rename(clone)
    assert main([*args, str(clone)]) == 0


def test_an_override_naming_a_shared_folder_is_called_out(
    tmp_path, monkeypatch, capsys
):
    from kforge import gates

    monkeypatch.setattr(gates, "all_gates", lambda: [_Fails()])
    a = _board(tmp_path, "Product A/v1")
    _board(tmp_path, "Product B/v1")
    (tmp_path / "kforge.overrides.toml").write_text(
        '[[override]]\ngate = "G"\nkey = "k"\nboard = "v1"\n'
        'because = "old"\ndate = "2026-11-01"\n'
    )
    code = main(["gate", "--stage", "layout", "--repo", str(tmp_path), "--pcb", str(a)])
    out = capsys.readouterr().out
    assert code == 1
    assert "names board 'v1'" in out and "2 boards" in out


@pytest.mark.parametrize("folder", [".claude/worktrees/x/v1", "kicad-forge-src/v1"])
def test_a_copy_of_the_repo_does_not_make_a_name_shared(tmp_path, folder):
    pcb = _board(tmp_path, "hw/v1")
    _board(tmp_path, folder)
    assert board_names(tmp_path, pcb) == ("hw/v1", "v1")


def test_a_board_named_on_the_command_line_brings_its_own_schematic(tmp_path):
    """`kforge gate --pcb X` in a repo of several boards searched the whole
    repo for the schematic, found one for each board and refused. kforge
    next prints exactly that command."""
    from kforge.cli.discover import resolve

    a = _board(tmp_path, "Product A/v1")
    _board(tmp_path, "Product B/v1")
    assert resolve(tmp_path, None, a) == (a.with_suffix(".kicad_sch"), a)


def test_a_board_with_no_schematic_beside_it_has_none(tmp_path):
    from kforge.cli.discover import resolve

    a = _board(tmp_path, "Product A/v1")
    _board(tmp_path, "Product B/v1")
    a.with_suffix(".kicad_sch").unlink()
    assert resolve(tmp_path, None, a) == (None, a)
