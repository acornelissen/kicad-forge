from pathlib import Path

import pytest

from kforge import ForgeError, __version__
from kforge.gates.base import Context
from kforge.gates.harness_sync import HarnessSync
from kforge.harness.sync import OLD_HOOKIFY_RULES, block_text, sync_repo


def test_block_text_is_packaged():
    assert "Severity is a lie" in block_text()


def test_sync_creates_and_is_idempotent(tmp_path):
    assert sync_repo(tmp_path) == "created"
    md = (tmp_path / "CLAUDE.md").read_text()
    assert f"<!-- kforge:begin v{__version__} -->" in md
    assert sync_repo(tmp_path) == "unchanged"


def test_sync_preserves_board_prose(tmp_path):
    (tmp_path / "CLAUDE.md").write_text(
        "## Board-specific notes\nthe coupon asks about 0201 yield\n\n"
        "<!-- kforge:begin v0.0.1 -->\nold stale rules\n<!-- kforge:end -->\n"
        "\n## More notes below\nkept too\n"
    )
    assert sync_repo(tmp_path) == "updated"
    md = (tmp_path / "CLAUDE.md").read_text()
    assert "the coupon asks about 0201 yield" in md
    assert "kept too" in md
    assert "old stale rules" not in md
    assert f"kforge:begin v{__version__}" in md


def test_sync_removes_old_hookify_rules_and_nothing_else(tmp_path):
    """The plugin's hook replaced the hookify rules sync used to write, so
    sync deletes its own old copies. Other files in .claude are the repo's."""
    claude = tmp_path / ".claude"
    claude.mkdir()
    for name in OLD_HOOKIFY_RULES:
        (claude / name).write_text("old rule")
    (claude / "hookify.my-own-rule.local.md").write_text("mine")
    (claude / "settings.json").write_text("{}")
    sync_repo(tmp_path)
    assert sorted(p.name for p in claude.iterdir()) == [
        "hookify.my-own-rule.local.md",
        "settings.json",
    ]


def test_gate_does_not_apply_to_a_repo_with_no_block(tmp_path):
    """The block is for repos that work with an agent. One that never ran
    kforge harness sync has nothing to keep in step, and used to have every
    fab run fail on 'no kforge block in CLAUDE.md'."""
    for claude_md in (None, "# Our board\n\nNo generated block here.\n"):
        if claude_md is not None:
            (tmp_path / "CLAUDE.md").write_text(claude_md)
        r = HarnessSync().run(Context(repo=tmp_path))
        assert r.status == "na" and not r.findings
        assert "kforge harness sync" in r.evidence


@pytest.mark.parametrize("version", ["0.2.0rc1", "0.2.0.dev3", "1.0.0a1", "0.1.1"])
def test_the_block_of_a_pre_release_is_found(tmp_path, monkeypatch, version):
    """The marker's version was read as digits and dots only, so right
    after a sync with a release candidate the gate saw no block at all."""
    from kforge.harness import mise_stubs, sync

    monkeypatch.setattr(sync, "__version__", version)
    monkeypatch.setattr(mise_stubs, "__version__", version)
    sync_repo(tmp_path)
    assert sync.installed_block_version(tmp_path) == version
    assert mise_stubs.installed_block_version(tmp_path) == version
    # and a second sync replaces the block where it stands
    sync_repo(tmp_path)
    assert (tmp_path / "CLAUDE.md").read_text().count("kforge:begin") == 1


def test_gate_fails_on_stale_block(tmp_path):
    (tmp_path / "CLAUDE.md").write_text(
        "<!-- kforge:begin v0.0.1 -->\nx\n<!-- kforge:end -->\n"
    )
    r = HarnessSync().run(Context(repo=tmp_path))
    assert r.status == "fail"
    assert "0.0.1" in r.findings[0].detail


def test_gate_passes_after_sync(tmp_path):
    sync_repo(tmp_path)
    assert HarnessSync().run(Context(repo=tmp_path)).status == "pass"


def test_sync_writes_nothing_outside_the_repo(tmp_path, monkeypatch):
    """The skill comes from the plugin now, so sync no longer links it into
    ~/.claude/skills. SECURITY.md promises sync writes only inside the repo."""
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    sync_repo(repo)
    assert list(fake_home.iterdir()) == []


@pytest.mark.parametrize("name", ["CLAUDE.md", "mise.toml"])
@pytest.mark.parametrize("target_exists", [True, False])
def test_sync_refuses_a_link_that_leaves_the_repo(tmp_path, name, target_exists):
    """A board repo is third-party data. A CLAUDE.md or mise.toml that is a
    link to a file elsewhere would have sync write kforge's block there."""
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()
    target = outside / name
    if target_exists:
        target.write_text("mine\n")
    (repo / name).symlink_to(target)
    with pytest.raises(ForgeError, match="outside"):
        sync_repo(repo)
    assert target.read_text() == "mine\n" if target_exists else not target.exists()


def test_sync_follows_a_link_that_stays_in_the_repo(tmp_path):
    """CLAUDE.md as a link to the repo's own AGENTS.md is a common setup."""
    (tmp_path / "AGENTS.md").write_text("# Rules\n")
    (tmp_path / "CLAUDE.md").symlink_to("AGENTS.md")
    assert sync_repo(tmp_path) == "updated"
    assert "kforge:begin" in (tmp_path / "AGENTS.md").read_text()
    assert (tmp_path / "CLAUDE.md").is_symlink()
