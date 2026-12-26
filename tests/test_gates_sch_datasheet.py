"""SCH-DATASHEET: the circuit around a part is what its datasheet asks for."""

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.facts.identity import PartKey
from kforge.facts.parts import load_part_facts, read_part_fact
from kforge.gates.base import Context
from kforge.gates.overrides import Override
from kforge.gates.sch_datasheet import SchDatasheet, capacitance_uf
from kforge.model import Design, Net

# A regulator, as its datasheet might ask: a capacitor on the input and on
# the output, an enable that must not float, and a mode pin tied to ground.
REGULATOR = """manufacturer = "ACME"
mpn = "REG33"
lcsc = "C100001"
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


def _symbol(ref, value, lcsc=None, manufacturer=None, mpn=None):
    fields = {"LCSC": lcsc, "Manufacturer": manufacturer, "MPN": mpn}
    return (
        f'(symbol (lib_id "x:y") (property "Reference" "{ref}")'
        f' (property "Value" "{value}")'
        + "".join(f' (property "{k}" "{v}")' for k, v in fields.items() if v)
        + ")"
    )


def _repo(tmp_path, values, facts=None):
    """A repo holding a schematic of these parts, each `ref: (value, lcsc)`
    or `ref: (value, lcsc, manufacturer, mpn)`, and these part facts in its
    own kforge.facts/parts/, each by the name of its file."""
    symbols = "".join(_symbol(ref, *fields) for ref, fields in values.items())
    (tmp_path / "b.kicad_sch").write_text(f"(kicad_sch (version 20260306) {symbols})")
    folder = tmp_path / "kforge.facts" / "parts"
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in ({"ACME__REG33": REGULATOR} if facts is None else facts).items():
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
    facts = {"ACME__REG33": PULLED}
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


TWO_SUPPLIES = """manufacturer = "ACME"
mpn = "MCU1"
lcsc = "C100002"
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
    facts = {"ACME__MCU1": TWO_SUPPLIES}
    r = _run(tmp_path, *_mcu(["100nF"]), facts)
    assert [f.key for f in r.findings] == ["U2:2:cap"]
    assert "2 such request(s) here and 1 capacitor(s)" in r.findings[0].detail
    assert _run(tmp_path, *_mcu(["100nF", "100nF"]), facts).status == "pass"
    # A big one serves a small request; it is still only one capacitor.
    assert _run(tmp_path, *_mcu(["10uF", "100nF"]), facts).status == "pass"
    assert _run(tmp_path, *_mcu(["10uF"]), facts).status == "fail"


def test_a_capacitor_whose_value_cannot_be_read_is_named(tmp_path):
    facts = {"ACME__MCU1": TWO_SUPPLIES}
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
    assert (
        'kforge.facts/parts/<MAKER>__<MPN>.toml, with lcsc = "C999999"'
        in r.findings[0].detail
    )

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
    assert "no Manufacturer and MPN, nor an LCSC number" in r.findings[0].detail


# --- how a part finds its fact: manufacturer and MPN, else LCSC number


def test_a_part_finds_its_fact_by_manufacturer_and_mpn(tmp_path):
    """No LCSC number on the board: the maker and MPN find the fact, the
    maker however the board's library spells it."""
    nets, values = _circuit()
    values["U1"] = ("REG33", None, "Acme Inc.", "reg33")
    r = _run(tmp_path, nets, values)
    assert r.status == "pass", [f.detail for f in r.findings]
    assert r.evidence.startswith("1 part(s) to check, 1 against a fact")


def test_a_part_with_only_an_lcsc_number_finds_the_fact_that_carries_it(tmp_path):
    """A board that names its parts by LCSC number alone keeps working."""
    nets, values = _circuit()
    assert values["U1"] == ("REG33", "C100001")
    assert _run(tmp_path, nets, values).status == "pass"


def test_fields_that_name_two_parts_are_refused_and_cannot_be_accepted(tmp_path):
    """Its MPN says one part and its LCSC number another: which fact holds
    is not the gate's to guess, nor an override's to settle."""
    nets, values = _mcu(["100nF"])
    more = _u1({"IN": "VIN", "GND": "GND", "EN": "VIN", "OUT": "V3V3", "MODE": "GND"})
    nets += [_net(name, *(n for n, _ in pins)) for name, pins in more.items()]
    values["U1"] = ("REG33", "C100002", "ACME", "REG33")
    facts = {"ACME__REG33": REGULATOR, "ACME__MCU1": TWO_SUPPLIES}
    r = _run(tmp_path, nets, values, facts)
    assert "unchecked:U1" in [f.key for f in r.findings]
    (finding,) = [f for f in r.findings if f.key == "unchecked:U1"]
    assert "ACME MCU1" in finding.detail and "ACME REG33" in finding.detail
    why = Override(
        gate="SCH-DATASHEET", key="unchecked:U1", because="x", date="2026-12-26"
    )
    r = _run(tmp_path, nets, values, facts, overrides=[why])
    assert r.status == "fail" and "unchecked:U1" in [f.key for f in r.findings]


def test_a_maker_the_fact_does_not_name_finds_no_fact_and_says_why(tmp_path):
    """Another maker's part of the same number has no fact; the finding says
    how to tell kforge it is the same maker, if it is."""
    nets, values = _circuit()
    values["U1"] = ("REG33", None, "Other Corp", "REG33")
    r = _run(tmp_path, nets, values)
    assert [f.key for f in r.findings] == ["no-fact:OtherCorp__REG33"]
    assert "only from ACME" in r.findings[0].detail
    assert "manufacturers.toml" in r.findings[0].detail


def test_an_mpn_that_disagrees_with_the_lcsc_number_is_a_finding(tmp_path):
    """The board is bought by its LCSC number, so it is checked against
    that number's fact; its MPN naming another part is said, not passed
    over, and can be accepted with the reason."""
    nets, values = _circuit()
    values["U1"] = ("REG33", "C100001", None, "REG33-R7")
    r = _run(tmp_path, nets, values)
    assert [f.key for f in r.findings] == ["identity:U1"]
    assert "its MPN is REG33-R7" in r.findings[0].detail
    assert "checked against the fact for ACME REG33" in r.findings[0].detail
    assert r.evidence.startswith("1 part(s) to check, 1 against a fact, 4 rule(s)")
    why = Override(
        gate="SCH-DATASHEET",
        key="identity:U1",
        because="the reel code",
        date="2026-12-26",
    )
    assert _run(tmp_path, nets, values, overrides=[why]).status == "pass"


