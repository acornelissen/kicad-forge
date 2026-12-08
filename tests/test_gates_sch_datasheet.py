"""SCH-DATASHEET: the circuit around a part is what its datasheet asks for."""

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.facts.parts import load_part_facts, read_part_fact
from kforge.gates.base import Context
from kforge.gates.overrides import Override
from kforge.gates.sch_datasheet import SchDatasheet, capacitance_uf
from kforge.model import Design, Net

# A regulator, as its datasheet might ask: a capacitor on the input and on
# the output, an enable that must not float, and a mode pin tied to ground.
REGULATOR = """lcsc = "C100001"
mpn = "REG33"
source = "ACME REG33 datasheet rev C"
verified_on = "2026-12-06"

[[require]]
pins = ["IN"]
cap = { min_uf = 1.0, to = "GND" }
why = "input capacitor, section 8.1, p19"

[[require]]
pins = ["OUT"]
cap = { min_uf = 1.0, to = "GND" }
why = "output capacitor for stability, p19"

[[require]]
pins = ["EN"]
connected = true
why = "EN has no internal pull, p12"

[[require]]
pins = ["MODE"]
tied = "GND"
why = "MODE low selects 3.3 V, p9"
"""

# U1 by pin: 1 IN, 2 GND, 3 EN, 4 OUT, 5 MODE.
PINS = {"IN": "1", "GND": "2", "EN": "3", "OUT": "4", "MODE": "5"}


def _repo(tmp_path, values, facts=None):
    """A repo holding a schematic of these parts, each `ref: (value, lcsc)`,
    and these part facts in its own kforge.facts/parts/."""
    symbols = "".join(
        f'(symbol (lib_id "x:y") (property "Reference" "{ref}")'
        f' (property "Value" "{value}")'
        + (f' (property "LCSC" "{lcsc}")' if lcsc else "")
        + ")"
        for ref, (value, lcsc) in values.items()
    )
    (tmp_path / "b.kicad_sch").write_text(f"(kicad_sch (version 20260306) {symbols})")
    folder = tmp_path / "kforge.facts" / "parts"
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in ({"C100001": REGULATOR} if facts is None else facts).items():
        (folder / f"{name}.toml").write_text(text)
    return tmp_path


def _net(name, *nodes, names=None):
    """A net; `names` gives a part's pins their names, as its symbol would."""
    functions = tuple(
        sorted((ref, pin, pname) for (ref, pin), pname in (names or {}).items())
    )
    return Net(name=name, nodes=tuple(sorted(nodes)), functions=functions)


def _u1(net_of):
    """U1's five pins, each on the net `net_of` gives its name."""
    by_net: dict[str, list] = {}
    for name, pin in PINS.items():
        by_net.setdefault(net_of[name], []).append((("U1", pin), name))
    return by_net


def _run(tmp_path, nets, values, facts=None, overrides=()):
    repo = _repo(tmp_path, values, facts)
    ctx = Context(repo=repo, sch=repo / "b.kicad_sch", overrides=list(overrides))
    ctx._netlist = Design(
        source=Path("x"), kind="netlist", nets={n.name: n for n in nets}
    )
    return SchDatasheet().run(ctx)


def _circuit(*, c_in="1uF", c_out="1uF", en="VIN", mode="GND", extra=()):
    """The regulator wired as its datasheet asks, unless told otherwise."""
    u1 = _u1({"IN": "VIN", "GND": "GND", "EN": en, "OUT": "V3V3", "MODE": mode})
    nodes: dict[str, list] = {net: [n for n, _ in pins] for net, pins in u1.items()}
    names = {node: name for pins in u1.values() for node, name in pins}
    values = {"U1": ("REG33", "C100001")}
    for ref, value, a, b in (("C1", c_in, "VIN", "GND"), ("C2", c_out, "V3V3", "GND")):
        if value is None:
            continue
        values[ref] = (value, "C1525")
        nodes.setdefault(a, []).append((ref, "1"))
        nodes.setdefault(b, []).append((ref, "2"))
    for ref, value, a, b in extra:
        values[ref] = (value, "C25804")
        nodes.setdefault(a, []).append((ref, "1"))
        nodes.setdefault(b, []).append((ref, "2"))
    nodes.setdefault("VIN", []).append(("J1", "1"))
    nodes.setdefault("GND", []).append(("J1", "2"))
    nets = [
        _net(name, *ns, names={n: names[n] for n in ns if n in names})
        for name, ns in nodes.items()
    ]
    return nets, values


