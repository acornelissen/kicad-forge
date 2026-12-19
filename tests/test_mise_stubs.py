import pytest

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


# --- lines inside the block that kforge did not write -----------------------
#
# The block between the markers is regenerated whole. ICARUS's held one task
# someone had edited by hand: forge:gate-fab, with a comment and an
# --export-cmd that hands FAB-LAYERS the layer set. A sync replaced it and
# said nothing, and that board's FAB-LAYERS would have gone back to n/a.

HAND_EDITED = """\
[tasks."kicad:doctor"]
run = "true"

# forge:begin v0.1.0

[tasks."forge:gate-sch"]
description = "Run forge's schematic-stage gates"
run = "forge gate --stage sch"

[tasks."forge:gate-fab"]
description = "Run forge's fab-stage gates"
# FAB-LAYERS scans task files for the export command, line by line.
# Hand it the command explicitly.
run = 'forge gate --stage fab --export-cmd "kicad-cli pcb export gerbers --layers $L" "$@"'

[tasks."forge:doctor"]
description = "Check this repo is ready for forge"
run = "forge doctor"
# forge:end
"""


def _sync_said(tmp_path, capsys, text):
    (tmp_path / "mise.toml").write_text(text)
    status = sync_repo(tmp_path)
    return status, capsys.readouterr().out


def test_sync_says_which_hand_written_lines_it_replaced(tmp_path, capsys):
    status, said = _sync_said(tmp_path, capsys, HAND_EDITED)
    assert status == "updated"
    assert "export-cmd" not in (tmp_path / "mise.toml").read_text()  # still replaced
    lines = said.splitlines()
    assert lines[0] == (
        "harness: mise.toml's kforge block held lines kforge did not write; "
        "the sync replaced them:"
    )
    assert (
        "harness:   forge:gate-fab: run = forge gate --stage fab --export-cmd "
        '"kicad-cli pcb export gerbers --layers $L" "$@"'
    ) in lines
    assert (
        "harness:   2 comment line(s), the first: # FAB-LAYERS scans task files "
        "for the export command, line by line."
    ) in lines
    assert lines[-1] == (
        "harness: a task of your own belongs outside the kforge:begin and "
        "kforge:end markers, where a sync leaves it alone"
    )
    # The tasks kforge did write are not named.
    assert not any("forge:gate-sch" in line or "forge:doctor" in line for line in lines)


def test_sync_is_silent_about_a_block_an_older_kforge_wrote(tmp_path, capsys):
    """Every shape a kforge has generated: bare and pinned, one board and
    several, with and without an alias."""
    old = (
        "# kforge:begin v0.1.0\n"
        '[tasks."kforge:gate-sch:main"]\n'
        'description = "Run kforge\'s schematic-stage gates on main"\n'
        'alias = "forge:gate-sch:main"\n'
        'run = "uv run kforge gate --stage sch --sch hw/main.kicad_sch --pcb hw/main.kicad_pcb"\n\n'
        '[tasks."kforge:gate-sch"]\n'
        'run = ["uv run kforge gate --stage sch --sch hw/main.kicad_sch --pcb hw/main.kicad_pcb", '
        "\"kforge gate --stage sch --pcb 'hw/my board (rev 2).kicad_pcb'\"]\n\n"
        '[tasks."forge:gate-layout"]\n'
        'run = "forge gate --stage layout"\n\n'
        '[tasks."kforge:harness-sync"]\n'
        'run = "kforge harness sync"\n'
        "# kforge:end\n"
    )
    status, said = _sync_said(tmp_path, capsys, old)
    assert (status, said) == ("updated", "")


# kforge 0.1.0 wrote a path with a space in it unquoted. Moving IDEN45 to
# 0.2.1 listed every task of its old block as hand-written, 40 lines of it.
SPACED = (
    "# forge:begin v0.1.0\n"
    '[tasks."forge:gate-fab:LED Sourcev3"]\n'
    'run = "kforge gate --stage fab --sch KiCAD files/L45 LED/v3/LED Sourcev3.kicad_sch '
    '--pcb KiCAD files/L45 LED/v3/LED Sourcev3.kicad_pcb"\n'
    "# forge:end\n"
)


def test_sync_is_silent_about_an_old_block_with_a_space_in_a_path(tmp_path, capsys):
    status, said = _sync_said(tmp_path, capsys, SPACED)
    assert (status, said) == ("updated", "")


