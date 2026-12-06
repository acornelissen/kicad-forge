from kforge import __version__
from kforge.harness.mise_stubs import installed_block_version, sync_repo


def test_sync_creates_and_is_idempotent(tmp_path):
    assert sync_repo(tmp_path) == "created"
    text = (tmp_path / "mise.toml").read_text()
    assert f"# kforge:begin v{__version__}" in text
    assert sync_repo(tmp_path) == "unchanged"


def test_stub_task_names_are_forge_namespaced_not_kicad(tmp_path):
    # ICARUS and IDEN45 both already use kicad:* for their own
    # board-specific automation (kicad:doctor means something else there)
    # - kforge:* guarantees no collision.
    sync_repo(tmp_path)
    text = (tmp_path / "mise.toml").read_text()
    assert '[tasks."kforge:gate-fab"]' in text
    assert '[tasks."kicad:' not in text


def test_stub_tasks_call_the_real_forge_cli(tmp_path):
    sync_repo(tmp_path)
    text = (tmp_path / "mise.toml").read_text()
    assert 'run = "kforge gate --stage sch"' in text
    assert 'run = "kforge gate --stage layout"' in text
    assert 'run = "kforge gate --stage fab"' in text
    assert 'run = "kforge doctor"' in text
    assert 'run = "kforge harness sync"' in text


def test_sync_preserves_hand_written_tasks(tmp_path):
    (tmp_path / "mise.toml").write_text(
        '[tasks."kicad:doctor"]\ndescription = "board-specific"\nrun = "true"\n'
    )
    sync_repo(tmp_path)
    text = (tmp_path / "mise.toml").read_text()
    assert '[tasks."kicad:doctor"]' in text
    assert "board-specific" in text
    assert '[tasks."kforge:gate-fab"]' in text


def test_sync_replaces_stale_block_not_hand_written_content(tmp_path):
    (tmp_path / "mise.toml").write_text(
        '[tasks."kicad:doctor"]\nrun = "true"\n\n'
        "# kforge:begin v0.0.1\n"
        '[tasks."kforge:gate-fab"]\nrun = "old stale command"\n'
        "# kforge:end\n"
    )
    assert sync_repo(tmp_path) == "updated"
    text = (tmp_path / "mise.toml").read_text()
    assert '[tasks."kicad:doctor"]' in text
    assert "old stale command" not in text
    assert f"kforge:begin v{__version__}" in text


def test_installed_block_version_none_without_mise_toml(tmp_path):
    assert installed_block_version(tmp_path) is None


def test_installed_block_version_reports_stale(tmp_path):
    (tmp_path / "mise.toml").write_text("# kforge:begin v0.0.1\nx\n# kforge:end\n")
    assert installed_block_version(tmp_path) == "0.0.1"


def _touch(repo, *paths):
    for p in paths:
        f = repo / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("")


PINNED = """[project]
name = "board"
dependencies = ["kicad-forge"]

[tool.uv.sources]
kicad-forge = { git = "https://example.invalid/kicad-forge.git", rev = "abc1234" }
"""


def test_a_repo_that_pins_forge_runs_the_pinned_one(tmp_path):
    """Bare `kforge` resolves to whatever is first on PATH, not the SHA the
    repo pins, so a gate could run a different kforge than CI does."""
    (tmp_path / "pyproject.toml").write_text(PINNED)
    sync_repo(tmp_path)
    text = (tmp_path / "mise.toml").read_text()
    assert 'run = "uv run kforge gate --stage fab"' in text
    assert 'run = "kforge gate' not in text