def test_two_facts_carrying_one_lcsc_number_cannot_say_which(tmp_path):
    nets, values = _circuit()
    twin = REGULATOR.replace('"REG33"', '"REG33A"')
    r = _run(tmp_path, nets, values, {"ACME__REG33": REGULATOR, "ACME__REG33A": twin})
    assert [f.key for f in r.findings] == ["unchecked:U1"]
    assert "ACME__REG33, ACME__REG33A" in r.findings[0].detail


def test_an_mpn_without_its_manufacturer_finds_nothing(tmp_path):
    nets, values = _circuit()
    values["U1"] = ("REG33", None, None, "REG33")
    r = _run(tmp_path, nets, values)
    assert [f.key for f in r.findings] == ["no-fact:U1"]
    assert "no Manufacturer field" in r.findings[0].detail


def test_a_part_with_no_fact_names_the_file_its_fact_belongs_in(tmp_path):
    nets, values = _circuit()
    values["U1"] = ("REG33", None, "Texas Instruments", "TPS1/2")
    r = _run(tmp_path, nets, values)
    assert [f.key for f in r.findings] == ["no-fact:TI__TPS1_2"]
    assert "kforge.facts/parts/TI__TPS1_2.toml" in r.findings[0].detail


def test_a_repo_fact_filed_by_lcsc_number_is_still_read(tmp_path):
    """A board repo's facts from before the re-key load, found through
    their lcsc: a board must not stop checking because kforge moved."""
    old = REGULATOR.replace('manufacturer = "ACME"\n', "")
    r = _run(tmp_path, *_circuit(), {"C100001": old})
    assert r.status == "pass", [f.detail for f in r.findings]
    assert r.evidence == "1 part(s) to check, 1 against a fact, 4 rule(s)"
    # Found by its MPN too, whoever the board says makes it.
    nets, values = _circuit()
    values["U1"] = ("REG33", None, "Acme Inc", "REG33")
    assert _run(tmp_path, nets, values, {"C100001": old}).status == "pass"
    # Found by its number as it always was: an MPN it does not give is not
    # a doubt until the file is moved to its maker and MPN.
    values["U1"] = ("REG33", "C100001", "Acme Inc", "REG33-Q1")
    r = _run(tmp_path, nets, values, {"C100001": old})
    assert r.status == "pass", [f.key for f in r.findings]


def test_a_repo_fact_filed_by_lcsc_number_says_how_to_move_it(tmp_path):
    from kforge.facts.identity import legacy_fact_warnings

    old = REGULATOR.replace('manufacturer = "ACME"\n', "")
    _repo(tmp_path, {}, {"C100001": old})
    (warning,) = legacy_fact_warnings(tmp_path)
    assert "kforge.facts/parts/C100001.toml" in warning
    assert 'add manufacturer = "..."' in warning
    assert "<MAKER>__REG33.toml" in warning


def test_a_repo_fact_filed_by_lcsc_number_stands_in_for_the_shipped_one(
    tmp_path, monkeypatch
):
    """As before the re-key: the repo's fact for an LCSC number replaces
    the shipped fact carrying it, and the gate says so under the number."""
    from kforge.facts import fact_conflicts

    _shipped_regulator(tmp_path, monkeypatch)
    old = WEAKER.replace('manufacturer = "ACME"\n', "")
    nets, values = _circuit()
    r = _run(tmp_path, nets, values, facts={"C100001": old})
    (conflict,) = fact_conflicts(tmp_path)
    assert conflict.key == "C100001" and not conflict.redundant
    assert [f.key for f in r.findings] == ["fact:C100001"]
    # Found by the shipped fact's maker and MPN as well.
    values["U1"] = ("REG33", None, "ACME", "REG33")
    r = _run(tmp_path, nets, values, facts={"C100001": old})
    assert [f.key for f in r.findings] == ["fact:C100001"]


def test_connectors_switches_and_two_pin_parts_are_not_asked_about(tmp_path):
    nets = [
        _net("A", ("J1", "1"), ("SW1", "1"), ("R1", "1"), ("TP1", "1")),
        _net("B", ("J1", "2"), ("SW1", "2"), ("R1", "2")),
        _net("C", ("J1", "3"), ("SW1", "3"), ("SW1", "4")),
    ]
    r = _run(tmp_path, nets, {"R1": ("10k", "C25804")}, facts={})
    assert r.status == "na"


def test_a_fact_naming_a_pin_the_symbol_lacks_is_said_not_skipped(tmp_path):
    facts = {"ACME__REG33": REGULATOR.replace('pins = ["EN"]', 'pins = ["ENABLE"]')}
    r = _run(tmp_path, *_circuit(), facts)
    assert [f.key for f in r.findings] == ["U1:ENABLE:pin"]
    assert "was not checked" in r.findings[0].detail


def test_a_rule_can_name_a_pin_by_number(tmp_path):
    facts = {"ACME__REG33": REGULATOR.replace('pins = ["EN"]', 'pins = ["3"]')}
    r = _run(tmp_path, *_circuit(en="unconnected-(U1-Pad3)"), facts)
    assert [f.key for f in r.findings] == ["U1:3:connected"]


def test_a_part_that_needs_nothing_says_so_and_passes(tmp_path):
    fact = (
        'manufacturer = "ACME"\nmpn = "REG33"\nlcsc = "C100001"\n'
        'source = "ACME REG33 datasheet rev C"\n'
        'verified_on = "2026-12-06"\n'
        'nothing_required = "capacitors and enable pull are internal, p3"\n'
    )
    r = _run(tmp_path, *_circuit(c_in=None, c_out=None), {"ACME__REG33": fact})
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


def _fact_file(tmp_path, text, name="ACME__REG33.toml"):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_a_fact_file_is_read(tmp_path):
    fact = read_part_fact(_fact_file(tmp_path, REGULATOR))
    assert (fact.ident.maker, fact.ident.mpn, fact.ident.lcsc) == (
        "ACME",
        "REG33",
        "C100001",
    )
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
        (('mpn = "REG33"', 'mpn = "REG34"'), "name it ACME__REG34.toml"),
        (('lcsc = "C100001"', 'lcsc = "100001"'), "not an LCSC part number"),
        (('manufacturer = "ACME"\n', ""), "needs manufacturer"),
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
    bare = (
        'manufacturer = "ACME"\nmpn = "REG33"\nsource = "x"\n'
        'verified_on = "2026-12-06"\n'
    )
    with pytest.raises(ForgeError, match="nothing_required"):
        read_part_fact(_fact_file(tmp_path, bare))


