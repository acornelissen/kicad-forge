"""The clearance rules of a board's .kicad_dru, as far as kforge reads them.

KiCad's custom rules are a small language: each rule has a condition over
two items, A and B, and constraints. kforge reads the rules with a
`clearance` constraint, and of the condition language only what the boards
it was proven on use:

  * A.NetName, A.NetClass, A.Type and A.Reference (and B's), compared with
    == or != to a quoted string. Reference is read as the reference of the
    footprint the item belongs to, so it never matches a track or via. As in KiCad, the comparison ignores case and the string
    may hold * and ? wildcards.
  * A.memberOfFootprint('U3'), a reference with * and ? wildcards.
  * && || ! and parentheses.
  * A (layer ...) clause of outer, inner or one copper layer's name.

Anything else is refused, naming the rule: a check that read some of the
rules and not others could pass a pad a rule it skipped walls in.

KiCad tries each rule both ways round, A as the first item and as the
second, and the last rule in the file that matches wins; that rule's
clearance then stands in place of the net classes'.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.sexpr import Node, parse

_PROPS = {
    "netname": "net",
    "netclass": "netclass",
    "type": "type",
    "reference": "footprint",
}
# What the wider reader (read_constraints) reads besides: a pad's type as
# KiCad names it ("SMD", "Through-hole", "NPTH, mechanical", ...).
_WIDE_PROPS = {**_PROPS, "pad_type": "pad_type"}


@dataclass(frozen=True)
class Item:
    """One side of a clearance: a track, via, pad or zone, its net, that
    net's class, and the reference of the footprint it belongs to."""

    type: str
    net: str | None = None
    netclass: str | None = None
    footprint: str | None = None


@dataclass(frozen=True)
class ClearanceRule:
    name: str
    clearance_mm: float
    test: object  # the parsed condition, or None for a rule with none
    layers: str | None = None  # "outer", "inner" or a layer name

    def applies_on(self, layer: str) -> bool:
        if self.layers is None:
            return True
        if self.layers == "outer":
            return layer in ("F.Cu", "B.Cu")
        if self.layers == "inner":
            return layer.startswith("In")
        return self.layers.lower() == layer.lower()

    def matches(self, a: Item, b: Item) -> bool:
        if self.test is None:
            return True
        return _eval(self.test, a, b) or _eval(self.test, b, a)


class Rules:
    """A board's clearance rules, in file order."""

    def __init__(self, rules: list[ClearanceRule]):
        self.rules = rules

    def clearance(self, a: Item, b: Item, layer: str) -> float | None:
        """The clearance the last matching rule sets between a and b on
        layer, or None when no rule matches and the net classes decide."""
        for rule in reversed(self.rules):
            if rule.applies_on(layer) and rule.matches(a, b):
                return rule.clearance_mm
        return None

    def __bool__(self) -> bool:
        return bool(self.rules)


def load_rules(path: Path) -> Rules:
    """The clearance rules of the .kicad_dru at `path`; none if there is no
    such file. Raises ForgeError naming a rule kforge cannot read."""
    if not path.is_file():
        return Rules([])
    return read_rules(path.read_text())


def read_rules(text: str) -> Rules:
    # A .kicad_dru is a run of top-level forms, not one: wrap it.
    try:
        root = parse(f"(dru {text})")
    except ForgeError as e:
        raise ForgeError(f"the .kicad_dru could not be read: {e}") from None
    out = []
    for rule in root.all("rule"):
        name = rule.atom() if rule.atoms() else "(unnamed)"
        clearance = [
            c for c in rule.all("constraint") if c.atoms() and c.atom() == "clearance"
        ]
        if not clearance:
            continue
        mm = _min_mm(clearance[-1], name)
        cond = rule.first("condition")
        test = None
        if cond is not None and cond.atoms():
            try:
                test = _Parser(cond.atom()).parse()
            except _Unsupported as e:
                raise ForgeError(
                    f".kicad_dru rule {name!r}: kforge cannot read {e} in its "
                    f"condition {cond.atom()!r}, so it cannot say what the rule "
                    "keeps clear"
                ) from None
        out.append(ClearanceRule(name, mm, test, _layer(rule, name)))
    return Rules(out)


