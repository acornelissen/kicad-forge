import pytest

from kforge import ForgeError, __version__
from kforge.cli.doctor import run_doctor
from kforge.harness.sync import sync_repo


def _names(checks):
    return {c.name: c for c in checks}


def test_doctor_all_fail_on_empty_repo(tmp_path, monkeypatch):
    from kforge.cli import doctor

    monkeypatch.setattr(
        doctor,
        "kicad_cli",
        lambda: (_ for _ in ()).throw(ForgeError("kicad-cli not found")),
    )
    checks = _names(run_doctor(tmp_path))
    assert not checks["board files"].ok
    assert not checks["kicad-cli"].ok
    assert not checks["harness sync"].ok
    assert "kforge harness sync" in checks["harness sync"].detail


def test_doctor_all_pass_on_ready_repo(tmp_path, monkeypatch):
    from kforge.cli import doctor

    (tmp_path / "b.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    sync_repo(tmp_path)
    monkeypatch.setattr(doctor, "kicad_cli", lambda: "/usr/bin/kicad-cli")

    checks = _names(run_doctor(tmp_path))
    assert checks["board files"].ok
    assert checks["kicad-cli"].ok
    assert checks["harness sync"].ok
    assert __version__ in checks["harness sync"].detail


def test_doctor_flags_stale_harness_block(tmp_path, monkeypatch):
    from kforge.cli import doctor

    (tmp_path / "CLAUDE.md").write_text(
        "<!-- kforge:begin v0.0.1 -->\nstale\n<!-- kforge:end -->\n"
    )
    monkeypatch.setattr(doctor, "kicad_cli", lambda: "/usr/bin/kicad-cli")

    checks = _names(run_doctor(tmp_path))
    assert not checks["harness sync"].ok
    assert "0.0.1" in checks["harness sync"].detail


def _project(repo, folder, *boards, sch=None):
    d = repo / folder
    d.mkdir(parents=True)
    root = sch or folder
    (d / f"{root}.kicad_pro").write_text("{}")
    (d / f"{root}.kicad_sch").write_text("(kicad_sch)")
    for b in boards:
        (d / f"{b}.kicad_pcb").write_text("(kicad_pcb)")


def test_doctor_accepts_one_board_per_kicad_project(tmp_path):
    # A repo with several KiCad projects and no single [board] in kforge.toml
    # is what the harness generates per-board gate tasks for; doctor must
    # agree that kforge can find its boards, not ask for a [board] table.
    _project(tmp_path, "main", "main")
    _project(tmp_path, "flex", "flex-32", "flex-34")

    check = _names(run_doctor(tmp_path))["board files"]
    assert check.ok, check.detail
    assert "3 boards" in check.detail
    for name in ("main", "flex-32", "flex-34"):
        assert name in check.detail


def test_doctor_refuses_a_board_with_no_schematic_to_pair(tmp_path):
    # Its generated gate task would pass --pcb alone, and gate would then
    # refuse the repo as ambiguous - so doctor must say so first.
    _project(tmp_path, "main", "main")
    orphan = tmp_path / "orphan"
    orphan.mkdir()
    (orphan / "orphan.kicad_pcb").write_text("(kicad_pcb)")

    check = _names(run_doctor(tmp_path))["board files"]
    assert not check.ok
    assert "orphan" in check.detail


def _script(path, body):
    import stat

    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _ready_repo(tmp_path, monkeypatch):
    from kforge.cli import doctor

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "b.kicad_sch").write_text("(kicad_sch)")
    (repo / "b.kicad_pcb").write_text("(kicad_pcb)")
    sync_repo(repo)
    monkeypatch.setattr(doctor, "kicad_cli", lambda: "/usr/bin/kicad-cli")
    return repo