def test_a_part_wired_as_its_datasheet_asks_passes(tmp_path):
    r = _run(tmp_path, *_circuit())
    assert r.status == "pass", [f.detail for f in r.findings]
    assert r.evidence == "1 part(s) to check, 1 against a fact, 4 rule(s)"


def test_a_missing_output_capacitor_is_refused_with_the_page(tmp_path):
    r = _run(tmp_path, *_circuit(c_out=None))
    assert [f.key for f in r.findings] == ["U1:4:cap"]
    detail = r.findings[0].detail
    assert "at least 1 uF" in detail and "pin GND" in detail
    assert "output capacitor for stability, p19" in detail
    assert "ACME REG33 datasheet rev C" in detail


def test_a_capacitor_that_is_too_small_does_not_count(tmp_path):
    r = _run(tmp_path, *_circuit(c_in="100nF"))
    assert [f.key for f in r.findings] == ["U1:1:cap"]
    assert "0.1 uF" in r.findings[0].detail


def test_an_enable_left_floating_is_refused(tmp_path):
    r = _run(tmp_path, *_circuit(en="unconnected-(U1-EN-Pad3)"))
    assert [f.key for f in r.findings] == ["U1:3:connected"]
    assert "p12" in r.findings[0].detail


def test_a_pin_alone_on_a_named_net_is_floating_too(tmp_path):
    r = _run(tmp_path, *_circuit(en="EN_LATER"))
    assert [f.key for f in r.findings] == ["U1:3:connected"]


def test_a_pin_that_must_be_tied_and_is_not_is_refused(tmp_path):
    r = _run(tmp_path, *_circuit(mode="VIN"))
    assert [f.key for f in r.findings] == ["U1:5:tied"]
    assert "is on VIN, not on GND" in r.findings[0].detail


PULLED = REGULATOR.replace(
    'pins = ["EN"]\nconnected = true\nwhy = "EN has no internal pull, p12"',
    'pins = ["EN"]\npull = { to = "IN" }\nwhy = "EN needs a pull-up to IN, p12"',
)


def test_a_pull_up_is_a_resistor_to_the_named_pins_net(tmp_path):
    facts = {"C100001": PULLED}
    nets, values = _circuit(en="EN")
    r = _run(tmp_path, nets, values, facts)
    assert [f.key for f in r.findings] == ["U1:3:pull"]
    assert "no resistor to VIN" in r.findings[0].detail

    nets, values = _circuit(en="EN", extra=[("R1", "10k", "EN", "VIN")])
    assert _run(tmp_path, nets, values, facts).status == "pass"

    # A resistor to ground is a pull-down, which is not what was asked.
    nets, values = _circuit(en="EN", extra=[("R1", "10k", "EN", "GND")])
    assert [f.key for f in _run(tmp_path, nets, values, facts).findings] == [
        "U1:3:pull"
    ]


TWO_SUPPLIES = """lcsc = "C100002"
source = "ACME MCU datasheet rev B"
verified_on = "2026-12-06"

[[require]]
pins = ["VDD"]
cap = { min_uf = 0.1, to = "GND" }
why = "100 nF at each VDD pin, p31"
"""


