"""Which of a board's 3D models are on this machine: said by board sync,
checked by board step before it exports. Not a gate: KiCad's own Docker
image has no 3D library, and a model is not part of a fab package."""

import pytest

from kforge import ForgeError
from kforge.board.models import check_model_files
from kforge.model.from_pcb import load_pcb

HEAD = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'


def _fp(ref, *models, attr=""):
    entries = "".join(f'(model "{m}" (offset (xyz 0 0 0)))' for m in models)
    return (
        f'(footprint "Resistor_SMD:R_0603" (layer "F.Cu") {attr} (at 1 1 0)'
        f' (property "Reference" "{ref}") (property "Value" "10k")'
        f' (pad "1" smd rect (at 0 0) (size 1 1)) {entries})\n'
    )


def _board(tmp_path, *footprints):
    board = tmp_path / "b.kicad_pcb"
    board.write_text(HEAD + "".join(footprints) + ")")
    return board


def _check(tmp_path, *footprints):
    board = _board(tmp_path, *footprints)
    return check_model_files(load_pcb(board), board.parent)


@pytest.fixture(autouse=True)
def kicad_settings(tmp_path, monkeypatch):
    """KiCad's settings folder, empty unless a test writes to it, so the
    machine's own settings never decide a test."""
    folder = tmp_path / "kicad-settings"
    folder.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(folder))
    return folder


def _kicad_vars(settings, version, **values):
    import json

    (settings / version).mkdir(parents=True, exist_ok=True)
    (settings / version / "kicad_common.json").write_text(
        json.dumps({"environment": {"vars": values}})
    )


@pytest.fixture
def models(tmp_path, monkeypatch):
    """A stand-in 3D model folder, named the way KiCad 10 names it."""
    folder = tmp_path / "3dmodels"
    folder.mkdir()
    monkeypatch.setenv("KICAD10_3DMODEL_DIR", str(folder))
    return folder


def test_a_model_that_exists_is_not_missing(tmp_path, models):
    (models / "R.step").write_text("")
    found = _check(tmp_path, _fp("R1", "${KICAD10_3DMODEL_DIR}/R.step"))
    assert found.missing == () and not found.no_library and found.checked == 1


def test_a_missing_model_is_named_with_its_parts_and_where_it_was_sought(
    tmp_path, models
):
    path = "${KICAD10_3DMODEL_DIR}/Missing.3dshapes/M.step"
    found = _check(tmp_path, _fp("R2", path), _fp("R1", path))
    (missing,) = found.missing  # two parts, one model, said once
    assert missing.path == path and missing.refs == ("R1", "R2")
    assert missing.looked == str(models / "Missing.3dshapes" / "M.step")


def test_many_parts_on_one_model_are_listed_briefly():
    from kforge.board.models import MissingModel

    refs = tuple(f"R{i}" for i in range(1, 8))
    assert MissingModel("x.step", refs, "x").line() == (
        "x.step (R1, R2, R3, R4 and 3 more)"
    )


def test_older_variable_names_mean_the_same_folder(tmp_path, models, monkeypatch):
    monkeypatch.delenv("KICAD10_3DMODEL_DIR")
    monkeypatch.setattr("kforge.board.models.stock_library_dir", lambda kind: models)
    (models / "R.step").write_text("")
    found = _check(
        tmp_path,
        _fp("R1", "${KICAD9_3DMODEL_DIR}/R.step"),
        _fp("R2", "${KISYS3DMOD}/R.step"),
        _fp("R3", "$(KICAD8_3DMODEL_DIR)/Gone.step"),
    )
    assert [m.path for m in found.missing] == ["$(KICAD8_3DMODEL_DIR)/Gone.step"]


def test_kiprjmod_and_a_relative_path_mean_the_board_s_folder(tmp_path, models):
    (tmp_path / "parts").mkdir()
    (tmp_path / "parts" / "A.step").write_text("")
    found = _check(
        tmp_path,
        _fp("U1", "${KIPRJMOD}/parts/A.step"),
        _fp("U2", "parts/A.step"),
        _fp("U3", "${KIPRJMOD}/parts/B.step"),
    )
    assert [m.refs for m in found.missing] == [("U3",)]