def _min_mm(constraint: Node, name: str) -> float:
    m = constraint.first("min")
    if m is None or not m.atoms():
        raise ForgeError(f".kicad_dru rule {name!r}: its clearance has no (min ...)")
    value = m.atom().strip()
    match = re.fullmatch(r"([0-9.]+)\s*(mm|mil|in)?", value)
    if not match:
        raise ForgeError(f".kicad_dru rule {name!r}: kforge cannot read {value!r}")
    n = float(match.group(1))
    return {"mil": n * 0.0254, "in": n * 25.4}.get(match.group(2) or "mm", n)


def _layer(rule: Node, name: str) -> str | None:
    layer = rule.first("layer")
    if layer is None:
        return None
    if len(layer.atoms()) != 1:
        raise ForgeError(f".kicad_dru rule {name!r}: kforge reads one layer clause")
    value = layer.atom()
    if value in ("outer", "inner") or value.endswith(".Cu"):
        return value
    raise ForgeError(f".kicad_dru rule {name!r}: kforge cannot read layer {value!r}")


class _Unsupported(Exception):
    pass


_TOKEN = re.compile(
    r"\s*(?:(?P<str>'[^']*'|\"[^\"]*\")|(?P<op>&&|\|\||==|!=|!|\(|\)|\.|,)"
    r"|(?P<word>[A-Za-z_][A-Za-z0-9_]*))"
)


class _Parser:
    """A recursive-descent parser for the part of the condition language
    kforge reads. The tree: ("or", l, r), ("and", l, r), ("not", x),
    ("cmp", side, prop, op, pattern), ("member", side, pattern), and with
    `wide` also A.Pad_Type and ("courtyard", side, pattern) for
    A.intersectsCourtyard('U3')."""

    def __init__(self, text: str, wide: bool = False):
        self.wide = wide
        self.tokens = []
        pos = 0
        text = text.strip()
        while pos < len(text):
            m = _TOKEN.match(text, pos)
            if not m or m.end() == pos:
                raise _Unsupported(repr(text[pos:].strip()[:20]))
            kind = m.lastgroup
            if kind is None:
                raise _Unsupported(repr(text[pos:].strip()[:20]))
            self.tokens.append((kind, m.group(kind)))
            pos = m.end()
            while pos < len(text) and text[pos].isspace():
                pos += 1
        self.i = 0

    def _peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def _take(self, value=None):
        tok = self._peek()
        if tok[0] is None or (value is not None and tok[1] != value):
            raise _Unsupported(f"{value or 'more'} where it has {tok[1]!r}")
        self.i += 1
        return tok

    def parse(self):
        tree = self._or()
        if self.i != len(self.tokens):
            raise _Unsupported(repr(self._peek()[1]))
        return tree

    def _or(self):
        left = self._and()
        while self._peek()[1] == "||":
            self._take()
            left = ("or", left, self._and())
        return left

    def _and(self):
        left = self._not()
        while self._peek()[1] == "&&":
            self._take()
            left = ("and", left, self._not())
        return left

    def _not(self):
        if self._peek()[1] == "!":
            self._take()
            return ("not", self._not())
        if self._peek()[1] == "(":
            self._take()
            inner = self._or()
            self._take(")")
            return inner
        return self._term()

    def _term(self):
        kind, side = self._take()
        if kind != "word" or side not in ("A", "B"):
            raise _Unsupported(repr(side))
        self._take(".")
        kind, prop = self._take()
        if kind != "word":
            raise _Unsupported(repr(prop))
        if prop.lower() == "memberoffootprint":
            self._take("(")
            kind, arg = self._take()
            if kind != "str":
                raise _Unsupported(f"memberOfFootprint({arg})")
            pattern = arg[1:-1]
            if ":" in pattern or "$" in pattern:
                raise _Unsupported(f"memberOfFootprint({arg})")
            self._take(")")
            return ("member", side, pattern)
        if self.wide and prop.lower() == "intersectscourtyard":
            self._take("(")
            kind, arg = self._take()
            if kind != "str" or ":" in arg or "$" in arg:
                raise _Unsupported(f"intersectsCourtyard({arg})")
            self._take(")")
            return ("courtyard", side, arg[1:-1])
        props = _WIDE_PROPS if self.wide else _PROPS
        if prop.lower() not in props:
            raise _Unsupported(f"{side}.{prop}")
        kind, op = self._take()
        if op not in ("==", "!="):
            raise _Unsupported(f"{side}.{prop} {op}")
        kind, value = self._take()
        if kind != "str":
            raise _Unsupported(f"{side}.{prop} {op} {value}")
        return ("cmp", side, props[prop.lower()], op, value[1:-1])