def test_a_repo_of_several_boards_gets_a_task_per_board(tmp_path):
    """With three boards in one repo, a gate at the repo root cannot tell
    which to check. Each board gets its own task, with its own paths; a
    board folder of several lengths shares the folder's root schematic."""
    import tomllib

    _touch(
        tmp_path,
        "hw/main/main.kicad_pro", "hw/main/main.kicad_sch", "hw/main/power.kicad_sch",
        "hw/main/main.kicad_pcb",
        "hw/flex/flex.kicad_pro", "hw/flex/flex.kicad_sch",
        "hw/flex/flex-32.kicad_pro", "hw/flex/flex-32.kicad_pcb",
        "hw/flex/flex-34.kicad_pro", "hw/flex/flex-34.kicad_pcb",
    )  # fmt: skip
    sync_repo(tmp_path)
    tasks = tomllib.loads((tmp_path / "mise.toml").read_text())["tasks"]
    assert tasks["kforge:gate-fab:main"]["run"] == (
        "kforge gate --stage fab --sch hw/main/main.kicad_sch --pcb hw/main/main.kicad_pcb"
    )
    assert tasks["kforge:gate-fab:flex-34"]["run"] == (
        "kforge gate --stage fab --sch hw/flex/flex.kicad_sch --pcb hw/flex/flex-34.kicad_pcb"
    )
    assert tasks["kforge:gate-fab"]["run"] == [
        tasks[f"kforge:gate-fab:{b}"]["run"] for b in ("flex-32", "flex-34", "main")
    ]
    assert "kforge:gate-sch:main" in tasks and "kforge:gate-layout:flex-32" in tasks


def _gate_runs(repo, stage="sch"):
    """The per-board run commands of one stage, as mise.toml holds them."""
    import tomllib

    tasks = tomllib.loads((repo / "mise.toml").read_text())["tasks"]
    return tasks, tasks[f"kforge:gate-{stage}"]["run"]


def test_a_board_path_with_a_space_stays_one_argument(tmp_path):
    """A board repo is third-party data. Its file names go into a command a
    shell runs, so each must reach kforge as exactly one argument."""
    import shlex

    _touch(tmp_path, "a/My Board.kicad_pcb", "a/My Board.kicad_sch", "b/b.kicad_pcb")
    sync_repo(tmp_path)
    _, runs = _gate_runs(tmp_path)
    argv = shlex.split(runs[0])
    assert argv[argv.index("--pcb") + 1] == "a/My Board.kicad_pcb"
    assert argv[argv.index("--sch") + 1] == "a/My Board.kicad_sch"


def test_a_board_name_cannot_run_a_command(tmp_path):
    """`x$(touch pwned).kicad_pcb` ran `touch pwned` when the task ran."""
    import subprocess

    _touch(tmp_path, "a/x$(touch pwned).kicad_pcb", "a/y`touch pwned`.kicad_pcb")
    _touch(tmp_path, "a/z;touch pwned;.kicad_pcb", "b/b.kicad_pcb")
    sync_repo(tmp_path)
    _, runs = _gate_runs(tmp_path)
    assert len(runs) == 4
    for run in runs:
        # The same command with a harmless program in kforge's place.
        subprocess.run(
            ["sh", "-c", run.replace("kforge", "true", 1)], cwd=tmp_path, check=False
        )
    assert not (tmp_path / "pwned").exists()


def test_a_board_name_cannot_break_out_of_the_toml(tmp_path):
    _touch(tmp_path, 'a/q"\n[env]\nX = "1.kicad_pcb', "b/b.kicad_pcb")
    sync_repo(tmp_path)
    import tomllib

    doc = tomllib.loads((tmp_path / "mise.toml").read_text())
    assert set(doc) == {"tasks"}
    for name in doc["tasks"]:
        assert all(c.isalnum() or c in ":._-" for c in name), name


def test_boards_whose_names_clean_to_the_same_task_stay_apart(tmp_path):
    _touch(tmp_path, "a/my board.kicad_pcb", "b/my_board.kicad_pcb")
    sync_repo(tmp_path)
    tasks, runs = _gate_runs(tmp_path)
    assert len(runs) == 2 and runs[0] != runs[1]
    assert {"kforge:gate-sch:my_board", "kforge:gate-sch:my_board-2"} <= set(tasks)


def test_a_path_mise_would_read_as_a_template_is_refused(tmp_path):
    """mise renders {{ }} in a task's command before the shell sees it, even
    inside quotes, and its templates can run programs."""
    import pytest

    from kforge import ForgeError

    _touch(tmp_path, "a/{{exec(command='id')}}.kicad_pcb", "b/b.kicad_pcb")
    with pytest.raises(ForgeError, match="template"):
        sync_repo(tmp_path)
    assert not (tmp_path / "mise.toml").exists()