def test_a_wrl_needs_a_step_beside_it_and_a_step_is_not_saved_by_a_wrl(
    tmp_path, models
):
    """board step passes --subst-models: a .wrl is swapped for its STEP
    sibling, and KiCad cannot put VRML in a STEP."""
    (models / "A.step").write_text("")
    (models / "B.wrl").write_text("")
    (models / "C.wrl").write_text("")
    found = _check(
        tmp_path,
        _fp("U1", "${KICAD10_3DMODEL_DIR}/A.wrl"),
        _fp("U2", "${KICAD10_3DMODEL_DIR}/B.wrl"),
        _fp("U3", "${KICAD10_3DMODEL_DIR}/C.step"),
    )
    assert [m.refs for m in found.missing] == [("U2",), ("U3",)]
    assert found.missing[0].looked.startswith("a .step or .stp beside ")


def test_a_part_that_is_not_fitted_needs_no_model(tmp_path, models):
    """board step exports with --no-dnp."""
    found = _check(
        tmp_path,
        _fp("R9", "${KICAD10_3DMODEL_DIR}/Gone.step", attr="(attr smd dnp)"),
    )
    assert found.missing == () and found.checked == 0


def test_no_3d_library_is_said_once_not_once_per_model(tmp_path, monkeypatch):
    """KiCad's Docker image has no 3D library. Listing every model on the
    board as missing would say nothing about the board."""
    monkeypatch.delenv("KICAD10_3DMODEL_DIR", raising=False)
    monkeypatch.setattr("kforge.board.models.stock_library_dir", lambda kind: None)
    found = _check(
        tmp_path,
        _fp("R1", "${KICAD10_3DMODEL_DIR}/R.step"),
        _fp("R2", "${KICAD10_3DMODEL_DIR}/C.step"),
    )
    assert found.no_library and found.missing == ()
    # The variable set to a folder that is not there is the same thing.
    monkeypatch.setenv("KICAD10_3DMODEL_DIR", str(tmp_path / "nowhere"))
    assert _check(tmp_path, _fp("R1", "${KICAD10_3DMODEL_DIR}/R.step")).no_library


def test_a_variable_kforge_cannot_resolve_is_left_to_kicad(tmp_path, models):
    """Neither the environment nor KiCad's settings name it. Calling such a
    model missing would refuse boards KiCad exports."""
    found = _check(tmp_path, _fp("U1", "${EASYEDA2KICAD}/lib.3dshapes/U.wrl"))
    assert found.missing == () and not found.no_library and found.checked == 0


def test_a_variable_that_is_not_kicad_s_own_is_used_but_never_printed(
    tmp_path, monkeypatch
):
    """A board file can name any variable in the environment. Its value
    finds the file; it does not go into output anyone can read."""
    secret = tmp_path / "hunter2-not-for-logs"
    secret.mkdir()
    monkeypatch.setenv("MY_MODELS", str(secret))
    (secret / "There.step").write_text("")
    found = _check(
        tmp_path,
        _fp("R1", "${MY_MODELS}/There.step"),
        _fp("R2", "${MY_MODELS}/Gone.step"),
    )
    (missing,) = found.missing
    assert missing.refs == ("R2",)
    assert "hunter2" not in missing.looked and "hunter2" not in missing.line()
    assert "${MY_MODELS}/Gone.step" in missing.looked


# --- board step refuses before it exports


def test_board_step_names_every_missing_model_before_exporting(
    tmp_path, models, monkeypatch
):
    """MRBP v3, 2026-10-15: the export ran to the end and then failed,
    because KiCad's macOS bundle lacks the models for six stock footprints."""
    from kforge.board import step

    ran = []
    monkeypatch.setattr(step, "_run", lambda *a, **k: ran.append(a))
    board = _board(
        tmp_path,
        _fp("J1", "${KICAD10_3DMODEL_DIR}/USB.step"),
        _fp("R1", "${KICAD10_3DMODEL_DIR}/R.step"),
    )
    with pytest.raises(ForgeError) as refused:
        step.export_step(board, tmp_path / "out.step")
    text = str(refused.value)
    assert "2 3D model(s) are not on this machine" in text
    assert "USB.step (J1)" in text and "R.step (R1)" in text
    assert ran == [] and not (tmp_path / "out.step").exists()