def _like(value: str | None, pattern: str) -> bool:
    return value is not None and fnmatch.fnmatchcase(value.lower(), pattern.lower())


def _eval(tree, a: Item, b: Item) -> bool:
    op = tree[0]
    if op == "or":
        return _eval(tree[1], a, b) or _eval(tree[2], a, b)
    if op == "and":
        return _eval(tree[1], a, b) and _eval(tree[2], a, b)
    if op == "not":
        return not _eval(tree[1], a, b)
    item = a if tree[1] == "A" else b
    if op == "member":
        return _like(item.footprint, tree[2])
    _, _, prop, cmp, pattern = tree
    same = _like(getattr(item, prop), pattern)
    return same if cmp == "==" else not same


# --- every constraint that keeps copper apart, read three-valued
#
# KiCad's DRC asks other constraints of a pair than clearance: hole_clearance
# from a hole, edge_clearance from the board edge, physical_clearance between
# any two items whatever their nets, hole_to_hole between two drilled holes.
# kforge.board.clearance reads them all here, with a wider condition
# language. Where kforge cannot settle a term for a pair (whether a track
# crosses a courtyard, say), the term is unknown rather than false, and the
# caller decides what an unknown rule means.

# The constraints kforge.board.clearance evaluates. A rule with any other
# constraint of these concerns is refused: disallow rules decide where
# copper may go, which kforge does not read.
CLEARANCE_KINDS = (
    "clearance",
    "hole_clearance",
    "edge_clearance",
    "physical_clearance",
    "physical_hole_clearance",
    "hole_to_hole",
)


@dataclass(frozen=True)
class Constraint:
    """One constraint of one rule: its kind, its minimum, the rule's parsed
    condition (None for none) and layer clause."""

    rule: str
    kind: str
    min_nm: int
    test: object
    layers: str | None = None

    def applies_on(self, layer: str | None) -> bool:
        """On `layer`; None is KiCad's UNDEFINED_LAYER (the edge check),
        on which a rule's layer clause is not tested."""
        if layer is None:
            return True
        return ClearanceRule(self.rule, 0.0, None, self.layers).applies_on(layer)


