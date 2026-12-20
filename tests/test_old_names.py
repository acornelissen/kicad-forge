"""What is left of the names from while the command was `forge`.

The `forge` command, forge.toml, forge.facts/, forge.overrides.toml, FORGE_*
variables and the forge:* task aliases are gone. Two things remain:

- A repo that still has a file under its old name is refused, with the
  command that renames it. Passing over a file of overrides or facts in
  silence would change what the gates decide.
- Markers inside files kforge once wrote are still read: zones named
  forge: in a board, sheets drawn by forge, and forge: blocks in CLAUDE.md
  and mise.toml. Those files are a board repo's own, and nobody should
  have to rewrite a board for a name.
"""

import tomllib
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.config import CONFIG, FACTS_DIR, OVERRIDES, env, load_repo_toml, repo_path


def test_new_name_is_used_when_nothing_exists(tmp_path):
    assert repo_path(tmp_path, CONFIG) == tmp_path / "kforge.toml"


@pytest.mark.parametrize(
    "name, old", [(CONFIG, "forge.toml"), (OVERRIDES, "forge.overrides.toml")]
)
def test_a_file_under_its_old_name_is_refused_with_the_fix(tmp_path, name, old):
    (tmp_path / old).write_text('[board]\nfab = "jlcpcb"\n')
    with pytest.raises(ForgeError, match=f"git mv {old} {name}"):
        repo_path(tmp_path, name)
    with pytest.raises(ForgeError, match="no longer read"):
        load_repo_toml(tmp_path, name)


def test_a_facts_folder_under_its_old_name_is_refused_too(tmp_path):
    (tmp_path / "forge.facts").mkdir()
    with pytest.raises(ForgeError, match="git mv forge.facts kforge.facts"):
        repo_path(tmp_path, FACTS_DIR)


@pytest.mark.parametrize("name", [CONFIG, OVERRIDES, FACTS_DIR])
def test_both_spellings_in_one_repo_are_refused(tmp_path, name):
    old = {
        CONFIG: "forge.toml",
        OVERRIDES: "forge.overrides.toml",
        FACTS_DIR: "forge.facts",
    }[name]
    for n in (name, old):
        if n.endswith(".toml"):
            (tmp_path / n).write_text("")
        else:
            (tmp_path / n).mkdir()
    with pytest.raises(ForgeError, match="has both"):
        repo_path(tmp_path, name)


def test_a_gate_run_in_a_repo_with_an_old_config_stops_with_one_line(tmp_path, capsys):
    from kforge.cli import main

    (tmp_path / "forge.toml").write_text('[board]\nfab = "jlcpcb"\n')
    assert main(["gate", "--stage", "sch", "--repo", str(tmp_path)]) == 2
    assert "git mv forge.toml kforge.toml" in capsys.readouterr().err


def test_only_the_new_variable_is_read(monkeypatch):
    monkeypatch.setenv("FORGE_JAVA", "/old/java")
    monkeypatch.delenv("KFORGE_JAVA", raising=False)
    assert env("JAVA") is None
    monkeypatch.setenv("KFORGE_JAVA", "/opt/java25/bin/java")
    assert env("JAVA") == "/opt/java25/bin/java"


def test_the_freerouting_jar_is_looked_for_in_kforges_own_cache(tmp_path, monkeypatch):
    from kforge.board import freerouting_jar

    monkeypatch.delenv("KFORGE_FREEROUTING_JAR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".cache" / "forge").mkdir(parents=True)
    (tmp_path / ".cache" / "forge" / "freerouting-2.4.1.jar").write_text("")
    assert freerouting_jar() == tmp_path / ".cache" / "kforge" / "freerouting-2.4.1.jar"


def test_a_mise_task_has_no_alias_under_the_old_name(tmp_path):
    from kforge.harness.mise_stubs import block_text

    tasks = tomllib.loads(block_text(tmp_path))["tasks"]
    assert tasks and all("alias" not in t for t in tasks.values())


# --- markers inside files kforge once wrote are still read


def test_sync_replaces_a_block_written_under_the_old_markers(tmp_path):
    from kforge.harness.sync import sync_repo

    (tmp_path / "CLAUDE.md").write_text(
        "# Board\n\n<!-- forge:begin v0.0.1 -->\nold rules\n<!-- forge:end -->\n\nMine.\n"
    )
    (tmp_path / "mise.toml").write_text(
        '[tools]\npython = "3.13"\n\n# forge:begin v0.0.1\n'
        '[tasks."forge:gate-fab"]\nrun = "forge gate --stage fab"\n# forge:end\n'
    )
    assert sync_repo(tmp_path) == "updated"

    md = (tmp_path / "CLAUDE.md").read_text()
    assert "forge:begin v0.0.1" not in md and "old rules" not in md
    assert md.count("kforge:begin") == 1 and md.count("kforge:end") == 1
    assert md.startswith("# Board\n") and md.rstrip().endswith("Mine.")

    mise = (tmp_path / "mise.toml").read_text()
    assert "forge gate --stage fab" not in mise.replace("kforge gate", "")
    assert mise.count("kforge:begin") == 1 and mise.count("kforge:end") == 1
    assert tomllib.loads(mise)["tools"] == {"python": "3.13"}


def test_render_may_replace_a_sheet_drawn_under_the_old_name(tmp_path):
    from kforge.sch.render import _refuse_to_clobber

    old = tmp_path / "old.kicad_sch"
    old.write_text('(kicad_sch (version 20260306) (generator "forge"))')
    _refuse_to_clobber(old)

    by_hand = tmp_path / "hand.kicad_sch"
    by_hand.write_text('(kicad_sch (version 20260306) (generator "eeschema"))')
    with pytest.raises(ForgeError, match="not drawn by kforge"):
        _refuse_to_clobber(by_hand)


def test_zones_named_under_the_old_prefix_are_still_ours(tmp_path):
    from kforge.board.sync_plan import read_board

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (zone (name "forge:plane:GND")))')
    assert read_board(pcb).zones
    pcb.write_text('(kicad_pcb (zone (name "kforge:plane:GND")))')
    assert read_board(pcb).zones
    pcb.write_text('(kicad_pcb (zone (name "GND")))')
    assert not read_board(pcb).zones