def _mcu(caps):
    """U2 with two pins both named VDD, and `caps` between 3V3 and GND."""
    names = {("U2", "1"): "VDD", ("U2", "2"): "VDD", ("U2", "3"): "GND"}
    v33 = [("U2", "1"), ("U2", "2")]
    gnd = [("U2", "3")]
    values = {"U2": ("MCU", "C100002")}
    for i, value in enumerate(caps, start=1):
        values[f"C{i}"] = (value, "C1525")
        v33.append((f"C{i}", "1"))
        gnd.append((f"C{i}", "2"))
    nets = [
        _net("3V3", *v33, names={n: names[n] for n in v33 if n in names}),
        _net("GND", *gnd, names={n: names[n] for n in gnd if n in names}),
    ]
    return nets, values


def test_a_name_several_pins_share_asks_for_a_capacitor_each(tmp_path):
    """Two VDD pins, one 100 nF: one of the two has none of its own. A rail
    cannot be decoupled once for everything on it."""
    facts = {"C100002": TWO_SUPPLIES}
    r = _run(tmp_path, *_mcu(["100nF"]), facts)
    assert [f.key for f in r.findings] == ["U2:2:cap"]
    assert "2 such request(s) here and 1 capacitor(s)" in r.findings[0].detail
    assert _run(tmp_path, *_mcu(["100nF", "100nF"]), facts).status == "pass"
    # A big one serves a small request; it is still only one capacitor.
    assert _run(tmp_path, *_mcu(["10uF", "100nF"]), facts).status == "pass"
    assert _run(tmp_path, *_mcu(["10uF"]), facts).status == "fail"


def test_a_capacitor_whose_value_cannot_be_read_is_named(tmp_path):
    facts = {"C100002": TWO_SUPPLIES}
    r = _run(tmp_path, *_mcu(["100nF", "DNP"]), facts)
    assert [f.key for f in r.findings] == ["U2:2:cap"]
    assert "could not read a capacitance from C2" in r.findings[0].detail


def test_a_part_with_no_fact_is_a_finding_that_can_be_accepted(tmp_path):
    """The datasheet has not been read into rules. That is worth a finding
    on every part with more than two pins: it is what the gate is for."""
    nets, values = _circuit()
    values["U1"] = ("REG33", "C999999")
    r = _run(tmp_path, nets, values)
    assert [f.key for f in r.findings] == ["no-fact:C999999"]
    assert "kforge.facts/parts/C999999.toml" in r.findings[0].detail

    why = Override(
        gate="SCH-DATASHEET", key="no-fact:C999999", because="reviewed by hand, rev A",
        date="2026-12-06",
    )  # fmt: skip
    r = _run(tmp_path, nets, values, overrides=[why])
    assert r.status == "pass" and [f.key for f in r.accepted] == ["no-fact:C999999"]


def test_parts_sharing_a_number_share_the_finding(tmp_path):
    nets, values = _mcu(["100nF", "100nF"])
    more = _net("X", ("U3", "1"), ("U3", "2"), ("U3", "3"))
    values.update({"U2": ("MCU", "C555"), "U3": ("MCU", "C555")})
    r = _run(tmp_path, [*nets, more], values, facts={})
    assert [f.key for f in r.findings] == ["no-fact:C555"]
    assert "U2, U3 (C555)" in r.findings[0].detail


def test_a_part_with_no_number_is_named_by_its_reference(tmp_path):
    nets, values = _circuit()
    values["U1"] = ("REG33", None)
    r = _run(tmp_path, nets, values)
    assert [f.key for f in r.findings] == ["no-fact:U1"]
    assert "no LCSC number" in r.findings[0].detail


def test_connectors_switches_and_two_pin_parts_are_not_asked_about(tmp_path):
    nets = [
        _net("A", ("J1", "1"), ("SW1", "1"), ("R1", "1"), ("TP1", "1")),
        _net("B", ("J1", "2"), ("SW1", "2"), ("R1", "2")),
        _net("C", ("J1", "3"), ("SW1", "3"), ("SW1", "4")),
    ]
    r = _run(tmp_path, nets, {"R1": ("10k", "C25804")}, facts={})
    assert r.status == "na"


