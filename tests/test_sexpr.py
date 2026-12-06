import pytest

from kforge import ForgeError
from kforge.sexpr import Node, Quoted, dump, parse

SAMPLE = """
(kicad_sch
  (version "20260306")
  (lib_symbols
    (symbol "Device:R"
      (symbol "R_0_1" (pin passive line (at 0 3.81 270)))
      (symbol "R_1_1")))
  (symbol (lib_id "Device:R")
    (property "Reference" "R1")
    (property "Value" "4.7k \\"precision\\"")))
"""


def test_parse_shape():
    root = parse(SAMPLE)
    assert root.head == "kicad_sch"
    assert root.first("version").atom() == "20260306"


def test_all_and_first():
    root = parse(SAMPLE)
    lib = root.first("lib_symbols")
    assert [s.atom() for s in lib.all("symbol")] == ["Device:R"]
    sub = lib.first("symbol").all("symbol")
    assert [s.atom() for s in sub] == ["R_0_1", "R_1_1"]


def test_quoted_string_unescaping():
    root = parse(SAMPLE)
    inst = root.all("symbol")[0]
    props = {p.atom(0): p.atom(1) for p in inst.all("property")}
    assert props["Value"] == '4.7k "precision"'


def test_numbers_stay_strings():
    pin = (
        parse(SAMPLE).first("lib_symbols").first("symbol").first("symbol").first("pin")
    )
    assert pin.first("at").atoms() == ["0", "3.81", "270"]


def test_atom_missing_raises():
    with pytest.raises(ForgeError):
        parse("(a (b))").first("b").atom()


@pytest.mark.parametrize("bad", ["(a", "(a))", "(a) junk", ""])
def test_malformed_raises(bad):
    with pytest.raises(ForgeError):
        parse(bad)


def test_bare_unquoted_atoms():
    n = parse("(pad 1 smd rect)")
    assert n.atoms() == ["1", "smd", "rect"]


def test_quoted_atoms_remember_their_quotes():
    n = parse('(property "Reference" R1 (at 0 1.27 90))')
    assert isinstance(n.atom(0), Quoted)
    assert not isinstance(n.atom(1), Quoted)
    assert n.atom(0) == "Reference"  # still an ordinary str to every caller


def test_dump_round_trips_quoting_and_numbers():
    src = '(pin passive line (at 0 3.81 270) (name "~" (effects (font (size 1.27 1.27)))))'
    out = dump(parse(src))
    assert "(pin passive line" in out
    assert '(name "~"' in out
    assert "(at 0 3.81 270)" in out
    assert parse(out) == parse(src)


def test_dump_escapes_quotes_and_backslashes():
    n = Node("property", [Quoted("Value"), Quoted('4.7k "a\\b"')])
    back = parse(dump(n))
    assert back.atom(1) == '4.7k "a\\b"'


def test_dump_quotes_a_plain_str_that_would_not_survive_bare():
    # A caller building a node by hand passes plain strs; one with a space
    # or a paren would re-parse as several atoms, so dump must quote it.
    n = Node("title", ["two words", "(x)", ""])
    assert parse(dump(n)).atoms() == ["two words", "(x)", ""]


def test_dump_indents_nested_nodes_with_tabs():
    out = dump(parse("(a (b 1) (c (d 2)))"))
    assert out.splitlines() == ["(a", "\t(b 1)", "\t(c", "\t\t(d 2)", "\t)", ")"]


def test_dump_keeps_an_atom_that_follows_a_child():
    src = "(effects (font (size 1 1)) hide)"
    assert parse(dump(parse(src))) == parse(src)


# --- escapes inside quoted strings


def test_backslash_n_is_a_newline_not_the_letter_n():
    """KiCad writes a line break in a field as \\n. Reading it as the letter n
    turned "10V\\nREF" into 10VnREF, and sch render wrote that back into
    every lib_symbols block it copied."""
    assert parse(r'(text "10V\nREF")').atom() == "10V\nREF"


def test_the_other_whitespace_escapes_are_decoded_too():
    assert parse(r'(text "a\tb\rc")').atom() == "a\tb\rc"


def test_an_escaped_quote_or_backslash_is_still_itself():
    assert parse(r'(text "say \"hi\" C:\\lib")').atom() == 'say "hi" C:\\lib'


@pytest.mark.parametrize(
    "value",
    [
        "10V\nREF",
        "tab\there",
        "cr\rhere",
        'quote " and \\ slash',
        "\\n is not a newline",
    ],
)
def test_a_string_survives_being_written_and_read_back(value):
    node = parse('(text "x")')
    node.items[0] = value
    assert parse(dump(node)).atom() == value


def test_the_written_form_keeps_a_newline_on_one_line():
    node = parse('(text "x")')
    node.items[0] = "10V\nREF"
    assert dump(node) == r'(text "10V\nREF")'
