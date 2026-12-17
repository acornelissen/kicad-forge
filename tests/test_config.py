import pytest

from kforge import ForgeError
from kforge.config import NetSpec, board_config, net_config, net_specs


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


def test_a_board_declares_its_nets_voltages_and_one_board_adds_its_own(tmp_path):
    repo = _toml(
        tmp_path,
        '[nets.GND]\nvolts = 0\n[nets."+3V3"]\nvolts = 3.3\n\n'
        '[boards.main.nets.VOUT]\nvolts = 5\n[boards.main.nets."+3V3"]\nvolts = 3.0\n',
    )
    assert net_config(repo, "main") == {"GND": 0.0, "+3V3": 3.0, "VOUT": 5.0}
    assert net_config(repo, "flex") == {"GND": 0.0, "+3V3": 3.3}


@pytest.mark.parametrize(
    ("entry", "says"),
    [
        ("volts = true", "volts must be a number"),
        ('volts = "3.3"', "volts must be a number"),
        ("v = 3.3", r'\[nets."VBUS"\] volts = N'),
        ("volts = 3.3\namps = 1", "amps needs source"),
        ('amps = 0\nsource = "J1"', "amps must be more than 0"),
        ('amps = 1\nsource = ""', "source is the reference"),
        ("fault_amps = 3", "go with amps"),
        ('load = "U1"', "go with amps"),
        ('amps = 1\nsource = "J1"\nload = 3', "load is the reference"),
    ],
)
def test_a_net_written_any_other_way_is_refused(tmp_path, entry, says):
    repo = _toml(tmp_path, f"[nets.VBUS]\n{entry}\n")
    with pytest.raises(ForgeError, match=says):
        net_specs(repo, "main")


def test_a_net_declares_its_current_and_a_board_adds_to_it_key_by_key(tmp_path):
    """c6l: the current a net carries sits in the same table as its
    voltage. A board's own table adds keys to the shared entry."""
    repo = _toml(
        tmp_path,
        '[nets.VBAT]\nvolts = 4.2\namps = 2\nsource = "J1"\n\n'
        '[boards.main.nets.VBAT]\nfault_amps = 3\nrise_k = 20\nload = "U3"\n',
    )
    assert net_specs(repo, "main")["VBAT"] == NetSpec(
        volts=4.2, amps=2.0, fault_amps=3.0, source="J1", rise_k=20.0, load="U3"
    )
    assert net_specs(repo, "flex")["VBAT"] == NetSpec(volts=4.2, amps=2.0, source="J1")
    assert net_config(repo, "main") == {"VBAT": 4.2}