def test_a_repos_own_fact_replaces_the_shipped_one(tmp_path, monkeypatch):
    from kforge import facts

    shipped = tmp_path / "shipped"
    (shipped / "parts").mkdir(parents=True)
    (shipped / "parts" / "ACME__REG33.toml").write_text(REGULATOR)
    monkeypatch.setattr(facts, "_root", lambda: shipped)
    repo = tmp_path / "board"
    (repo / "kforge.facts" / "parts").mkdir(parents=True)
    assert len(load_part_facts(repo)[PartKey("ACME", "REG33")].rules) == 4
    (repo / "kforge.facts" / "parts" / "ACME__REG33.toml").write_text(
        REGULATOR.split("[[require]]")[0]
        + '[[require]]\npins = ["EN"]\nconnected = true\nwhy = "p12"\n'
    )
    assert len(load_part_facts(repo)[PartKey("ACME", "REG33")].rules) == 1


def _shipped_regulator(tmp_path, monkeypatch):
    from kforge import facts

    shipped = tmp_path / "shipped"
    (shipped / "parts").mkdir(parents=True)
    (shipped / "parts" / "ACME__REG33.toml").write_text(REGULATOR)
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
    r = _run(tmp_path, nets, values, facts={"ACME__REG33": WEAKER})
    (conflict,) = fact_conflicts(tmp_path)
    assert conflict.kind == "part" and not conflict.redundant
    assert r.status == "fail"
    (finding,) = r.findings
    assert finding.key == "fact:ACME__REG33"
    assert "rev A" in finding.detail and "rev C" in finding.detail
    assert "being used" in finding.detail

    why = Override(
        gate="SCH-DATASHEET", key="fact:ACME__REG33", because="rev A silicon, rev A sheet",
        date="2026-12-08",
    )  # fmt: skip
    r = _run(tmp_path, nets, values, facts={"ACME__REG33": WEAKER}, overrides=[why])
    assert r.status == "pass" and [f.key for f in r.accepted] == ["fact:ACME__REG33"]


def test_a_repos_copy_of_a_shipped_fact_is_said_too(tmp_path, monkeypatch):
    """A copy that agrees today stops agreeing the day the shipped fact is
    corrected, and then it hides the correction."""
    from kforge.facts import fact_conflicts

    _shipped_regulator(tmp_path, monkeypatch)
    nets, values = _circuit()
    reworded = REGULATOR.replace("input capacitor, section 8.1, p19", "C_IN, p19")
    r = _run(tmp_path, nets, values, facts={"ACME__REG33": reworded})
    (conflict,) = fact_conflicts(tmp_path)
    assert conflict.kind == "part" and conflict.redundant
    (finding,) = r.findings
    assert finding.key == "fact:ACME__REG33"
    assert (
        "same" in finding.detail
        and "kforge.facts/parts/ACME__REG33.toml" in finding.detail
    )


def test_a_fact_only_the_repo_has_is_no_conflict(tmp_path, monkeypatch):
    from kforge.facts import fact_conflicts

    _shipped_regulator(tmp_path, monkeypatch)
    nets, values = _circuit()
    values["U1"] = ("REG33", "C100002")
    other = REGULATOR.replace("C100001", "C100002").replace('"REG33"', '"REG34"')
    r = _run(tmp_path, nets, values, facts={"ACME__REG34": other})
    assert fact_conflicts(tmp_path) == ()
    assert r.status == "pass"


def test_every_shipped_part_fact_reads(tmp_path):
    for key, fact in load_part_facts().items():
        assert fact.ident.key == key and fact.source and fact.verified_on


# --- a resistor's value, a series resistor, and a pin that must stay free


def _with(rule: str) -> dict:
    """A fact for U1 holding only this rule."""
    head = REGULATOR.split("[[require]]")[0]
    return {"ACME__REG33": head + "[[require]]\n" + rule}


RANGED = _with(
    'pins = ["EN"]\npull = { to = "GND", min_ohm = 590, max_ohm = 5900 }\n'
    'why = "R_ISET 590 ohm to 5.9 kohm, p7"\n'
)


@pytest.mark.parametrize(
    "value, passes",
    [("590R", True), ("1k", True), ("5k9", True), ("5.9k 1%", True),
     ("560R", False), ("6k8", False), ("10k", False)],
)  # fmt: skip
def test_a_pull_can_ask_for_a_value_in_a_range(tmp_path, value, passes):
    """A charger's programming resistor must be in a range; a board with
    10 k there passed, since a resistor was all the rule could ask for."""
    nets, values = _circuit(en="EN", extra=[("R1", value, "EN", "GND")])
    r = _run(tmp_path, nets, values, RANGED)
    assert (r.status == "pass") is passes, [f.detail for f in r.findings]
    if not passes:
        (f,) = r.findings
        assert f.key == "U1:3:pull-value"
        assert "needs a resistor of 590 ohm to 5.9 kohm to GND" in f.detail
        assert "and has R1 (" in f.detail and "p7" in f.detail


def test_a_missing_pull_keeps_its_own_key_when_the_rule_has_a_range(tmp_path):
    nets, values = _circuit(en="EN")
    assert [f.key for f in _run(tmp_path, nets, values, RANGED).findings] == [
        "U1:3:pull"
    ]


def test_one_resistor_in_range_among_several_is_enough(tmp_path):
    extra = [("R1", "100k", "EN", "GND"), ("R2", "2k2", "EN", "GND")]
    nets, values = _circuit(en="EN", extra=extra)
    assert _run(tmp_path, nets, values, RANGED).status == "pass"


def test_a_pull_whose_value_cannot_be_read_is_named(tmp_path):
    nets, values = _circuit(en="EN", extra=[("R1", "DNP", "EN", "GND")])
    (f,) = _run(tmp_path, nets, values, RANGED).findings
    assert f.key == "U1:3:pull-value" and "R1 (value not read)" in f.detail


def test_a_pull_can_have_one_limit_only(tmp_path):
    fact = _with('pins = ["EN"]\npull = { to = "GND", max_ohm = 10000 }\nwhy = "p7"\n')
    nets, values = _circuit(en="EN", extra=[("R1", "47k", "EN", "GND")])
    (f,) = _run(tmp_path, nets, values, fact).findings
    assert "needs a resistor of at most 10 kohm" in f.detail
    nets, values = _circuit(en="EN", extra=[("R1", "1R", "EN", "GND")])
    assert _run(tmp_path, nets, values, fact).status == "pass"


SERIES = _with(
    'pins = ["EN"]\nseries = { min_ohm = 27, max_ohm = 27 }\n'
    'why = "27 ohm series resistors required for USB, p16"\n'
)


def _series_circuit(value, also=()):
    """EN goes to R1 and nothing else, unless `also` adds a part to its
    net; R1's far end is on its own net with a connector pin."""
    nets, values = _circuit(en="EN_PIN")
    values["R1"] = (value, "C25804")
    nets = [n for n in nets if n.name != "EN_PIN"]
    at_pin = [("U1", PINS["EN"]), ("R1", "1"), *also]
    nets.append(_net("EN_PIN", *at_pin, names={("U1", PINS["EN"]): "EN"}))
    nets.append(_net("EN_FAR", ("R1", "2"), ("J1", "3")))
    for ref, _ in also:
        values[ref] = ("TP", None)
    return nets, values