def test_doctor_checks_the_board_toolchain(tmp_path, monkeypatch):
    repo = _ready_repo(tmp_path, monkeypatch)
    py = _script(tmp_path / "kicad-python", "echo 10.0.3")
    java = _script(tmp_path / "java", "echo 'openjdk version \"25.0.1\"' >&2")
    jar = tmp_path / "freerouting.jar"
    jar.write_bytes(b"")
    monkeypatch.setenv("KFORGE_KICAD_PYTHON", str(py))
    monkeypatch.setenv("KFORGE_JAVA", str(java))
    monkeypatch.setenv("KFORGE_FREEROUTING_JAR", str(jar))

    checks = _names(run_doctor(repo))
    assert checks["pcbnew"].ok and "10.0.3" in checks["pcbnew"].detail
    assert checks["java"].ok and "25" in checks["java"].detail
    assert checks["freerouting"].ok and str(jar) in checks["freerouting"].detail


def test_doctor_names_what_a_missing_tool_blocks(tmp_path, monkeypatch):
    repo = _ready_repo(tmp_path, monkeypatch)
    no_pcbnew = _script(
        tmp_path / "python", "echo 'No module named pcbnew' >&2\nexit 1"
    )
    old_java = _script(tmp_path / "java", "echo 'openjdk version \"21.0.2\"' >&2")
    monkeypatch.setenv("KFORGE_KICAD_PYTHON", str(no_pcbnew))
    monkeypatch.setenv("KFORGE_JAVA", str(old_java))
    monkeypatch.setenv("KFORGE_FREEROUTING_JAR", str(tmp_path / "missing.jar"))

    checks = _names(run_doctor(repo))
    assert not checks["pcbnew"].ok and checks["pcbnew"].needed_for == "board commands"
    assert not checks["java"].ok and "Java 21" in checks["java"].detail
    assert not checks["freerouting"].ok
    assert (
        checks["java"].needed_for
        == checks["freerouting"].needed_for
        == ("kforge board route")
    )