def read_constraints(text: str) -> list[Constraint]:
    """Every constraint of CLEARANCE_KINDS in a .kicad_dru, in file order.
    Raises ForgeError naming a rule kforge cannot read: a condition outside
    the wider language, a disallow constraint, or a severity of ignore on a
    constraint it reads (which turns KiCad's check off)."""
    out = []
    for rule in _parse(text).all("rule"):
        name = rule.atom() if rule.atoms() else "(unnamed)"
        kinds = [c.atom() for c in rule.all("constraint") if c.atoms()]
        if "disallow" in kinds:
            raise ForgeError(
                f".kicad_dru rule {name!r} disallows items, which kforge does "
                "not read, so it cannot say where copper may go"
            )
        mine = [
            c
            for c in rule.all("constraint")
            if c.atoms() and c.atom() in CLEARANCE_KINDS
        ]
        if not mine:
            continue
        severity = rule.first("severity")
        if severity is not None and severity.atoms()[:1] == ["ignore"]:
            raise ForgeError(
                f".kicad_dru rule {name!r} turns a clearance check off "
                "(severity ignore), which kforge does not read"
            )
        cond = rule.first("condition")
        test = None
        if cond is not None and cond.atoms():
            try:
                test = _Parser(cond.atom(), wide=True).parse()
            except _Unsupported as e:
                raise ForgeError(
                    f".kicad_dru rule {name!r}: kforge cannot read {e} in its "
                    f"condition {cond.atom()!r}, so it cannot say what the rule "
                    "keeps clear"
                ) from None
        layers = _layer(rule, name)
        for c in mine:
            if c.first("min") is None:
                continue  # a rule with no minimum sets none
            mm = _min_mm(c, name)
            out.append(Constraint(name, c.atom(), round(mm * 1e6), test, layers))
    return out


def evaluate(tree, a, b) -> bool | None:
    """A condition for a and b as KiCad evaluates it: true or false, or None
    where kforge cannot tell. a and b answer the condition's properties as
    attributes (net, netclass, type, footprint, pad_type), and
    intersectsCourtyard through a method in_courtyard(pattern) that gives
    True, False or None."""
    op = tree[0]
    if op == "or":
        left, right = evaluate(tree[1], a, b), evaluate(tree[2], a, b)
        if left is True or right is True:
            return True
        return None if left is None or right is None else False
    if op == "and":
        left, right = evaluate(tree[1], a, b), evaluate(tree[2], a, b)
        if left is False or right is False:
            return False
        return None if left is None or right is None else True
    if op == "not":
        inner = evaluate(tree[1], a, b)
        return None if inner is None else not inner
    item = a if tree[1] == "A" else b
    if op == "member":
        return _like(getattr(item, "footprint", None), tree[2])
    if op == "courtyard":
        ask = getattr(item, "in_courtyard", None)
        return ask(tree[2]) if ask is not None else False
    _, _, prop, cmp, pattern = tree
    same = _like(getattr(item, prop, None), pattern)
    return same if cmp == "==" else not same


def matches(test, a, b) -> bool | None:
    """Whether a rule's condition holds for the pair, either way round, as
    KiCad tries it (DRC_RULE_CONDITION::EvaluateFor)."""
    if test is None:
        return True
    first = evaluate(test, a, b)
    if first is True:
        return True
    second = evaluate(test, b, a)
    if second is True:
        return True
    return None if first is None or second is None else False


# --- the floor silkscreen text strokes are held to
#
# A fab house's legend floor is a floor for characters: JLCPCB's
# "Characters width less than 0.15mm will be unidentifiable", PCBWay's
# "Minimum Character Width(Legend)". KiCad 10 held only text to its
# min_text_thickness. KiCad 11 renamed it min_silk_line_width and holds
# every silk line to it, and KiCad's own footprints draw silk at 0.12 mm.
# So kforge states the house's floor as a custom rule that holds text only,
# which KiCad 10 and 11 both read: `text_thickness` is KiCad 11's alias for
# its line_width constraint, and 'Graphic' is every drawn shape (a line,
# arc, rectangle, circle or polygon) in both. Text, text boxes, table cells
# and dimensions stay held. A text box's border is a line KiCad 11 checks
# under the same constraint, so it is held to the floor too.

TEXT_RULE_NAME = "kforge: silkscreen text strokes"
TEXT_RULE_LAYER = "?.Silkscreen"
TEXT_RULE_CONDITION = "A.Type != 'Graphic'"

# The constraints that bound a text stroke: KiCad 10's name and KiCad 11's.
_TEXT_CONSTRAINTS = ("text_thickness", "line_width")
_SILK_LAYERS = ("F.Silkscreen", "B.Silkscreen", "F.SilkS", "B.SilkS")


