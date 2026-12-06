from kforge.config import board_config


def _toml(tmp_path, text):
    (tmp_path / "kforge.toml").write_text(text)
    return tmp_path


def test_a_board_without_its_own_table_takes_the_repo_wide_one(tmp_path):
    repo = _toml(tmp_path, '[board]\nfab = "jlcpcb"\n')
    assert board_config(repo, "main") == {"fab": "jlcpcb"}


def test_a_board_s_own_table_overrides_key_by_key(tmp_path):
    """A hinge flex goes to JLCPCB's flex process; the rigid boards it joins
    keep the repo-wide house and everything else in [board]."""
    repo = _toml(
        tmp_path,
        '[board]\nfab = "jlcpcb"\nplane_layers = ["In1.Cu"]\n\n'
        '[boards.hinge-flex]\nfab = "jlcpcb-flex"\nlayers = 1\n',
    )
    assert board_config(repo, "hinge-flex") == {
        "fab": "jlcpcb-flex",
        "plane_layers": ["In1.Cu"],
        "layers": 1,
    }
    assert board_config(repo, "main") == {
        "fab": "jlcpcb",
        "plane_layers": ["In1.Cu"],
    }


def test_no_forge_toml_is_an_empty_config(tmp_path):
    assert board_config(tmp_path, "main") == {}