@pytest.mark.parametrize(
    "value, passes", [("27R", True), ("27", True), ("27.1R", True), ("22R", False), ("33R", False)]
)  # fmt: skip
def test_a_series_resistor_must_have_the_value_asked(tmp_path, value, passes):
    """The datasheet requires 27 ohm on each USB line. A board with 22 ohm
    there passed every check."""
    r = _run(tmp_path, *_series_circuit(value), SERIES)
    assert (r.status == "pass") is passes, [f.detail for f in r.findings]
    if not passes:
        (f,) = r.findings
        assert f.key == "U1:3:series"
        assert (
            f"needs a series resistor of 27 ohm, and R1 is {value[:2]} ohm" in f.detail
        )


def test_a_series_resistor_is_the_only_thing_on_its_pin(tmp_path):
    r = _run(tmp_path, *_series_circuit("27R", also=[("TP1", "1")]), SERIES)
    (f,) = r.findings
    assert f.key == "U1:3:series"
    assert "as the only thing on the pin, and is wired to R1.1, TP1.1" in f.detail


def test_a_pin_wired_straight_to_something_has_no_series_resistor(tmp_path):
    nets, values = _circuit(en="VIN")
    (f,) = _run(tmp_path, nets, values, SERIES).findings
    assert f.key == "U1:3:series" and "is wired to" in f.detail


def test_a_pin_left_unconnected_needs_no_series_resistor(tmp_path):
    """The rule is about the path from the pin. A pin that goes nowhere has
    none: whether it may float is another rule's question."""
    nets, values = _circuit(en="unconnected-(U1-EN-Pad3)")
    assert _run(tmp_path, nets, values, SERIES).status == "pass"


def test_a_series_resistor_whose_value_cannot_be_read_is_named(tmp_path):
    (f,) = _run(tmp_path, *_series_circuit("DNP"), SERIES).findings
    assert "could not read a resistance from R1" in f.detail


FREE = _with('pins = ["EN"]\nunconnected = true\nwhy = "NC, internal use, p5"\n')


def test_a_pin_that_must_stay_unconnected_and_is_wired_is_refused(tmp_path):
    nets, values = _circuit(en="VIN")
    (f,) = _run(tmp_path, nets, values, FREE).findings
    assert f.key == "U1:3:unconnected"
    assert "is on VIN with" in f.detail and "must be left unconnected" in f.detail
    assert "p5" in f.detail


@pytest.mark.parametrize("net", ["unconnected-(U1-EN-Pad3)", "EN_ALONE"])
def test_a_pin_left_free_meets_it(tmp_path, net):
    nets, values = _circuit(en=net)
    assert _run(tmp_path, nets, values, FREE).status == "pass"


def test_a_pin_the_symbol_leaves_out_is_unconnected(tmp_path):
    """Many symbols do not draw their NC pins. That is the rule met, not a
    pin the fact got wrong."""
    fact = _with('pins = ["NC"]\nunconnected = true\nwhy = "p5"\n')
    assert _run(tmp_path, *_circuit(), fact).status == "pass"


@pytest.mark.parametrize(
    "value, ohms",
    [("27R", 27), ("27", 27), ("27Ω", 27), ("27 ohm", 27), ("4k7", 4700),
     ("5.1k", 5100), ("10K 1%", 10000), ("1M", 1e6), ("2R2", 2.2),
     ("10mR", 0.01), ("0R", 0), ("1,5k", 1500), ("10k/0603", 10000)],
)  # fmt: skip
def test_a_resistors_value_is_read_as_ohms(value, ohms):
    from kforge.gates.sch_datasheet import resistance_ohm

    assert resistance_ohm(value) == pytest.approx(ohms)


@pytest.mark.parametrize("value", ["DNP", "", None, "100nF", "0.1uF", "3.3V", "R27"])
def test_what_is_not_a_resistance_is_not_guessed(value):
    from kforge.gates.sch_datasheet import resistance_ohm

    assert resistance_ohm(value) is None


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        ("series = { }", "series ="),
        ("series = { ohm = 27 }", "unknown key"),
        ("series = { min_ohm = 30, max_ohm = 27 }", "min_ohm is above max_ohm"),
        ('series = { min_ohm = "27" }', "resistance in ohms"),
        ('pull = { to = "GND", min_ohm = -1 }', "resistance in ohms"),
        ('pull = { to = "GND", ohm = 5 }', "unknown key"),
        ("unconnected = false", "unconnected = true"),
    ],
)
def test_a_resistance_rule_that_cannot_be_read_one_way_is_refused(
    tmp_path, rule, message
):
    text = _with(f'pins = ["EN"]\n{rule}\nwhy = "p1"\n')["ACME__REG33"]
    with pytest.raises(ForgeError, match=message):
        read_part_fact(_fact_file(tmp_path, text))


def test_a_fact_with_the_new_rules_is_read(tmp_path):
    text = (
        RANGED["ACME__REG33"]
        + "\n[[require]]\n"
        + SERIES["ACME__REG33"].split("[[require]]\n")[1]
        + "\n[[require]]\n"
        + FREE["ACME__REG33"].split("[[require]]\n")[1]
    )
    fact = read_part_fact(_fact_file(tmp_path, text))
    assert [r.kind for r in fact.rules] == ["pull", "series", "unconnected"]
    assert (fact.rules[0].min_ohm, fact.rules[0].max_ohm) == (590.0, 5900.0)
    assert (fact.rules[1].min_ohm, fact.rules[1].max_ohm) == (27.0, 27.0)


# --- a maximum, capacitors together, an inductor, a pull-up to the board's
# --- rail, and rules for one configuration


def _supplied(nets):
    """The same nets with U1's supply pins typed as its symbol would, so
    that VIN, V3V3 and GND are supply nets."""
    from dataclasses import replace

    kinds = {PINS["IN"]: "power_in", PINS["GND"]: "power_in", PINS["OUT"]: "power_out"}
    return [
        replace(
            net,
            types=tuple(
                sorted(
                    ("U1", pin, kinds[pin])
                    for ref, pin in net.nodes
                    if ref == "U1" and pin in kinds
                )
            ),
        )
        for net in nets
    ]


LIMITED = _with(
    'pins = ["OUT"]\ncap = { min_uf = 1.0, max_uf = 22, to = "GND" }\n'
    'why = "C_OUT 1 uF to 22 uF, p5"\n'
)


