"""board route checks Java before anything else: Freerouting 2.4.1 is built
for Java 25, and an older Java fails deep inside the run with an
UnsupportedClassVersionError (MRBP v3, 2026-10-15)."""

import stat

import pytest

from kforge import ForgeError
from kforge.board import java_major, route


def _fake_java(tmp_path, version_line):
    exe = tmp_path / "java"
    exe.write_text(f"#!/bin/sh\necho '{version_line}' >&2\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


@pytest.mark.parametrize(
    "line, major",
    [
        ('openjdk version "25.0.1" 2025-10-21 LTS', 25),
        ('openjdk version "21.0.2" 2024-01-16', 21),
        ('java version "1.8.0_392"', 8),
        ('openjdk version "26-ea" 2026-03-17', 26),
    ],
)
def test_java_major_reads_the_version_line(tmp_path, line, major):
    assert java_major(str(_fake_java(tmp_path, line))) == major


def test_java_major_is_none_when_java_does_not_run(tmp_path):
    assert java_major(str(tmp_path / "no-such-java")) is None


def test_route_refuses_old_java_before_touching_the_board(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "KFORGE_JAVA", str(_fake_java(tmp_path, 'openjdk version "21.0.2"'))
    )
    jar = tmp_path / "freerouting.jar"
    jar.write_bytes(b"")
    # No board file exists: reaching pcbnew would fail differently, so the
    # Java message proves the check runs first.
    with pytest.raises(ForgeError, match=r"Java 21.*Java 25"):
        route(tmp_path / "board.kicad_pcb", jar=jar)


def test_route_names_forge_java_when_java_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("KFORGE_JAVA", str(tmp_path / "no-such-java"))
    jar = tmp_path / "freerouting.jar"
    jar.write_bytes(b"")
    with pytest.raises(ForgeError, match="KFORGE_JAVA"):
        route(tmp_path / "board.kicad_pcb", jar=jar)