def text_rule(min_mm: float) -> str:
    """kforge's rule holding silkscreen text strokes to min_mm, as it is
    written into a .kicad_dru."""
    return (
        f'(rule "{TEXT_RULE_NAME}"\n'
        f'  (layer "{TEXT_RULE_LAYER}")\n'
        f'  (condition "{TEXT_RULE_CONDITION}")\n'
        f"  (constraint text_thickness (min {min_mm:g}mm)))\n"
    )


def _text_constraint(rule: Node) -> Node | None:
    for c in rule.all("constraint"):
        if c.atoms() and c.atom() in _TEXT_CONSTRAINTS:
            return c
    return None


def _on_silk(rule: Node) -> bool:
    layer = rule.first("layer")
    if layer is None or not layer.atoms():
        return True
    return any(fnmatch.fnmatch(name, layer.atom()) for name in _SILK_LAYERS)


def _is_kforge_text_rule(rule: Node) -> bool:
    """kforge's rule as kforge writes it: one edited to hold less text no
    longer covers every text on the silkscreen."""
    layer, cond = rule.first("layer"), rule.first("condition")
    return (
        rule.atoms()[:1] == [TEXT_RULE_NAME]
        and layer is not None
        and layer.atoms() == [TEXT_RULE_LAYER]
        and cond is not None
        and cond.atoms() == [TEXT_RULE_CONDITION]
        and rule.first("severity") is None
    )


def _text_min_mm(rule: Node, constraint: Node) -> float:
    """The least a rule lets a text stroke be. A rule with no minimum, or
    one whose severity is ignore, lets it be anything."""
    severity = rule.first("severity")
    if severity is not None and severity.atoms()[:1] == ["ignore"]:
        return 0.0
    if constraint.first("min") is None:
        return 0.0
    name = rule.atom() if rule.atoms() else "(unnamed)"
    return _min_mm(constraint, name)


def kforge_text_rule_mm(text: str) -> float | None:
    """The minimum of kforge's own text rule in this .kicad_dru text, or
    None when it has none."""
    for rule in _parse(text).all("rule"):
        constraint = _text_constraint(rule)
        if constraint is not None and _is_kforge_text_rule(rule):
            return _text_min_mm(rule, constraint)
    return None


def silk_text_floor(
    text: str, project_mm: float | None
) -> tuple[float | None, str | None]:
    """The least stroke any silkscreen text on the board may have, and the
    .kicad_dru rule that allows it (None when it is the project's own
    minimum, project_mm).

    KiCad holds an item to the last custom rule that matches it, else to
    the board setup minimum. kforge's own rule matches every text on the
    silkscreen, so after it only later rules can lower the floor; without
    it, the project's minimum and every custom text rule can. kforge does
    not evaluate their conditions: any rule that might hold some text to
    less is taken to.
    """
    rules = [
        (rule, constraint)
        for rule in _parse(text).all("rule")
        if (constraint := _text_constraint(rule)) is not None
    ]
    ours = [i for i, (rule, _) in enumerate(rules) if _is_kforge_text_rule(rule)]
    if ours:
        rule, constraint = rules[ours[-1]]
        best: tuple[float | None, str | None] = (
            _text_min_mm(rule, constraint),
            TEXT_RULE_NAME,
        )
        rules = rules[ours[-1] + 1 :]
    else:
        best = (project_mm, None)
    for rule, constraint in rules:
        if not _on_silk(rule):
            continue
        mm = _text_min_mm(rule, constraint)
        if best[0] is None or mm < best[0]:
            best = (mm, rule.atom() if rule.atoms() else "(unnamed)")
    return best


def _parse(text: str) -> Node:
    try:
        return parse(f"(dru {text})")
    except ForgeError as e:
        raise ForgeError(f"the .kicad_dru could not be read: {e}") from None