@pytest.mark.parametrize(
    "fitted, passes",
    [(["10uF"], True), (["22uF"], True), (["47uF"], False), (["10uF", "22uF"], False)],
)
def test_a_capacitance_maximum_counts_every_capacitor_on_the_net(
    tmp_path, fitted, passes
):
    """An output a regulator is only stable into up to 22 uF: two
    capacitors of 10 and 22 are 32, whichever is the 'output capacitor'."""
    extra = [(f"C{9 + i}", v, "V3V3", "GND") for i, v in enumerate(fitted[1:])]
    nets, values = _circuit(c_out=fitted[0], extra=extra)
    r = _run(tmp_path, nets, values, LIMITED)
    assert (r.status == "pass") is passes, [f.detail for f in r.findings]
    if not passes:
        (f,) = r.findings
        assert f.key == "U1:4:cap-max"
        assert "may have at most 22 uF" in f.detail and "p5" in f.detail


TOGETHER = _with(
    'pins = ["IN"]\ncap = { min_uf = 2.7, to = "GND", together = true }\n'
    'why = "2.7 uF effective on the supply, p150"\n'
)


def test_a_minimum_can_be_met_by_capacitors_together(tmp_path):
    nets, values = _circuit(c_in="1uF", extra=[("C9", "2.2uF", "VIN", "GND")])
    assert _run(tmp_path, nets, values, TOGETHER).status == "pass"
    nets, values = _circuit(c_in="1uF", extra=[("C9", "100nF", "VIN", "GND")])
    (f,) = _run(tmp_path, nets, values, TOGETHER).findings
    assert f.key == "U1:1:cap"
    assert "needs at least 2.7 uF" in f.detail
    assert "from its capacitors together, and has 1.1 uF" in f.detail


def test_without_together_one_capacitor_must_meet_the_minimum(tmp_path):
    alone = {"ACME__REG33": TOGETHER["ACME__REG33"].replace(", together = true", "")}
    nets, values = _circuit(c_in="1uF", extra=[("C9", "2.2uF", "VIN", "GND")])
    assert [f.key for f in _run(tmp_path, nets, values, alone).findings] == ["U1:1:cap"]


COIL = _with(
    'pins = ["OUT"]\ninductor = { to = "IN", min_uh = 3.3, max_uh = 3.3 }\n'
    'why = "3.3 uH from the switch pin, p410"\n'
)


def test_an_inductor_on_a_pin(tmp_path):
    nets, values = _circuit(extra=[("L1", "3.3uH", "V3V3", "VIN")])
    assert _run(tmp_path, nets, values, COIL).status == "pass"

    (f,) = _run(tmp_path, *_circuit(), COIL).findings
    assert f.key == "U1:4:inductor"
    assert "has no inductor to VIN, the net of pin IN" in f.detail

    nets, values = _circuit(extra=[("L1", "10uH", "V3V3", "VIN")])
    (f,) = _run(tmp_path, nets, values, COIL).findings
    assert f.key == "U1:4:inductor-value"
    assert "needs an inductor of 3.3 uH to VIN" in f.detail and "L1 (10 uH)" in f.detail

    # A resistor there is not an inductor.
    nets, values = _circuit(extra=[("R9", "0R", "V3V3", "VIN")])
    assert [f.key for f in _run(tmp_path, nets, values, COIL).findings] == [
        "U1:4:inductor"
    ]


def test_an_inductor_rule_can_leave_the_value_to_the_review(tmp_path):
    fact = _with('pins = ["OUT"]\ninductor = { to = "IN" }\nwhy = "p13"\n')
    nets, values = _circuit(extra=[("L1", "anything", "V3V3", "VIN")])
    assert _run(tmp_path, nets, values, fact).status == "pass"


@pytest.mark.parametrize(
    "value, uh",
    [("3.3uH", 3.3), ("3u3", 3.3), ("470nH", 0.47), ("10 µH 2A", 10), ("1mH", 1000)],
)
def test_an_inductors_value_is_read_as_microhenries(value, uh):
    from kforge.gates.sch_datasheet import inductance_uh

    assert inductance_uh(value) == pytest.approx(uh)


@pytest.mark.parametrize("value", ["DNP", "", None, "27R", "3.3"])
def test_what_is_not_an_inductance_is_not_guessed(value):
    from kforge.gates.sch_datasheet import inductance_uh

    assert inductance_uh(value) is None


PULLED_UP = _with(
    'pins = ["EN"]\npullup = { ground = "GND", min_ohm = 1000, max_ohm = 10000 }\n'
    'why = "open-drain: a pull-up to the bus rail, p10"\n'
)


def test_a_pull_up_goes_to_a_supply_the_fact_cannot_name(tmp_path):
    """An I2C line is pulled up to the host's rail, which is the board's
    and not a pin of this part. Any net a part takes power from will do."""
    nets, values = _circuit(en="EN", extra=[("R1", "4k7", "EN", "V3V3")])
    assert _run(tmp_path, _supplied(nets), values, PULLED_UP).status == "pass"


def test_a_resistor_to_ground_is_not_a_pull_up(tmp_path):
    nets, values = _circuit(en="EN", extra=[("R1", "4k7", "EN", "GND")])
    (f,) = _run(tmp_path, _supplied(nets), values, PULLED_UP).findings
    assert f.key == "U1:3:pullup"
    assert "no resistor from it to a supply net" in f.detail and "p10" in f.detail


def test_a_resistor_to_another_signal_is_not_a_pull_up(tmp_path):
    nets, values = _circuit(en="EN", extra=[("R1", "4k7", "EN", "OTHER")])
    nets.append(_net("OTHER_FAR", ("J1", "4")))
    (f,) = _run(tmp_path, _supplied(nets), values, PULLED_UP).findings
    assert f.key == "U1:3:pullup"
    assert "R1 to OTHER goes to a net no part has a power pin on" in f.detail


def test_a_pull_up_of_the_wrong_value_has_its_own_key(tmp_path):
    nets, values = _circuit(en="EN", extra=[("R1", "100k", "EN", "V3V3")])
    (f,) = _run(tmp_path, _supplied(nets), values, PULLED_UP).findings
    assert f.key == "U1:3:pullup-value"
    assert "needs a pull-up of 1 kohm to 10 kohm, and has R1 (100 kohm)" in f.detail


WHEN_TIED = _with(
    'pins = ["EN"]\nwhen = { pin = "MODE", tied = "IN" }\nconnected = true\n'
    'why = "in the mode MODE high selects, EN must be driven, p28"\n'
)