def test_a_fact_naming_a_pin_the_symbol_lacks_is_said_not_skipped(tmp_path):
    facts = {"C100001": REGULATOR.replace('pins = ["EN"]', 'pins = ["ENABLE"]')}
    r = _run(tmp_path, *_circuit(), facts)
    assert [f.key for f in r.findings] == ["U1:ENABLE:pin"]
    assert "was not checked" in r.findings[0].detail


def test_a_rule_can_name_a_pin_by_number(tmp_path):
    facts = {"C100001": REGULATOR.replace('pins = ["EN"]', 'pins = ["3"]')}
    r = _run(tmp_path, *_circuit(en="unconnected-(U1-Pad3)"), facts)
    assert [f.key for f in r.findings] == ["U1:3:connected"]


def test_a_part_that_needs_nothing_says_so_and_passes(tmp_path):
    fact = (
        'lcsc = "C100001"\nsource = "ACME REG33 datasheet rev C"\n'
        'verified_on = "2026-12-06"\n'
        'nothing_required = "capacitors and enable pull are internal, p3"\n'
    )
    r = _run(tmp_path, *_circuit(c_in=None, c_out=None), {"C100001": fact})
    assert r.status == "pass"


def test_no_schematic_is_not_applicable(tmp_path):
    assert SchDatasheet().run(Context(repo=tmp_path)).status == "na"


@pytest.mark.parametrize(
    ("value", "uf"),
    [
        ("100nF", 0.1), ("0.1uF", 0.1), ("100n", 0.1), ("4u7", 4.7), ("10µF 16V", 10.0),
        ("1uF/10V", 1.0), ("22pF", 22e-6), ("1u0", 1.0), ("0,47uF", 0.47), ("2.2 uF", 2.2),
    ],
)  # fmt: skip
def test_a_capacitors_value_is_read_as_microfarads(value, uf):
    assert capacitance_uf(value) == pytest.approx(uf)


@pytest.mark.parametrize("value", ["DNP", "", None, "10k", "4.7", "CAP"])
def test_what_is_not_a_capacitance_is_not_guessed(value):
    assert capacitance_uf(value) is None


def _fact_file(tmp_path, text, name="C100001.toml"):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_a_fact_file_is_read(tmp_path):
    fact = read_part_fact(_fact_file(tmp_path, REGULATOR))
    assert (fact.lcsc, fact.mpn) == ("C100001", "REG33")
    assert [r.kind for r in fact.rules] == ["cap", "cap", "connected", "tied"]
    assert (fact.rules[0].min_uf, fact.rules[0].to) == (1.0, "GND")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (('source = "ACME REG33 datasheet rev C"\n', ""), "needs source"),
        (('why = "EN has no internal pull, p12"\n', ""), "needs a why"),
        (("connected = true", 'connected = true\ntied = "GND"'), "exactly one of"),
        (("connected = true", "connected = false"), "connected = true"),
        (('cap = { min_uf = 1.0, to = "GND" }', 'cap = { to = "GND" }'), "min_uf"),
        (("min_uf = 1.0", "min_uf = 0"), "above 0"),
        (('tied = "GND"', 'tied = "GND"\nnote = "x"'), "unknown key"),
        (('lcsc = "C100001"', 'lcsc = "C7"'), "named for"),
    ],
)
def test_a_fact_that_cannot_be_trusted_or_read_one_way_is_refused(
    tmp_path, change, message
):
    old, new = change
    assert old in REGULATOR
    with pytest.raises(ForgeError, match=message):
        read_part_fact(_fact_file(tmp_path, REGULATOR.replace(old, new, 1)))


def test_a_fact_with_no_rules_must_say_nothing_is_required(tmp_path):
    bare = 'lcsc = "C100001"\nsource = "x"\nverified_on = "2026-12-06"\n'
    with pytest.raises(ForgeError, match="nothing_required"):
        read_part_fact(_fact_file(tmp_path, bare))