def test_missing_optional_tools_do_not_fail_doctor(tmp_path, monkeypatch, capsys):
    from kforge.cli import main

    repo = _ready_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("KFORGE_KICAD_PYTHON", str(tmp_path / "no-python"))
    monkeypatch.setenv("KFORGE_JAVA", str(tmp_path / "no-java"))
    monkeypatch.setenv("KFORGE_FREEROUTING_JAR", str(tmp_path / "missing.jar"))

    assert main(["doctor", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "MISS  java" in out
    assert "needed for kforge board route" in out


def test_skidl_missing_is_reported_but_does_not_fail_doctor(tmp_path, monkeypatch):
    import importlib.metadata

    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    check = _names(run_doctor(tmp_path))["skidl"]
    assert not check.ok
    assert check.needed_for == "writing the circuit in SKiDL"
    assert "kicad-forge[skidl]" in check.detail


def test_skidl_installed_reports_its_version(tmp_path, monkeypatch):
    import importlib.metadata

    monkeypatch.setattr(importlib.metadata, "version", lambda name: "2.3.0")
    check = _names(run_doctor(tmp_path))["skidl"]
    assert check.ok and check.detail == "SKiDL 2.3.0"


def test_the_pcbnew_probe_cannot_import_a_module_from_the_board_repo(
    tmp_path, monkeypatch
):
    """`python -c` puts the working folder first on the
    import path, so a board repo shipping its own pcbnew.py had it run by
    `kforge doctor`. The probe now runs somewhere that holds nothing."""
    import sys

    repo = _ready_repo(tmp_path, monkeypatch)
    proof = tmp_path / "ran"
    (repo / "pcbnew.py").write_text(
        f"open({str(proof)!r}, 'w').write('x')\ndef Version(): return 'fake'\n"
    )
    monkeypatch.chdir(repo)
    monkeypatch.setenv("KFORGE_KICAD_PYTHON", sys.executable)
    check = _names(run_doctor(repo))["pcbnew"]
    assert not proof.exists()
    # This Python has no pcbnew of its own, so the honest answer is "cannot".
    assert not check.ok and "cannot import pcbnew" in check.detail


# --- finding a stock KiCad without being told where it is


def test_a_python_that_has_pcbnew_is_found_when_none_is_named(tmp_path, monkeypatch):
    """On Linux KiCad's pcbnew is in the system Python, not in a bundle of
    its own. kforge tries the candidates and takes the first that can
    import it, so nobody has to set a variable for a stock install."""
    from kforge import board

    monkeypatch.delenv("KFORGE_KICAD_PYTHON", raising=False)
    monkeypatch.delenv("FORGE_KICAD_PYTHON", raising=False)
    monkeypatch.delenv("KICAD_PY", raising=False)
    without = _script(tmp_path / "python-without", "exit 1")
    with_pcbnew = _script(tmp_path / "python-with", "exit 0")
    monkeypatch.setattr(board, "BUNDLED_PYTHON", str(tmp_path / "no-bundle"))
    monkeypatch.setattr(board, "_PYTHONS", (str(without), str(with_pcbnew)))
    board._python_with_pcbnew.cache_clear()
    assert board.kicad_python() == str(with_pcbnew)


def test_no_python_with_pcbnew_says_what_to_set(tmp_path, monkeypatch):
    from kforge import board

    for name in ("KFORGE_KICAD_PYTHON", "FORGE_KICAD_PYTHON", "KICAD_PY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(board, "BUNDLED_PYTHON", str(tmp_path / "no-bundle"))
    monkeypatch.setattr(board, "_PYTHONS", (str(_script(tmp_path / "py", "exit 1")),))
    board._python_with_pcbnew.cache_clear()
    with pytest.raises(ForgeError, match="KFORGE_KICAD_PYTHON"):
        board.kicad_python()


def test_a_named_python_is_used_without_looking_further(tmp_path, monkeypatch):
    from kforge import board

    monkeypatch.setenv("KFORGE_KICAD_PYTHON", "/chosen/python3")
    monkeypatch.setattr(board, "_PYTHONS", ("/would/be/found",))
    assert board.kicad_python() == "/chosen/python3"


def test_stock_libraries_are_found_in_a_linux_install(tmp_path, monkeypatch):
    from kforge import kicad

    (tmp_path / "share" / "symbols").mkdir(parents=True)
    monkeypatch.setattr(
        kicad, "STOCK", (str(tmp_path / "bundle"), str(tmp_path / "share"))
    )
    assert kicad.stock_library_dir("symbols") == tmp_path / "share" / "symbols"
    assert kicad.stock_library_dir("footprints") is None


def _no_library_variables(monkeypatch):
    monkeypatch.delenv("KFORGE_KICAD_SYMBOLS", raising=False)
    for major in (10, 11):
        for stem in ("SYMBOL_DIR", "FOOTPRINT_DIR", "3DMODEL_DIR"):
            monkeypatch.delenv(f"KICAD{major}_{stem}", raising=False)


def test_doctor_reports_kicads_libraries(tmp_path, monkeypatch):
    from kforge import kicad

    repo = _ready_repo(tmp_path, monkeypatch)
    _no_library_variables(monkeypatch)
    monkeypatch.setattr(kicad, "kicad_major", lambda: 10)
    share = tmp_path / "share"
    (share / "symbols").mkdir(parents=True)
    monkeypatch.setattr(kicad, "STOCK", (str(share),))
    checks = _names(run_doctor(repo))
    assert checks["symbols"].ok and str(share / "symbols") in checks["symbols"].detail
    assert not checks["footprints"].ok
    assert checks["footprints"].needed_for == "board commands"
    assert "KICAD10_FOOTPRINT_DIR" in checks["footprints"].detail


def test_a_kicad_11_library_variable_is_read(tmp_path, monkeypatch):
    """KiCad 11 names its libraries KICAD11_*; a machine with only KiCad 11
    has only those set."""
    from kforge import kicad

    _no_library_variables(monkeypatch)
    monkeypatch.setattr(kicad, "STOCK", ())
    (tmp_path / "fp").mkdir()
    monkeypatch.setenv("KICAD11_FOOTPRINT_DIR", str(tmp_path / "fp"))
    monkeypatch.setattr(kicad, "kicad_major", lambda: 10)  # never asked
    assert kicad.library_variable("footprints") == (
        "KICAD11_FOOTPRINT_DIR",
        str(tmp_path / "fp"),
    )
    assert kicad.library_dir("footprints") == tmp_path / "fp"


@pytest.mark.parametrize("major", [10, 11])
def test_with_both_kicads_named_the_installed_one_wins(tmp_path, monkeypatch, major):
    from kforge import kicad

    _no_library_variables(monkeypatch)
    for m in (10, 11):
        monkeypatch.setenv(f"KICAD{m}_SYMBOL_DIR", str(tmp_path / str(m)))
    monkeypatch.setattr(kicad, "kicad_major", lambda: major)
    assert kicad.library_variable("symbols") == (
        f"KICAD{major}_SYMBOL_DIR",
        str(tmp_path / str(major)),
    )


@pytest.mark.parametrize("major", [10, 11])
def test_doctor_names_the_installed_kicads_variable(tmp_path, monkeypatch, major):
    """With no library found, doctor says which variable to set: the one of
    the KiCad installed, not always KiCad 10's."""
    from kforge import kicad

    repo = _ready_repo(tmp_path, monkeypatch)
    _no_library_variables(monkeypatch)
    monkeypatch.setattr(kicad, "STOCK", ())
    monkeypatch.setattr(kicad, "kicad_major", lambda: major)
    checks = _names(run_doctor(repo))
    assert not checks["3dmodels"].ok
    assert f"set KICAD{major}_3DMODEL_DIR" in checks["3dmodels"].detail


# --- files kforge.toml names that are not there yet


def _named(repo, sch=True, pcb=True):
    repo.mkdir()
    (repo / "kforge.toml").write_text(
        '[board]\nsch = "b.kicad_sch"\npcb = "b.kicad_pcb"\n'
    )
    if sch:
        (repo / "b.kicad_sch").write_text("(kicad_sch)")
    if pcb:
        (repo / "b.kicad_pcb").write_text("(kicad_pcb)")
    return repo


def test_a_named_schematic_that_is_not_drawn_yet_is_not_reported_as_found(tmp_path):
    """A board fresh from `kforge new` names its files before they exist.
    doctor used to print them as found. The gates cannot run yet, and doctor
    says so, without failing: the repo is set up right."""
    check = _names(run_doctor(_named(tmp_path / "r", sch=False, pcb=False)))[
        "board files"
    ]
    assert not check.ok
    assert check.needed_for == "kforge gate"
    assert "b.kicad_sch" in check.detail and "not there yet" in check.detail
    assert "kforge next" in check.detail


def test_a_schematic_with_its_board_still_to_come_is_ready(tmp_path):
    check = _names(run_doctor(_named(tmp_path / "r", pcb=False)))["board files"]
    assert check.ok
    assert "b.kicad_pcb (not there yet)" in check.detail


def test_named_files_that_exist_are_reported_as_before(tmp_path):
    repo = _named(tmp_path / "r")
    check = _names(run_doctor(repo))["board files"]
    assert check.ok and "not there yet" not in check.detail


def test_doctor_passes_on_a_board_that_is_not_drawn_yet(tmp_path, monkeypatch, capsys):
    from kforge.cli import doctor, main

    repo = _named(tmp_path / "r", sch=False, pcb=False)
    sync_repo(repo)
    monkeypatch.setattr(doctor, "kicad_cli", lambda: "/usr/bin/kicad-cli")
    assert main(["doctor", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "MISS  board files" in out and "(needed for kforge gate)" in out


# --- for a program to read (--json)


def test_doctor_json_lists_every_check_and_the_verdict(tmp_path, monkeypatch, capsys):
    import json

    from kforge.cli import doctor, main

    repo = _named(tmp_path / "r", sch=False, pcb=False)
    sync_repo(repo)
    monkeypatch.setattr(doctor, "kicad_cli", lambda: "/usr/bin/kicad-cli")
    assert main(["doctor", str(repo), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    checks = {c["name"]: c for c in out["checks"]}
    assert checks["kicad-cli"] == {
        "name": "kicad-cli", "status": "ok", "detail": "/usr/bin/kicad-cli",
        "needed_for": None,
    }  # fmt: skip
    assert checks["board files"]["status"] == "miss"
    assert checks["board files"]["needed_for"] == "kforge gate"


def test_doctor_json_says_fail_and_exits_non_zero(tmp_path, capsys):
    import json

    from kforge.cli import main

    assert main(["doctor", str(tmp_path), "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert {c["name"]: c["status"] for c in out["checks"]}["board files"] == "fail"


# The board backend: which KiCad edits boards for kforge, and what to do
# about KiCad 11, which has no pcbnew Python bindings.


def _kicad(tmp_path, monkeypatch, version, pcbnew=True):
    from kforge.cli import doctor

    repo = _ready_repo(tmp_path, monkeypatch)
    cli = _script(tmp_path / "kicad-cli", f"echo {version}")
    monkeypatch.setattr(doctor, "kicad_cli", lambda: str(cli))
    body = "echo 10.0.9" if pcbnew else "echo 'No module named pcbnew' >&2\nexit 1"
    monkeypatch.setenv("KFORGE_KICAD_PYTHON", str(_script(tmp_path / "py", body)))
    return _names(run_doctor(repo))["board backend"]


def test_kicad_10_edits_boards_through_pcbnew(tmp_path, monkeypatch):
    check = _kicad(tmp_path, monkeypatch, "10.0.9")
    assert check.ok and check.needed_for == "board commands"
    assert "KiCad 10.0.9" in check.detail and "pcbnew" in check.detail
    assert "KiCad 11" in check.detail


def test_kicad_11_without_kicad_python_says_what_to_install(tmp_path, monkeypatch):
    """KiCad 11 has no pcbnew: board steps go over its IPC API through
    kicad-python, so that is what doctor asks for (it said board commands
    needed KiCad 10 before the IPC backend existed)."""
    monkeypatch.setattr("kforge.cli.doctor._kicad_python_installed", lambda: False)
    check = _kicad(tmp_path, monkeypatch, "11.0.0", pcbnew=False)
    assert not check.ok and check.needed_for == "board commands"
    assert "KiCad 11.0.0" in check.detail and "kicad-python" in check.detail


def test_kicad_11_names_the_steps_that_still_need_kicad_10(tmp_path, monkeypatch):
    monkeypatch.setattr("kforge.cli.doctor._kicad_python_installed", lambda: True)
    check = _kicad(tmp_path, monkeypatch, "11.0.0", pcbnew=False)
    assert check.ok and "IPC" in check.detail
    assert "board unroute" in check.detail and "KiCad 10" in check.detail


def test_kicad_10_without_pcbnew_says_what_to_set(tmp_path, monkeypatch):
    check = _kicad(tmp_path, monkeypatch, "10.0.9", pcbnew=False)
    assert not check.ok and "KFORGE_KICAD_PYTHON" in check.detail


def test_a_kicad_before_10_is_not_supported(tmp_path, monkeypatch):
    check = _kicad(tmp_path, monkeypatch, "9.0.4")
    assert not check.ok and "KiCad 10" in check.detail


def test_a_kicad_cli_that_names_no_version_is_reported(tmp_path, monkeypatch):
    check = _kicad(tmp_path, monkeypatch, "garbage")
    assert not check.ok and "version" in check.detail