def test_a_rule_for_one_configuration_is_set_aside_on_a_board_not_in_it(tmp_path):
    """MODE tied low: the board is not in the mode the rule is for."""
    nets, values = _circuit(en="unconnected-(U1-EN-Pad3)", mode="GND")
    r = _run(tmp_path, nets, values, WHEN_TIED)
    assert r.status == "pass"
    assert r.evidence.endswith(
        "0 rule(s); 1 more set aside as for a configuration this board is not in"
    )


def test_a_rule_for_one_configuration_holds_on_a_board_in_it(tmp_path):
    nets, values = _circuit(en="unconnected-(U1-EN-Pad3)", mode="VIN")
    r = _run(tmp_path, nets, values, WHEN_TIED)
    assert [f.key for f in r.findings] == ["U1:3:connected"]
    assert "1 rule(s)" in r.evidence and "set aside" not in r.evidence


@pytest.mark.parametrize(
    "en, want, applies",
    [("VIN", "true", True), ("EN_ALONE", "true", False),
     ("VIN", "false", False), ("EN_ALONE", "false", True)],
)  # fmt: skip
def test_a_condition_can_be_that_a_pin_is_connected_or_is_not(
    tmp_path, en, want, applies
):
    # The rule: MODE must be tied to GND, on boards where EN is (not) wired.
    fact = _with(
        f'pins = ["MODE"]\nwhen = {{ pin = "EN", connected = {want} }}\n'
        'tied = "GND"\nwhy = "p9"\n'
    )
    nets, values = _circuit(en=en, mode="VIN")
    r = _run(tmp_path, nets, values, fact)
    assert (r.status == "fail") is applies, r.evidence


def test_a_condition_on_a_pin_the_symbol_lacks_is_said_not_skipped(tmp_path):
    fact = _with(
        'pins = ["EN"]\nwhen = { pin = "NOPE", tied = "IN" }\nconnected = true\n'
        'why = "p28"\n'
    )
    (f,) = _run(tmp_path, *_circuit(), fact).findings
    assert f.key == "U1:NOPE:when"
    assert "The rule was not checked" in f.detail


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        ('cap = { min_uf = 1, max_uf = 0.5, to = "GND" }', "max_uf is a number, at least min_uf"),
        ('cap = { min_uf = 1, to = "GND", together = false }', "together = true"),
        ('cap = { min_uf = 1, to = "GND", total = true }', "write cap ="),
        ('inductor = { min_uh = 3.3 }', 'needs to = "PIN"'),
        ('inductor = { to = "IN", min_uh = 5, max_uh = 3 }', "min_uh is above max_uh"),
        ('inductor = { to = "IN", ohm = 5 }', "unknown key"),
        ('pullup = { to = "GND" }', 'pullup needs ground = "PIN"'),
        ('pullup = { ground = "GND", min_ohm = -1 }', "resistance in ohms"),
        ('connected = true\nwhen = { pin = "EN" }', "write when ="),
        ('connected = true\nwhen = { pin = "EN", tied = "IN", connected = true }', "write when ="),
        ('connected = true\nwhen = { tied = "IN" }', "write when ="),
        ('connected = true\nwhen = "EN"', "write when ="),
    ],
)  # fmt: skip
def test_a_new_rule_that_cannot_be_read_one_way_is_refused(tmp_path, rule, message):
    text = _with(f'pins = ["OUT"]\n{rule}\nwhy = "p1"\n')["ACME__REG33"]
    with pytest.raises(ForgeError, match=message):
        read_part_fact(_fact_file(tmp_path, text))


def test_a_netlist_keeps_each_pins_type():
    from kforge.model.from_netlist import parse_netlist

    nets = parse_netlist(
        '(export (nets (net (code "1") (name "/V3V3")'
        ' (node (ref "U1") (pin "5") (pinfunction "OUT") (pintype "power_out"))'
        ' (node (ref "U2") (pin "1") (pintype "power_in+no_connect"))'
        ' (node (ref "R1") (pin "2") (pintype "passive")))))'
    )
    assert nets["V3V3"].types == (
        ("R1", "2", "passive"),
        ("U1", "5", "power_out"),
        ("U2", "1", "power_in"),
    )


# DC bias: a rule that asks for capacitance after derating, and the curve of
# the capacitor _circuit fits as C2 (C1525), made up for the test: 10 uF at
# 0 V, 4 uF at 3.3 V, 2.5 uF at 5 V.
DERATED = _with(
    'pins = ["OUT"]\ncap = { min_uf = 4.7, effective_uf = 4.0, to = "GND" }\n'
    'why = "C_OUT 4 uF effective after derating, p19"\n'
)
CURVE = """manufacturer = "ACME"
mpn = "CAP106"
lcsc = "C1525"
source = "ACME CAP106 DC-bias curve, 25 C"
verified_on = "2026-12-17"
points = [[0, 10.0], [3.3, 4.0], [5.0, 2.5]]
"""
VOLTS = "[nets.V3V3]\nvolts = VOUT\n[nets.GND]\nvolts = 0\n"


def _derated(
    tmp_path, *, c_out="10uF", vout="3.3", curve=CURVE, volts=VOLTS, overrides=()
):
    if curve is not None:
        folder = tmp_path / "kforge.facts" / "bias"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ACME__CAP106.toml").write_text(curve)
    if volts is not None:
        (tmp_path / "kforge.toml").write_text(volts.replace("VOUT", vout))
    nets, values = _circuit(c_out=c_out)
    return _run(tmp_path, nets, values, DERATED, overrides=overrides)


def test_a_capacitor_is_counted_at_what_it_keeps_under_dc_bias(tmp_path):
    r = _derated(tmp_path)
    assert r.status == "pass", [f.detail for f in r.findings]
    assert r.evidence.endswith("; 1 capacitor(s) derated for DC bias")

    r = _derated(tmp_path, vout="5")
    (f,) = r.findings
    assert f.key == "U1:4:cap"
    assert "at least 4.7 uF, with at least 4 uF left at 5 V after DC bias" in f.detail
    assert "10 uF, 2.5 uF left at 5 V" in f.detail
    assert "C_OUT 4 uF effective after derating, p19" in f.detail


def test_the_curve_is_read_between_its_points(tmp_path):
    # Half-way from 3.3 V to 5 V: 3.25 uF, short of 4.
    (f,) = _derated(tmp_path, vout="4.15").findings
    assert "3.2 uF left at 4.15 V" in f.detail


def test_a_derated_rule_still_asks_for_its_nominal_minimum(tmp_path):
    # 4.3 uF keeps all of it at 0 V, above the 4 uF effective, and is still
    # under the 4.7 uF nominal minimum.
    curve = CURVE.replace("10.0", "4.3")
    (f,) = _derated(tmp_path, c_out="4.3uF", curve=curve, vout="0").findings
    assert f.key == "U1:4:cap"
    assert "needs a capacitor of its own, at least 4.7 uF," in f.detail


