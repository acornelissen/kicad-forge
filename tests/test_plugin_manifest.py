"""The Claude Code plugin ships the skill from the repo root. Its manifest
version has to move with the package, or a plugin update would describe
a kforge it doesn't match."""

import json
from pathlib import Path

from kforge import __version__

ROOT = Path(__file__).resolve().parent.parent


def test_plugin_version_matches_the_package():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    assert plugin["version"] == __version__


def test_marketplace_lists_the_root_plugin_and_its_skill_exists():
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    (entry,) = market["plugins"]
    assert entry["name"] == plugin["name"]
    assert entry["source"] == "./"
    assert (ROOT / "skills" / plugin["name"] / "SKILL.md").is_file()


def test_package_version_matches_pyproject():
    # The release workflow checks the tag against pyproject.toml, and
    # kforge --version prints __version__; they must be the same number.
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["version"] == __version__