@pytest.mark.parametrize(
    "added",
    [
        "; echo done",
        "&& make fab",
        "| tee KiCAD files/log.kicad_pcb",
        "extra.txt",
        "$(make fab) x.kicad_pcb",
    ],
)
def test_a_command_added_after_a_spaced_path_is_still_named(tmp_path, capsys, added):
    text = SPACED.replace('LED Sourcev3.kicad_pcb"', f'LED Sourcev3.kicad_pcb {added}"')
    assert added in text
    status, said = _sync_said(tmp_path, capsys, text)
    assert status == "updated"
    assert "forge:gate-fab:LED Sourcev3: run = " in said


def test_sync_names_a_task_with_a_setting_kforge_never_writes(tmp_path, capsys):
    old = (
        "# kforge:begin v0.1.0\n"
        '[tasks."kforge:gate-fab"]\n'
        'run = "kforge gate --stage fab"\n'
        'depends = ["fab:plot"]\n'
        "# kforge:end\n"
    )
    _, said = _sync_said(tmp_path, capsys, old)
    assert 'harness:   kforge:gate-fab: depends = ["fab:plot"]' in said.splitlines()


def test_sync_says_so_when_it_cannot_read_the_block_it_replaces(tmp_path, capsys):
    old = "# kforge:begin v0.1.0\n[tasks.broken\n# kforge:end\n"
    status, said = _sync_said(tmp_path, capsys, old)
    assert status == "updated"
    assert "could not be read as TOML" in said


def test_a_sync_that_changes_nothing_says_nothing(tmp_path, capsys):
    sync_repo(tmp_path)
    capsys.readouterr()
    assert sync_repo(tmp_path) == "unchanged"
    assert capsys.readouterr().out == ""


def test_what_sync_echoes_cannot_drive_the_terminal(tmp_path, capsys):
    """The replaced lines are a board repo's text, printed for a person to
    read. An escape sequence in one is shown, not sent."""
    old = (
        "# kforge:begin v0.1.0\n"
        '[tasks."kforge:gate-fab"]\n'
        'run = "kforge gate --stage fab; printf \\u001b[2Jgone"\n'
        "# kforge:end\n"
    )
    _, said = _sync_said(tmp_path, capsys, old)
    assert "\x1b" not in said
    assert "\\x1b[2Jgone" in said


def test_a_board_task_takes_the_schematic_the_config_pairs_it_with(tmp_path):
    """kforge.toml names a board's schematic in another folder. The task
    looked for one beside the board, found none, and gated the board as if
    it had no schematic."""
    import tomllib

    _touch(
        tmp_path,
        "schematic/main.kicad_sch", "layout/main.kicad_pcb",
        "flex/flex.kicad_sch", "flex/flex.kicad_pcb",
    )  # fmt: skip
    (tmp_path / "kforge.toml").write_text(
        '[board]\nsch = "schematic/main.kicad_sch"\npcb = "layout/main.kicad_pcb"\n'
    )
    sync_repo(tmp_path)
    tasks = tomllib.loads((tmp_path / "mise.toml").read_text())["tasks"]
    assert tasks["kforge:gate-fab:main"]["run"] == (
        "kforge gate --stage fab --sch schematic/main.kicad_sch"
        " --pcb layout/main.kicad_pcb"
    )
    assert tasks["kforge:gate-fab:flex"]["run"] == (
        "kforge gate --stage fab --sch flex/flex.kicad_sch --pcb flex/flex.kicad_pcb"
    )


def test_a_configured_schematic_not_drawn_yet_stays_in_the_task(tmp_path):
    """Dropping it would gate the board as one with no schematic; passing
    it has the gate refuse until it is drawn."""
    import tomllib

    _touch(tmp_path, "layout/main.kicad_pcb", "flex/flex.kicad_pcb")
    (tmp_path / "kforge.toml").write_text(
        '[board]\nsch = "schematic/main.kicad_sch"\npcb = "layout/main.kicad_pcb"\n'
    )
    sync_repo(tmp_path)
    tasks = tomllib.loads((tmp_path / "mise.toml").read_text())["tasks"]
    assert tasks["kforge:gate-fab:main"]["run"] == (
        "kforge gate --stage fab --sch schematic/main.kicad_sch"
        " --pcb layout/main.kicad_pcb"
    )