def test_a_net_without_a_declared_voltage_is_named_and_can_be_accepted(tmp_path):
    r = _derated(tmp_path, volts="[nets.GND]\nvolts = 0\n")
    assert [f.key for f in r.findings] == ["volts:V3V3"]
    assert '[nets."V3V3"] volts = N' in r.findings[0].detail
    assert "Whether the rule is met turns on it" in r.findings[0].detail
    why = Override(
        gate="SCH-DATASHEET", key="volts:V3V3", because="bench-measured, rev A",
        date="2026-12-17",
    )  # fmt: skip
    r = _derated(tmp_path, volts="[nets.GND]\nvolts = 0\n", overrides=[why])
    assert r.status == "pass" and [f.key for f in r.accepted] == ["volts:V3V3"]


def test_a_capacitor_finds_its_curve_by_maker_and_mpn(tmp_path):
    """C2 with no LCSC number, named by its maker and MPN, is derated."""
    folder = tmp_path / "kforge.facts" / "bias"
    folder.mkdir(parents=True)
    (folder / "ACME__CAP106.toml").write_text(CURVE)
    (tmp_path / "kforge.toml").write_text(VOLTS.replace("VOUT", "3.3"))
    nets, values = _circuit(c_out="10uF")
    values["C2"] = ("10uF", None, "ACME", "CAP106")
    r = _run(tmp_path, nets, values, DERATED)
    assert r.status == "pass", [f.detail for f in r.findings]
    assert r.evidence.endswith("; 1 capacitor(s) derated for DC bias")


def test_a_capacitor_whose_mpn_disagrees_with_its_curve_is_said(tmp_path):
    folder = tmp_path / "kforge.facts" / "bias"
    folder.mkdir(parents=True)
    (folder / "ACME__CAP106.toml").write_text(CURVE)
    (tmp_path / "kforge.toml").write_text(VOLTS.replace("VOUT", "3.3"))
    nets, values = _circuit(c_out="10uF")
    values["C2"] = ("10uF", "C1525", None, "CAP999")
    r = _run(tmp_path, nets, values, DERATED)
    assert [f.key for f in r.findings] == ["identity:bias:C2"]
    assert "its MPN is CAP999" in r.findings[0].detail


def test_a_capacitor_without_a_curve_is_named(tmp_path):
    r = _derated(tmp_path, curve=None)
    assert [f.key for f in r.findings] == ["bias:C1525"]
    assert "C2 (C1525) has no DC-bias curve fact" in r.findings[0].detail
    assert (
        'kforge.facts/bias/<MAKER>__<MPN>.toml, with lcsc = "C1525"'
        in r.findings[0].detail
    )


def test_a_curve_that_stops_short_of_the_voltage_is_not_extended(tmp_path):
    r = _derated(tmp_path, vout="6.3")
    assert [f.key for f in r.findings] == ["bias:C1525"]
    assert "up to 6.3 V" in r.findings[0].detail
    assert "stops at 5 V" in r.findings[0].detail


def test_a_nominal_rule_asks_for_no_voltage_or_curve(tmp_path):
    # REGULATOR's rules have no effective_uf, and there is no kforge.toml.
    nets, values = _circuit(c_out="1uF")
    r = _run(tmp_path, nets, values)
    assert r.status == "pass" and "derated" not in r.evidence


def test_capacitors_together_are_derated_one_by_one(tmp_path):
    together = _with(
        'pins = ["OUT"]\ncap = { min_uf = 4.7, effective_uf = 6.0, to = "GND", '
        'together = true }\nwhy = "6 uF effective on the supply, p150"\n'
    )
    folder = tmp_path / "kforge.facts" / "bias"
    folder.mkdir(parents=True)
    (folder / "ACME__CAP106.toml").write_text(CURVE)
    (folder / "ACME__CAP107.toml").write_text(
        CURVE.replace("C1525", "C25804")
        .replace('"CAP106"', '"CAP107"')
        .replace("4.0]", "3.0]")
    )
    (tmp_path / "kforge.toml").write_text(VOLTS.replace("VOUT", "3.3"))
    # 4 uF and 3 uF left: 7 together, enough. One alone is not.
    nets, values = _circuit(c_out="10uF", extra=[("C9", "10uF", "V3V3", "GND")])
    assert _run(tmp_path, nets, values, together).status == "pass"
    nets, values = _circuit(c_out="10uF")
    (f,) = _run(tmp_path, nets, values, together).findings
    assert "needs at least 6 uF left at 3.3 V after DC bias" in f.detail
    assert "has 10 uF, 4 uF left at 3.3 V" in f.detail


def test_a_repo_s_curve_that_shadows_a_shipped_one_says_so(tmp_path, monkeypatch):
    from kforge import facts

    shipped = tmp_path / "shipped"
    (shipped / "bias").mkdir(parents=True)
    (shipped / "bias" / "ACME__CAP106.toml").write_text(CURVE)
    monkeypatch.setattr(facts, "_root", lambda: shipped)
    repo = tmp_path / "repo"
    repo.mkdir()
    r = _derated(repo, curve=CURVE.replace("4.0]", "5.0]"))
    assert [f.key for f in r.findings] == ["fact:bias:ACME__CAP106"]
    assert "The repo's is being used" in r.findings[0].detail


def test_a_capacitor_without_a_curve_that_cannot_decide_the_rule_is_let_be(tmp_path):
    # C9, a 100 nF decoupler with no curve, sits beside C2: C2 meets the
    # rule on its own, and C9 could not meet it.
    folder = tmp_path / "kforge.facts" / "bias"
    folder.mkdir(parents=True)
    (folder / "ACME__CAP106.toml").write_text(CURVE)
    (tmp_path / "kforge.toml").write_text(VOLTS.replace("VOUT", "3.3"))
    nets, values = _circuit(c_out="10uF", extra=[("C9", "100nF", "V3V3", "GND")])
    r = _run(tmp_path, nets, values, DERATED)
    assert r.status == "pass", [f.detail for f in r.findings]


def test_a_capacitor_too_small_even_at_its_marked_value_is_short_not_unknown(tmp_path):
    # 3.3 uF with no curve can never keep the 4.7 uF nominal minimum.
    r = _derated(tmp_path, c_out="3.3uF", curve=None)
    assert [f.key for f in r.findings] == ["U1:4:cap"]