def test_board_step_says_when_there_is_no_library_at_all(tmp_path, monkeypatch):
    from kforge.board import step

    monkeypatch.setenv("KICAD10_3DMODEL_DIR", str(tmp_path / "nowhere"))
    board = _board(tmp_path, _fp("R1", "${KICAD10_3DMODEL_DIR}/R.step"))
    with pytest.raises(ForgeError, match="3D model library is not installed"):
        step.export_step(board, tmp_path / "out.step")


# --- board sync says so, and does not fail


def test_board_sync_notes_what_board_step_would_stop_on(tmp_path, models):
    from kforge.cli import _model_notes

    board = _board(tmp_path, _fp("J1", "${KICAD10_3DMODEL_DIR}/USB.step"))
    notes = _model_notes(board)
    assert notes[0].startswith("note: 1 3D model(s) are not on this machine")
    assert notes[1] == "  ${KICAD10_3DMODEL_DIR}/USB.step (J1)"
    (models / "USB.step").write_text("")
    assert _model_notes(board) == []


def test_doctor_says_whether_the_3d_library_is_installed(tmp_path, monkeypatch):
    from kforge.cli.doctor import run_doctor

    monkeypatch.setenv("KICAD10_3DMODEL_DIR", str(tmp_path / "nowhere"))
    (check,) = [c for c in run_doctor(tmp_path) if c.name == "3dmodels"]
    assert not check.ok and check.needed_for == "kforge board step"


# --- path variables kept in KiCad's own settings


def test_a_variable_from_kicads_settings_finds_the_model(tmp_path, kicad_settings):
    """easyeda2kicad sets EASYEDA2KICAD in KiCad's Configure Paths, which
    lives in kicad_common.json, not the environment. A model under it was
    never checked."""
    lib = tmp_path / "easyeda"
    (lib / "lib.3dshapes").mkdir(parents=True)
    (lib / "lib.3dshapes" / "U.step").write_text("")
    _kicad_vars(kicad_settings, "10.0", EASYEDA2KICAD=str(lib))
    found = _check(
        tmp_path,
        _fp("U1", "${EASYEDA2KICAD}/lib.3dshapes/U.step"),
        _fp("U2", "${EASYEDA2KICAD}/lib.3dshapes/Gone.step"),
    )
    (missing,) = found.missing
    assert missing.refs == ("U2",) and found.checked == 2
    # Its value is the person's own path, and is not printed.
    assert str(lib) not in missing.looked
    assert "${EASYEDA2KICAD}/lib.3dshapes/Gone.step" in missing.looked


def test_the_environment_wins_over_kicads_settings(
    tmp_path, kicad_settings, monkeypatch
):
    """As in KiCad, which marks a path the environment sets as overridden."""
    here, there = tmp_path / "env", tmp_path / "settings"
    here.mkdir()
    there.mkdir()
    (there / "U.step").write_text("")  # only where the settings point
    _kicad_vars(kicad_settings, "10.0", LIB=str(there))
    monkeypatch.setenv("LIB", str(here))
    assert [m.refs for m in _check(tmp_path, _fp("U1", "${LIB}/U.step")).missing] == [
        ("U1",)
    ]


def test_the_newest_kicads_settings_are_read(tmp_path, kicad_settings):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "U.step").write_text("")  # only where the older settings point
    _kicad_vars(kicad_settings, "9.0", LIB=str(old))
    _kicad_vars(kicad_settings, "10.0", LIB=str(new))
    found = _check(tmp_path, _fp("U1", "${LIB}/U.step"))
    assert [m.refs for m in found.missing] == [("U1",)]


def test_a_settings_file_kforge_cannot_read_leaves_the_model_to_kicad(
    tmp_path, kicad_settings
):
    (kicad_settings / "10.0").mkdir()
    (kicad_settings / "10.0" / "kicad_common.json").write_text("{not json")
    found = _check(tmp_path, _fp("U1", "${LIB}/U.step"))
    assert found.missing == () and found.checked == 0