def test_a_repos_own_fact_replaces_the_shipped_one(tmp_path, monkeypatch):
    from kforge import facts

    shipped = tmp_path / "shipped"
    (shipped / "parts").mkdir(parents=True)
    (shipped / "parts" / "C100001.toml").write_text(REGULATOR)
    monkeypatch.setattr(facts, "_root", lambda: shipped)
    repo = tmp_path / "board"
    (repo / "kforge.facts" / "parts").mkdir(parents=True)
    assert len(load_part_facts(repo)["C100001"].rules) == 4
    (repo / "kforge.facts" / "parts" / "C100001.toml").write_text(
        REGULATOR.split("[[require]]")[0]
        + '[[require]]\npins = ["EN"]\nconnected = true\nwhy = "p12"\n'
    )
    assert len(load_part_facts(repo)["C100001"].rules) == 1


def _shipped_regulator(tmp_path, monkeypatch):
    from kforge import facts

    shipped = tmp_path / "shipped"
    (shipped / "parts").mkdir(parents=True)
    (shipped / "parts" / "C100001.toml").write_text(REGULATOR)
    monkeypatch.setattr(facts, "_root", lambda: shipped)


WEAKER = (
    REGULATOR.split("[[require]]")[0].replace("rev C", "rev A")
    + '[[require]]\npins = ["EN"]\nconnected = true\nwhy = "p12"\n'
)


def test_a_repos_fact_that_asks_for_something_else_is_said(tmp_path, monkeypatch):
    """The repo's fact wins, but never silently: a weaker copy would pass a
    circuit the shipped fact refuses, and nothing would say why."""
    from kforge.facts import fact_conflicts

    _shipped_regulator(tmp_path, monkeypatch)
    nets, values = _circuit()
    r = _run(tmp_path, nets, values, facts={"C100001": WEAKER})
    (conflict,) = fact_conflicts(tmp_path)
    assert conflict.kind == "part" and not conflict.redundant
    assert r.status == "fail"
    (finding,) = r.findings
    assert finding.key == "fact:C100001"
    assert "rev A" in finding.detail and "rev C" in finding.detail
    assert "being used" in finding.detail

    why = Override(
        gate="SCH-DATASHEET", key="fact:C100001", because="rev A silicon, rev A sheet",
        date="2026-12-08",
    )  # fmt: skip
    r = _run(tmp_path, nets, values, facts={"C100001": WEAKER}, overrides=[why])
    assert r.status == "pass" and [f.key for f in r.accepted] == ["fact:C100001"]


def test_a_repos_copy_of_a_shipped_fact_is_said_too(tmp_path, monkeypatch):
    """A copy that agrees today stops agreeing the day the shipped fact is
    corrected, and then it hides the correction."""
    from kforge.facts import fact_conflicts

    _shipped_regulator(tmp_path, monkeypatch)
    nets, values = _circuit()
    reworded = REGULATOR.replace("input capacitor, section 8.1, p19", "C_IN, p19")
    r = _run(tmp_path, nets, values, facts={"C100001": reworded})
    (conflict,) = fact_conflicts(tmp_path)
    assert conflict.kind == "part" and conflict.redundant
    (finding,) = r.findings
    assert finding.key == "fact:C100001"
    assert (
        "same" in finding.detail and "kforge.facts/parts/C100001.toml" in finding.detail
    )


def test_a_fact_only_the_repo_has_is_no_conflict(tmp_path, monkeypatch):
    from kforge.facts import fact_conflicts

    _shipped_regulator(tmp_path, monkeypatch)
    nets, values = _circuit()
    values["U1"] = ("REG33", "C100002")
    other = REGULATOR.replace("C100001", "C100002")
    r = _run(tmp_path, nets, values, facts={"C100002": other})
    assert fact_conflicts(tmp_path) == ()
    assert r.status == "pass"


def test_every_shipped_part_fact_reads(tmp_path):
    for lcsc, fact in load_part_facts().items():
        assert fact.lcsc == lcsc and fact.source and fact.verified_on