def test_a_nominal_rule_and_a_derated_rule_share_capacitors_so_both_are_met(tmp_path):
    # MRBP's V3V3: the RP2350 asks for 4.7 uF nominal, the TPS7A02 for 1 uF
    # with 0.5 uF left. A 4.7 uF that keeps 1.7 uF and a 1 uF that keeps
    # 0.73 uF serve both, the large one to the nominal rule.
    two = _with(
        'pins = ["OUT"]\ncap = { min_uf = 1.0, effective_uf = 0.5, to = "GND" }\n'
        'why = "0.5 uF effective, p3"\n\n[[require]]\npins = ["OUT"]\n'
        'cap = { min_uf = 4.7, to = "GND" }\nwhy = "4.7 uF, p401"\n'
    )
    folder = tmp_path / "kforge.facts" / "bias"
    folder.mkdir(parents=True)
    (folder / "ACME__CAP106.toml").write_text(
        CURVE.replace("10.0", "1.0").replace("4.0]", "0.73]").replace("2.5]", "0.55]")
    )
    (folder / "ACME__CAP107.toml").write_text(
        CURVE.replace("C1525", "C25804")
        .replace('"CAP106"', '"CAP107"')
        .replace("10.0", "4.7")
        .replace("4.0]", "1.7]")
        .replace("2.5]", "1.0]")
    )
    (tmp_path / "kforge.toml").write_text(VOLTS.replace("VOUT", "3.3"))
    nets, values = _circuit(c_out="1uF", extra=[("C9", "4.7uF", "V3V3", "GND")])
    r = _run(tmp_path, nets, values, two)
    assert r.status == "pass", [f.detail for f in r.findings]


# --- held: a pin whose own pull lets go must never be left floating

HELD = REGULATOR.replace(
    'pins = ["EN"]\nconnected = true\nwhy = "EN has no internal pull, p12"',
    'pins = ["EN"]\nheld = { to = "GND" }\nwhy = "the EN pulldown lets go once EN has been high, p19"',
)


def _held(tmp_path, en_net, extra_nets=(), values=()):
    """U1 with its EN on `en_net`, a list of (ref, pin, type) nodes; the
    other pins wired as the datasheet asks. Types as a symbol gives them."""

    def net(name, *typed):
        nodes = tuple(sorted((r, p) for r, p, _ in typed))
        types = tuple(sorted((r, p, t) for r, p, t in typed if t))
        names = {("U1", PINS[n]): n for n in PINS if ("U1", PINS[n]) in nodes}
        functions = tuple(sorted((r, p, n) for (r, p), n in names.items()))
        return Net(name=name, nodes=nodes, functions=functions, types=types)

    typed = {
        "VIN": [("U1", "1", "power_in"), ("C1", "1", "passive"), ("J1", "1", "passive")],
        "GND": [("U1", "2", "power_in"), ("U1", "5", "input"), ("C1", "2", "passive"),
                ("C2", "2", "passive"), ("J1", "2", "passive")],
        "V3V3": [("U1", "4", "power_out"), ("C2", "1", "passive")],
        "EN": [("U1", "3", "input"), *en_net],
    }  # fmt: skip
    for name, more in extra_nets:
        typed.setdefault(name, []).extend(more)
    nets = [net(name, *nodes) for name, nodes in typed.items()]
    parts = {"U1": ("REG33", "C100001"), "C1": ("1uF", "C1525"),
             "C2": ("1uF", "C1525"), **dict(values)}  # fmt: skip
    return _run(tmp_path, nets, parts, facts={"ACME__REG33": HELD})


def test_an_enable_only_a_switch_reaches_is_not_held(tmp_path):
    """TPS7A02 on a built board: a switch from VIN to EN, no pulldown, and
    the rail stayed up for seconds after the switch opened."""
    r = _held(tmp_path, [("SW1", "1", "passive")],
              [("VIN", [("SW1", "2", "passive")])])  # fmt: skip
    assert [f.key for f in r.findings] == ["U1:3:held"]
    assert "SW1.1" in r.findings[0].detail and "p19" in r.findings[0].detail


def test_a_pulldown_holds_it(tmp_path):
    r = _held(tmp_path, [("SW1", "1", "passive"), ("R1", "1", "passive")],
              [("GND", [("R1", "2", "passive")])], {"R1": ("1M", "C26083")})  # fmt: skip
    assert r.status == "pass", [f.detail for f in r.findings]


def test_a_driving_pin_holds_it(tmp_path):
    r = _held(tmp_path, [("U2", "7", "bidirectional")])
    assert r.status == "pass", [f.detail for f in r.findings]


def test_a_resistor_to_a_driven_net_holds_it(tmp_path):
    r = _held(tmp_path, [("R1", "1", "passive")],
              [("GPIO", [("R1", "2", "passive"), ("U2", "7", "output")])],
              {"R1": ("1k", "C11702")})  # fmt: skip
    assert r.status == "pass", [f.detail for f in r.findings]


def test_a_resistor_to_a_switch_does_not_hold_it(tmp_path):
    r = _held(tmp_path, [("R1", "1", "passive")],
              [("SWN", [("R1", "2", "passive"), ("SW1", "1", "passive")])],
              {"R1": ("1k", "C11702")})  # fmt: skip
    assert [f.key for f in r.findings] == ["U1:3:held"]


def test_an_enable_tied_to_a_supply_is_held(tmp_path):
    """Always on: EN tied to IN, as section 7.3.4 suggests."""
    r = _held(tmp_path, [("U3", "1", "power_in")])
    assert r.status == "pass", [f.detail for f in r.findings]


def test_an_enable_wired_to_nothing_is_not_held(tmp_path):
    r = _held(tmp_path, [])
    assert [f.key for f in r.findings] == ["U1:3:held"]
    assert "connected to nothing" in r.findings[0].detail


def test_a_held_rule_names_only_its_pin(tmp_path):
    bad = HELD.replace('held = { to = "GND" }', 'held = { to = "GND", max_ohm = 1 }')
    with pytest.raises(ForgeError, match="held"):
        read_part_fact(_fact_file(tmp_path, bad))


def test_a_reference_with_an_underscore_keeps_its_class(tmp_path):
    """theEYE names its parts C_IN1, R_USBDM1, U_MCU1: SCH-DATASHEET read
    C_IN as the prefix, saw no capacitor anywhere, and failed every
    decoupling rule on the board."""
    nets, values = _circuit()
    rename = {"C1": "C_IN1", "C2": "C_OUT1", "U1": "U_REG1"}
    nets = [
        Net(
            name=n.name,
            nodes=tuple(sorted((rename.get(r, r), p) for r, p in n.nodes)),
            functions=tuple(
                sorted((rename.get(r, r), p, f) for r, p, f in n.functions)
            ),
        )
        for n in nets
    ]
    values = {rename.get(r, r): v for r, v in values.items()}
    r = _run(tmp_path, nets, values)
    assert r.status == "pass", [f.detail for f in r.findings]
    assert "1 part(s) to check" in r.evidence
