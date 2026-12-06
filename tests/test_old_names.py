"""Names from while the command was `forge` still work, and say so.

A board repo set up before the rename has forge.toml, forge.facts/,
forge.overrides.toml, FORGE_* variables, forge:* mise tasks and forge:
markers. Each is still read, with one notice on stderr. None is ever
silently ignored: an ignored overrides file or facts folder would change
what the gates decide.
"""

import tomllib
from pathlib import Path

import pytest

from kforge import ForgeError, config
from kforge.config import CONFIG, FACTS_DIR, OVERRIDES, env, load_repo_toml, repo_path


@pytest.fixture(autouse=True)
def _fresh_notices(monkeypatch):
    monkeypatch.setattr(config, "_noticed", set())


def test_new_name_is_used_when_nothing_exists(tmp_path, capsys):
    assert repo_path(tmp_path, CONFIG) == tmp_path / "kforge.toml"
    assert capsys.readouterr().err == ""


def test_old_config_is_read_with_a_notice(tmp_path, capsys):
    (tmp_path / "forge.toml").write_text('[board]\nfab = "pcbway"\n')
    assert load_repo_toml(tmp_path, CONFIG) == {"board": {"fab": "pcbway"}}
    err = capsys.readouterr().err
    assert "forge.toml is now kforge.toml" in err
    assert "git mv forge.toml kforge.toml" in err


def test_the_notice_prints_once_per_run(tmp_path, capsys):
    (tmp_path / "forge.toml").write_text("")
    for _ in range(3):
        load_repo_toml(tmp_path, CONFIG)
    assert capsys.readouterr().err.count("forge.toml is now") == 1


def test_new_config_is_read_quietly(tmp_path, capsys):
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "nextpcb"\n')
    assert load_repo_toml(tmp_path, CONFIG) == {"board": {"fab": "nextpcb"}}
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("name", [CONFIG, OVERRIDES, FACTS_DIR])
def test_both_spellings_in_one_repo_are_refused(tmp_path, name):
    old = config.OLD_NAMES[name]
    for n in (name, old):
        if name == FACTS_DIR:
            (tmp_path / n).mkdir()
        else:
            (tmp_path / n).write_text("")
    with pytest.raises(ForgeError, match=f"both {name} and {old}"):
        repo_path(tmp_path, name)


def test_old_env_var_is_read_with_a_notice(monkeypatch, capsys):
    monkeypatch.delenv("KFORGE_JAVA", raising=False)
    monkeypatch.setenv("FORGE_JAVA", "/opt/java25/bin/java")
    assert env("JAVA") == "/opt/java25/bin/java"
    assert "FORGE_JAVA is now KFORGE_JAVA" in capsys.readouterr().err


def test_new_env_var_wins_quietly(monkeypatch, capsys):
    monkeypatch.setenv("KFORGE_JAVA", "/new/java")
    monkeypatch.setenv("FORGE_JAVA", "/old/java")
    assert env("JAVA") == "/new/java"
    assert capsys.readouterr().err == ""


def test_unset_env_var_is_none(monkeypatch):
    monkeypatch.delenv("KFORGE_JAVA", raising=False)
    monkeypatch.delenv("FORGE_JAVA", raising=False)
    assert env("JAVA") is None


def test_old_overrides_file_is_read_and_appended_to(tmp_path):
    from kforge.gates.overrides import load_overrides, record_override

    (tmp_path / "forge.overrides.toml").write_text(
        '[[override]]\ngate = "FAB-LAND"\nkey = "R7"\n'
        'because = "measured"\ndate = "2026-11-01"\n'
    )
    assert [o.key for o in load_overrides(tmp_path)] == ["R7"]
    record_override(tmp_path, "FAB-ROT", "U2", "checked in the preview")
    # One file holds every override; a second file would split the record.
    assert not (tmp_path / "kforge.overrides.toml").exists()
    assert [o.key for o in load_overrides(tmp_path)] == ["R7", "U2"]


def test_new_repo_gets_the_new_overrides_file(tmp_path):
    from kforge.gates.overrides import record_override

    record_override(tmp_path, "FAB-ROT", "U2", "checked in the preview")
    assert (tmp_path / "kforge.overrides.toml").is_file()


def test_old_facts_folder_is_the_overlay(tmp_path):
    from kforge.facts import fact_dest, overlay_root

    (tmp_path / "forge.facts").mkdir()
    assert overlay_root(tmp_path) == tmp_path / "forge.facts"
    dest, is_overlay = fact_dest("rotations", "C1.toml", tmp_path)
    assert is_overlay
    assert dest == tmp_path / "forge.facts" / "rotations" / "C1.toml"


def test_new_fact_in_a_repo_with_old_config_goes_to_the_new_folder(tmp_path):
    from kforge.facts import fact_dest

    (tmp_path / "forge.toml").write_text("")
    dest, is_overlay = fact_dest("rotations", "C1.toml", tmp_path)
    assert is_overlay
    assert dest == tmp_path / "kforge.facts" / "rotations" / "C1.toml"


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


def test_each_mise_task_keeps_its_old_name_as_an_alias(tmp_path):
    from kforge.harness.mise_stubs import block_text

    tasks = tomllib.loads(block_text(tmp_path))["tasks"]
    assert tasks["kforge:gate-fab"]["alias"] == "forge:gate-fab"
    assert tasks["kforge:doctor"]["alias"] == "forge:doctor"
    assert all(t["alias"] == name[1:] for name, t in tasks.items())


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
    from kforge.board import _has_forge_zones

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (zone (name "forge:plane:GND")))')
    assert _has_forge_zones(pcb)
    pcb.write_text('(kicad_pcb (zone (name "kforge:plane:GND")))')
    assert _has_forge_zones(pcb)
    pcb.write_text('(kicad_pcb (zone (name "GND")))')
    assert not _has_forge_zones(pcb)


def test_freerouting_jar_is_found_in_the_old_cache(tmp_path, monkeypatch):
    from kforge.board import freerouting_jar

    monkeypatch.delenv("KFORGE_FREEROUTING_JAR", raising=False)
    monkeypatch.delenv("FORGE_FREEROUTING_JAR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    jar = "freerouting-2.4.1.jar"
    assert freerouting_jar() == tmp_path / ".cache" / "kforge" / jar

    (tmp_path / ".cache" / "forge").mkdir(parents=True)
    (tmp_path / ".cache" / "forge" / jar).write_text("")
    assert freerouting_jar() == tmp_path / ".cache" / "forge" / jar

    (tmp_path / ".cache" / "kforge").mkdir()
    (tmp_path / ".cache" / "kforge" / jar).write_text("")
    assert freerouting_jar() == tmp_path / ".cache" / "kforge" / jar
