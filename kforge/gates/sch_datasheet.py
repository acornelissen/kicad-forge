"""SCH-DATASHEET: the circuit around each part is what its datasheet asks for.

The other schematic gates prove the circuit is the one that was described.
None of them asks whether it is a circuit that works: a regulator with no
output capacitor passes ERC, matches its golden netlist and oscillates.

A part fact (kforge.facts.parts) writes down what a part's datasheet
requires around it, and this gate holds every board that uses the part to
it. It reads the netlist, so it knows what is connected to what, not where
anything sits: a decoupling capacitor on the right net at the far end of
the board passes here. PCB-PLACE asks where, from the same rules.

Unlike every other gate, its origin is not a bug that shipped. Each finding
cites the datasheet and the page its rule comes from; that requirement is
the finding's origin.

A part with more than two pins that is not a connector, switch or
mechanical part, and has no fact, is a finding: the datasheet has not been
read into a form anyone can check. It can be accepted, with the reason.

A part finds its fact by its Manufacturer and MPN fields, or failing those
by the LCSC number a fact carries (kforge.facts.identity). Fields that find
two facts are refused as unchecked: no override settles which fact holds.
A field that disagrees with the fact the LCSC number found is a finding of
its own (`identity:<ref>`), and the part is checked against that fact.
"""

from __future__ import annotations

import re

from kforge import ForgeError
from kforge.facts import fact_conflicts
from kforge.facts.bias import BiasFact, load_bias_facts
from kforge.facts.identity import FactIndex, fact_filename
from kforge.facts.parts import PartFact, Rule, load_part_facts
from kforge.gates.base import UNCHECKED_KEY, Context, Finding, finish, na, unchecked
from kforge.sch.read import load_hierarchy, to_design

# Reference prefixes of parts whose datasheet asks for nothing around them
# that a netlist could show: connectors, test points, switches, mounting
# hardware and fiducials.
_NOT_CHECKED = ("J", "P", "CN", "X", "TP", "SW", "S", "H", "MH", "FID")

# A reference's class: the letters before its number or an underscore, so
# C_IN1 is a capacitor as C1 is. theEYE names its parts that way, and with
# the underscore read as part of the class no capacitor on it counted.
_PREFIX = re.compile(r"[A-Za-z#]+")
_CAPACITANCE = re.compile(
    r"^\s*(?P<whole>\d+(?:[.,]\d+)?)\s*(?P<unit>[pnuµμm])?(?P<frac>\d+)?\s*[Ff]?(?![A-Za-z0-9])"
)
_TO_UF = {"p": 1e-6, "n": 1e-3, "u": 1.0, "µ": 1.0, "μ": 1.0, "m": 1e3}
# A capacitor's marked value is nominal. One at its requirement counts.
_SLACK = 0.99


def capacitance_uf(value: str | None) -> float | None:
    """A capacitor's Value as microfarads: "100nF", "0.1uF", "4u7", "10µF
    16V". None when it does not start with a capacitance, such as "DNP"."""
    m = _CAPACITANCE.match(value or "")
    if m is None or (m["unit"] is None and m["frac"]):
        return None
    number = m["whole"].replace(",", ".")
    if m["frac"]:  # 4u7 is 4.7 u
        number = f"{number}.{m['frac']}"
    # A bare number is taken as farads, which no board has: not a value.
    if m["unit"] is None:
        return None
    return float(number) * _TO_UF[m["unit"]]


# The ohm sign has two code points: the Greek capital omega and the unit sign.
_OMEGA = "\u03a9\u2126"
_RESISTANCE = re.compile(
    rf"^\s*(?P<whole>\d+(?:[.,]\d+)?)\s*(?P<unit>[RrE{_OMEGA}kKMm])?(?P<frac>\d+)?"
    # Not a letter or digit next, and not the rest of a number: "0.1uF"
    # must not read as 0 ohm by giving up its ".1".
    rf"\s*(?:[R{_OMEGA}]|[Oo]hms?)?(?![A-Za-z0-9]|[.,]\d)"
)
_TO_OHM = {"k": 1e3, "K": 1e3, "M": 1e6, "m": 1e-3}


def resistance_ohm(value: str | None) -> float | None:
    """A resistor's Value as ohms: "27R", "27", "4k7", "5.1k", "10K 1%",
    "1M", "2R2", "10mR". None when it does not start with a resistance,
    such as "DNP"."""
    m = _RESISTANCE.match(value or "")
    if m is None or (m["unit"] is None and m["frac"]):
        return None
    number = m["whole"].replace(",", ".")
    if m["frac"]:  # 4k7 is 4.7 k
        number = f"{number}.{m['frac']}"
    return float(number) * _TO_OHM.get(m["unit"] or "R", 1.0)


def _ohm(value: float) -> str:
    for scale, unit in ((1e6, "M"), (1e3, "k")):
        if value >= scale:
            return f"{value / scale:g} {unit}ohm"
    return f"{value:g} ohm"


def _range(rule) -> str:
    """A rule's resistance limits as words: "590 ohm to 5.9 kohm"."""
    return _span(rule.min_ohm, rule.max_ohm, _ohm)


def _in_range(rule, ohms: float) -> bool:
    return _within(rule.min_ohm, rule.max_ohm, ohms)


_INDUCTANCE = re.compile(
    r"^\s*(?P<whole>\d+(?:[.,]\d+)?)\s*(?P<unit>[pnuµμm])?(?P<frac>\d+)?\s*[Hh]?"
    r"(?![A-Za-z0-9]|[.,]\d)"
)
_TO_UH = {"p": 1e-6, "n": 1e-3, "u": 1.0, "µ": 1.0, "μ": 1.0, "m": 1e3}


def inductance_uh(value: str | None) -> float | None:
    """An inductor's Value as microhenries: "3.3uH", "3u3", "470nH",
    "10 µH 2A". None when it does not start with an inductance."""
    m = _INDUCTANCE.match(value or "")
    if m is None or m["unit"] is None:
        return None
    number = m["whole"].replace(",", ".")
    if m["frac"]:  # 3u3 is 3.3 u
        number = f"{number}.{m['frac']}"
    return float(number) * _TO_UH[m["unit"]]


def _uh(value: float) -> str:
    return f"{value * 1e3:g} nH" if value < 1 else f"{value:g} uH"


def _span(lo, hi, show) -> str:
    """Two limits as words: "590 ohm to 5.9 kohm", "at least 3.3 uH"."""
    if lo is not None and hi is not None:
        return show(lo) if lo == hi else f"{show(lo)} to {show(hi)}"
    return f"at least {show(lo)}" if lo is not None else f"at most {show(hi)}"


def _within(lo, hi, value: float) -> bool:
    return (lo is None or value >= lo * _SLACK) and (
        hi is None or value <= hi * (2 - _SLACK)
    )


def _prefix(ref: str) -> str:
    m = _PREFIX.match(ref)
    return m.group(0).upper() if m else ""


# Pin types, as a symbol gives them, that hold a net at a level.
_DRIVERS = ("output", "bidirectional", "tri_state")


class _Circuit:
    """The netlist, indexed the ways the rules ask about it."""

    def __init__(self, nets, parts):
        self.net_of: dict[tuple[str, str], str] = {}
        self.size: dict[str, int] = {}
        self.pins: dict[str, set[str]] = {}
        named: dict[str, dict[str, set[str]]] = {}
        for net in nets.values():
            self.size[net.name] = len(net.nodes)
            for ref, pin in net.nodes:
                self.net_of[(ref, pin)] = net.name
                self.pins.setdefault(ref, set()).add(pin)
                named.setdefault(ref, {}).setdefault(pin, set()).add(pin)
            for ref, pin, name in net.functions:
                named.setdefault(ref, {}).setdefault(name, set()).add(pin)
        self._named = named
        # Two-pin parts, by the pair of nets each bridges.
        self.caps: dict[frozenset, list[tuple[str, float | None]]] = {}
        self.resistors: dict[frozenset, list[tuple[str, float | None]]] = {}
        # Every resistor's value, and each net's pins, for a series resistor.
        self.ohms: dict[str, float | None] = {}
        self.nodes = {net.name: tuple(net.nodes) for net in nets.values()}
        self.inductors: dict[frozenset, list[tuple[str, float | None]]] = {}
        # A net some part takes power from or gives it on, as its symbol
        # types the pin: what a pull-up goes to.
        self.supplies = {
            net.name
            for net in nets.values()
            if any(kind.startswith("power_") for _, _, kind in net.types)
        }
        self.types = {net.name: net.types for net in nets.values()}
        for ref, pins in self.pins.items():
            if len(pins) != 2:
                continue
            if _prefix(ref) == "R":
                part = parts.get(ref)
                self.ohms[ref] = resistance_ohm(part.value if part else None)
            a, b = (self.net_of[(ref, p)] for p in sorted(pins))
            if a == b:
                continue
            pair = frozenset((a, b))
            part = parts.get(ref)
            if _prefix(ref) == "C":
                value = capacitance_uf(part.value if part else None)
                self.caps.setdefault(pair, []).append((ref, value))
            elif _prefix(ref) == "R":
                value = resistance_ohm(part.value if part else None)
                self.resistors.setdefault(pair, []).append((ref, value))
            elif _prefix(ref) == "L":
                value = inductance_uh(part.value if part else None)
                self.inductors.setdefault(pair, []).append((ref, value))

    def pins_named(self, ref: str, token: str) -> list[str]:
        """The pin numbers of `ref` a rule's token means: that number, or
        every pin its symbol gives that name."""
        return sorted(self._named.get(ref, {}).get(token, ()))

    def floating(self, ref: str, pin: str) -> bool:
        net = self.net_of.get((ref, pin))
        return net is None or net.startswith("unconnected-(") or self.size[net] < 2

    def drives(self, net: str, but: tuple[str, str] | None = None) -> bool:
        """Does a pin other than `but` hold `net` at a level: an output,
        bidirectional, tri-state or power pin? A passive, an input, an
        open collector or a connector's pin does not."""
        return any(
            kind in _DRIVERS or kind.startswith("power_")
            for ref, pin, kind in self.types.get(net, ())
            if (ref, pin) != but
        )

    def held(self, ref: str, pin: str, to: str) -> str:
        """What leaves the pin floating, as the rest of a sentence, or ""
        when something holds it: a driver on its net, or a resistor from it
        to `to`, to a supply or to a driven net."""
        net = self.net_of[(ref, pin)]
        if self.floating(ref, pin) or self.drives(net, but=(ref, pin)):
            return "is connected to nothing" if self.floating(ref, pin) else ""
        for _, _, other in self.resistors_from(net):
            if other == to or other in self.supplies or self.drives(other):
                return ""
        others = [f"{r}.{p}" for r, p in self.nodes[net] if (r, p) != (ref, pin)]
        shown = ", ".join(others[:4]) + (
            f" and {len(others) - 4} more" if len(others) > 4 else ""
        )
        return (
            f"is left floating whenever {shown} "
            f"{'lets' if len(others) == 1 else 'let'} go: no part drives the "
            f"net and no resistor holds it to {to} or a supply"
        )

    def resistors_from(self, net: str) -> list[tuple[str, float | None, str]]:
        """(resistor, ohms, the net at its other end) for each on `net`."""
        return sorted(
            (ref, ohms, next(iter(pair - {net})))
            for pair, fitted in self.resistors.items()
            if net in pair
            for ref, ohms in fitted
        )

    def applies(self, ref: str, rule) -> bool | None:
        """Whether a rule with a condition is for this board: True, False,
        or None when the condition names a pin the symbol does not have."""
        if rule.when is None:
            return True
        test, token, want = rule.when
        pins = self.pins_named(ref, token)
        if test == "connected":
            # A pin the symbol leaves out is connected to nothing.
            return any(not self.floating(ref, p) for p in pins) is want
        others = self.pins_named(ref, want)
        if not pins or not others:
            return None
        return bool(
            {self.net_of[(ref, p)] for p in pins}
            & {self.net_of[(ref, p)] for p in others}
        )


def _short(rule, nominal: float, left: float, volts: float | None) -> str:
    """What a capacitance falls short of for a cap rule, as the rest of a
    sentence, or "" when it is enough: `nominal` as marked, `left` at
    `volts` after DC bias."""
    if nominal < rule.min_uf * _SLACK:
        return f"at least {rule.min_uf:g} uF"
    if rule.effective_uf is not None and left < rule.effective_uf * _SLACK:
        at = f" at {volts:g} V" if volts is not None else ""
        return f"at least {rule.effective_uf:g} uF left{at} after DC bias"
    return ""


def _shared(caps, *, at_marked: bool) -> list[tuple[float, float, str]]:
    """Capacitors as (nominal, left, ref), largest first. `caps` holds None
    for what one that could not be derated keeps: it counts as its marked
    value, or as nothing."""
    counted = [
        (n, (n if at_marked else 0.0) if left is None else left, ref)
        for n, left, ref in caps
    ]
    return sorted(counted, key=lambda c: (-c[1], -c[0], c[2]))


def _asks(rule, volts: float | None) -> str:
    """What a cap rule asks of a capacitor, as the middle of a sentence."""
    asks = f"at least {rule.min_uf:g} uF"
    if rule.effective_uf is not None:
        at = f" at {volts:g} V" if volts is not None else ""
        asks += f", with at least {rule.effective_uf:g} uF left{at} after DC bias"
    return asks


def _matched(alone, counted, volts: float | None) -> list[bool]:
    """Which of the alone rules gets a capacitor of its own that meets it,
    `counted` as _shared gives them. The most rules that can each have one
    do (a maximum matching, by augmenting paths), the larger requests
    placed first: one rule may ask for more nominal capacitance and another
    for more left after DC bias, so no single order of the capacitors
    serves every board."""
    owner: dict[int, int] = {}  # capacitor: rule

    def fits(r: int, c: int) -> bool:
        n, left, _ = counted[c]
        return not _short(alone[r][3], n, left, volts)

    def place(r: int, seen: set[int]) -> bool:
        for c in range(len(counted)):
            if c in seen or not fits(r, c):
                continue
            seen.add(c)
            if c not in owner or place(owner[c], seen):
                owner[c] = r
                return True
        return False

    return [place(r, set()) for r in range(len(alone))]


class _Derating:
    """What each capacitor keeps at the DC voltage across it: its curve
    (kforge.facts.bias) read at the difference of its two nets' declared
    voltages. What stops a capacitor being derated is kept, once for each
    missing voltage or curve however many rules met it, for findings()."""

    def __init__(self, volts: dict[str, float], curves: FactIndex[BiasFact], parts):
        self.volts = volts
        self.curves = curves
        self.parts = parts
        self.undeclared: dict[str, set[str]] = {}  # net: capacitors on it
        # A missing curve's key (_wanted): its refs, the file it belongs in,
        # and what a near miss says.
        self.no_curve: dict[str, tuple[set[str], str, str]] = {}
        self.unknown: dict[str, str] = {}  # ref: why its fields find no curve
        self.beyond: dict[str, tuple[BiasFact, float, set[str]]] = {}
        self.doubts: dict[str, str] = {}  # ref: its fields against its curve
        self.refused: dict[str, str] = {}  # ref: its fields find two curves
        self.derated: set[str] = set()

    def across(self, pair) -> float | None:
        """The DC voltage across a capacitor between these two nets, or
        None when either net has no declared voltage."""
        a, b = sorted(pair)
        if a not in self.volts or b not in self.volts:
            return None
        return abs(self.volts[a] - self.volts[b])

    def _found(self, ref: str):
        part = self.parts.get(ref)
        return self.curves.find(part) if part is not None else None

    def _curve(self, ref: str) -> BiasFact | None:
        found = self._found(ref)
        return found.fact if found is not None and found.status == "ok" else None

    def left(self, ref: str, pair) -> float | None:
        """The capacitance `ref` keeps between the two nets, or None when it
        cannot be worked out (blame says why)."""
        curve, volts = self._curve(ref), self.across(pair)
        if curve is None or volts is None:
            return None
        left = curve.uf_at(volts)
        if left is not None:
            self.derated.add(ref)
            found = self._found(ref)
            if found is not None and found.doubt:
                self.doubts[ref] = f"{found.doubt}. Its curve was read from that fact"
        return left

    def blame(self, ref: str, pair) -> None:
        """Keep why `ref` could not be derated, for a verdict that turned
        on it."""
        for net in sorted(pair):
            if net not in self.volts:
                self.undeclared.setdefault(net, set()).add(ref)
        found = self._found(ref)
        curve = self._curve(ref)
        if curve is None:
            part = self.parts.get(ref)
            if found is None or part is None:
                self.unknown[ref] = "is not among the schematic's symbols"
            elif found.status == "conflict":
                self.refused[ref] = found.detail
            elif found.status == "unidentified":
                self.unknown[ref] = found.detail.replace("bias fact", "DC-bias curve")
            else:
                key, file = _wanted(part, self.curves.makers)
                entry = self.no_curve.setdefault(key, (set(), file, found.detail))
                entry[0].add(ref)
            return
        volts = self.across(pair)
        if volts is not None and curve.uf_at(volts) is None:
            key = curve.ident.lcsc or curve.ident.stem
            _, worst, refs = self.beyond.get(key, (curve, 0.0, set()))
            self.beyond[key] = (curve, max(worst, volts), refs | {ref})

    def findings(self) -> list[Finding]:
        out = []
        counted = "Whether the rule is met turns on it"
        for net, refs in sorted(self.undeclared.items()):
            out.append(
                Finding(
                    key=f"volts:{net}",
                    detail=(
                        f"{net} has no declared DC voltage, so {', '.join(sorted(refs))} "
                        "on it cannot be derated for a rule that asks for capacitance "
                        f"after DC bias. Declare it in kforge.toml: "
                        f'[nets."{net}"] volts = N, the highest it runs at. '
                        f"{counted}"
                    ),
                )
            )
        for key, (refs, file, near) in sorted(self.no_curve.items()):
            why = (
                f"{', '.join(sorted(refs))} ({key}) has no DC-bias curve fact. "
                f"Write kforge.facts/bias/{file} from the manufacturer's data"
                + (f" ({near})" if near else "")
            )
            out.append(
                Finding(
                    key=f"bias:{key}",
                    detail=(
                        f"{why}: a rule asks for capacitance after DC bias. {counted}"
                    ),
                )
            )
        for ref, why in sorted(self.unknown.items()):
            out.append(
                Finding(
                    key=f"bias:{ref}",
                    detail=(
                        f"{ref} {why}: a rule asks for capacitance after DC "
                        f"bias. {counted}"
                    ),
                )
            )
        for ref, why in sorted(self.refused.items()):
            out.append(
                Finding(
                    key=f"{UNCHECKED_KEY}:bias:{ref}",
                    detail=f"{ref}: {why}. Its DC-bias curve was not read. {counted}",
                )
            )
        for ref, why in sorted(self.doubts.items()):
            out.append(Finding(key=f"identity:bias:{ref}", detail=f"{ref}: {why}"))
        for key, (curve, worst, refs) in sorted(self.beyond.items()):
            out.append(
                Finding(
                    key=f"bias:{key}",
                    detail=(
                        f"{', '.join(sorted(refs))} ({curve.ident.label}) sit at "
                        f"up to {worst:g} V, "
                        f"and its DC-bias curve stops at {curve.top_volts:g} V "
                        f"({curve.source}). Extend the curve from the "
                        f"manufacturer's data. {counted}"
                    ),
                )
            )
        return out


def _checked(ref: str, circuit: _Circuit) -> bool:
    return len(circuit.pins.get(ref, ())) > 2 and _prefix(ref) not in _NOT_CHECKED


def capacitor_requests(ctx: Context):
    """Every capacitor a part fact asks for on this board: the circuit, and
    for each pair of nets the requests for a capacitor between them, each
    (least uF, part, pin, rule, fact), exactly as this gate gathers them.
    PCB-PLACE asks where each one sits. Raises ForgeError when the netlist
    cannot be exported."""
    parts = to_design(load_hierarchy(ctx.sch_path())).parts
    circuit = _Circuit(ctx.netlist().nets, parts)
    facts = load_part_facts(ctx.repo)
    wanted: dict[frozenset, list[tuple[float, str, str, Rule, PartFact]]] = {}
    gate = SchDatasheet()
    for ref in sorted(r for r in circuit.pins if _checked(r, circuit)):
        part = parts.get(ref)
        found = facts.find(part) if part else None
        fact = found.fact if found and found.status == "ok" else None
        for rule in fact.rules if fact else ():
            if rule.kind == "cap" and circuit.applies(ref, rule):
                gate._one(ref, fact, rule, circuit, wanted)
    return circuit, wanted


def _wanted(part, makers) -> tuple[str, str]:
    """For a part with no fact: the key its finding goes by, and the file
    its fact would be. The key is its LCSC number where it has one, as it
    was when facts were filed by it, so a finding a board has accepted
    keeps matching; else its maker and MPN."""
    mpn, maker = (part.mpn or "").strip(), (part.manufacturer or "").strip()
    if mpn and maker:
        file = fact_filename(makers.file_token(maker), mpn)
    else:
        file = "<MAKER>__<MPN>.toml"
    if part.lcsc:
        if not (mpn and maker):
            file += f', with lcsc = "{part.lcsc}"'
        return part.lcsc, file
    return file.removesuffix(".toml"), file


def _fitted(resistors) -> str:
    """The resistors found, with their values: "R7 (22 ohm)"."""
    return ", ".join(
        f"{ref} ({_ohm(v) if v is not None else 'value not read'})"
        for ref, v in sorted(resistors)
    )


class SchDatasheet:
    id = "SCH-DATASHEET"
    what = "the circuit round each part is what its datasheet asks for"
    stages = frozenset({"sch", "layout", "fab"})
    origin = (
        "each finding cites the datasheet requirement it enforces; a circuit "
        "can match its description and still be one the part cannot work in"
    )

    def run(self, ctx: Context):
        if ctx.sch is None:
            return na(self, "no schematic")
        try:
            nets = ctx.netlist().nets
        except ForgeError as e:
            return unchecked(self, f"netlist export unavailable: {e}")
        parts = to_design(load_hierarchy(ctx.sch)).parts
        circuit = _Circuit(nets, parts)
        refs = sorted(r for r in circuit.pins if _checked(r, circuit))
        if not refs:
            return na(
                self,
                "no part with more than two pins other than connectors and switches",
            )

        facts = load_part_facts(ctx.repo)
        # A repo's fact stands in for the shipped one, and says so: a
        # weaker copy passes a circuit the shipped fact would refuse. So
        # does a repo's DC-bias curve, which can do the same.
        findings: list[Finding] = [
            Finding(
                key=f"fact:{c.key}" if c.kind == "part" else f"fact:bias:{c.key}",
                detail=c.detail,
            )
            for c in fact_conflicts(ctx.repo)
            if c.kind in ("part", "bias")
        ]
        without: dict[str, tuple[list[str], str, str]] = {}
        with_fact: list[tuple[str, PartFact]] = []
        for ref in refs:
            part = parts.get(ref)
            if part is None:
                findings.append(
                    Finding(
                        key=f"no-fact:{ref}",
                        detail=(
                            f"{ref} is in the netlist and not among the "
                            "schematic's symbols, so no requirements fact can "
                            "be found for it"
                        ),
                    )
                )
                continue
            found = facts.find(part)
            if found.status == "ok" and found.fact is not None:
                with_fact.append((ref, found.fact))
                if found.doubt:
                    # Checked against the fact it is bought by, and said:
                    # the board's fields do not agree on which part it is.
                    findings.append(
                        Finding(
                            key=f"identity:{ref}",
                            detail=(
                                f"{ref}: {found.doubt}. It was checked against "
                                f"the fact for {found.fact.ident.label}"
                            ),
                        )
                    )
            elif found.status == "conflict":
                # Which fact holds is not this gate's to guess, nor an
                # override's to settle.
                findings.append(
                    Finding(
                        key=f"{UNCHECKED_KEY}:{ref}",
                        detail=(
                            f"{ref}: {found.detail}. Its datasheet's rules were "
                            "not checked"
                        ),
                    )
                )
            elif found.status == "unidentified":
                findings.append(
                    Finding(key=f"no-fact:{ref}", detail=f"{ref} {found.detail}")
                )
            else:
                key, file = _wanted(part, facts.makers)
                without.setdefault(key, ([], file, found.detail))[0].append(ref)

        for key, (group, file, near) in sorted(without.items()):
            findings.append(
                Finding(
                    key=f"no-fact:{key}",
                    detail=(
                        f"{', '.join(group)} ({key}) has no requirements fact: "
                        "its datasheet has not been read into rules. Write "
                        f"kforge.facts/parts/{file} from the datasheet"
                        + (f". {near}" if near else "")
                    ),
                )
            )

        # What each rule asks of the circuit. Capacitors are gathered first
        # and settled together: every rule that asks for one on a pair of
        # nets needs its own.
        wanted_caps: dict[frozenset, list[tuple[float, str, str, Rule, PartFact]]] = {}
        rules = aside = 0
        for ref, fact in with_fact:
            for rule in fact.rules:
                applies = circuit.applies(ref, rule)
                if applies is None and rule.when is not None:
                    _, token, want = rule.when
                    findings.append(
                        Finding(
                            key=f"{ref}:{token}:when",
                            detail=(
                                f"{ref}: the fact for {fact.ident.label} has a rule for "
                                f"boards where pin {token} is tied to pin {want}, "
                                "and this part's symbol lacks one of them. The "
                                f"rule was not checked: {rule.why} ({fact.source})"
                            ),
                        )
                    )
                elif not applies:
                    aside += 1
                    continue
                rules += 1
                if applies:
                    findings += self._one(ref, fact, rule, circuit, wanted_caps)
        derating = _Derating(ctx.net_volts(), load_bias_facts(ctx.repo), parts)
        findings += self._capacitors(wanted_caps, circuit, derating)
        findings += derating.findings()

        return finish(
            self,
            ctx,
            findings,
            f"{len(refs)} part(s) to check, {len(with_fact)} against a fact, "
            f"{rules} rule(s)"
            + (
                f"; {aside} more set aside as for a configuration this board is not in"
                if aside
                else ""
            )
            + (
                f"; {len(derating.derated)} capacitor(s) derated for DC bias"
                if derating.derated
                else ""
            ),
        )

    def _one(self, ref, fact, rule, circuit, wanted_caps) -> list[Finding]:
        cite = f"{rule.why} ({fact.source})"
        pins = [p for token in rule.pins for p in circuit.pins_named(ref, token)]
        missing = [t for t in rule.pins if not circuit.pins_named(ref, t)]
        if rule.kind == "unconnected":
            # A pin the symbol leaves out is wired to nothing.
            missing = []
        out = [
            Finding(
                key=f"{ref}:{token}:pin",
                detail=(
                    f"{ref}: the fact for {fact.ident.label} names pin {token}, which "
                    "this part's symbol does not have. The rule was not checked: "
                    f"{cite}"
                ),
            )
            for token in missing
        ]
        other = None
        if rule.to:
            to_pins = circuit.pins_named(ref, rule.to)
            to_nets = {circuit.net_of[(ref, p)] for p in to_pins}
            if len(to_nets) != 1:
                what = "no pin" if not to_pins else f"pins on {len(to_nets)} nets"
                out.append(
                    Finding(
                        key=f"{ref}:{rule.to}:pin",
                        detail=(
                            f"{ref}: the fact for {fact.ident.label} measures to pin "
                            f"{rule.to}, and this part has {what} of that name. "
                            f"The rule was not checked: {cite}"
                        ),
                    )
                )
                return out
            (other,) = to_nets

        for pin in pins:
            net = circuit.net_of[(ref, pin)]
            name = f"{ref} pin {pin}"
            if rule.kind == "connected":
                if circuit.floating(ref, pin):
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:connected",
                            detail=f"{name} is not connected to anything: {cite}",
                        )
                    )
            elif rule.kind == "unconnected":
                if not circuit.floating(ref, pin):
                    others = len(circuit.nodes[net]) - 1
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:unconnected",
                            detail=(
                                f"{name} is on {net} with {others} other pin(s), "
                                f"and must be left unconnected: {cite}"
                            ),
                        )
                    )
            elif rule.kind == "pullup":
                out += self._pullup(ref, pin, net, other, rule, circuit, cite)
            elif rule.kind == "inductor":
                fitted = (
                    []
                    if net == other
                    else circuit.inductors.get(frozenset((net, other)), [])
                )
                limits = rule.min_uh is not None or rule.max_uh is not None
                if not fitted:
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:inductor",
                            detail=(
                                f"{name} ({net}) has no inductor to {other}, "
                                f"the net of pin {rule.to}: {cite}"
                            ),
                        )
                    )
                elif limits and not any(
                    v is not None and _within(rule.min_uh, rule.max_uh, v)
                    for _, v in fitted
                ):
                    have = ", ".join(
                        f"{r} ({_uh(v) if v is not None else 'value not read'})"
                        for r, v in sorted(fitted)
                    )
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:inductor-value",
                            detail=(
                                f"{name} ({net}) needs an inductor of "
                                f"{_span(rule.min_uh, rule.max_uh, _uh)} to {other}, "
                                f"the net of pin {rule.to}, and has {have}: {cite}"
                            ),
                        )
                    )
            elif rule.kind == "series":
                problem = self._series(ref, pin, net, rule, circuit)
                if problem:
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:series",
                            detail=f"{name} ({net}) {problem}: {cite}",
                        )
                    )
            elif rule.kind == "tied":
                if net != other:
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:tied",
                            detail=(
                                f"{name} is on {net}, not on {other} with pin "
                                f"{rule.to}: {cite}"
                            ),
                        )
                    )
            elif rule.kind == "held":
                problem = circuit.held(ref, pin, other)
                if problem:
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:held",
                            detail=f"{name} ({net}) {problem}: {cite}",
                        )
                    )
            elif rule.kind == "pull":
                fitted = (
                    []
                    if net == other
                    else circuit.resistors.get(frozenset((net, other)), [])
                )
                if not fitted:
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:pull",
                            detail=(
                                f"{name} ({net}) has no resistor to {other}, "
                                f"the net of pin {rule.to}: {cite}"
                            ),
                        )
                    )
                elif (rule.min_ohm is not None or rule.max_ohm is not None) and not any(
                    v is not None and _in_range(rule, v) for _, v in fitted
                ):
                    # Its own key: accepting a missing resistor is not
                    # accepting one of the wrong value.
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:pull-value",
                            detail=(
                                f"{name} ({net}) needs a resistor of {_range(rule)} "
                                f"to {other}, the net of pin {rule.to}, and has "
                                f"{_fitted(fitted)}: {cite}"
                            ),
                        )
                    )
            elif net == other:
                out.append(
                    Finding(
                        key=f"{ref}:{pin}:cap",
                        detail=(
                            f"{name} is on {net}, the same net as pin {rule.to}, "
                            f"so no capacitor can sit between them: {cite}"
                        ),
                    )
                )
            else:
                wanted_caps.setdefault(frozenset((net, other)), []).append(
                    (rule.min_uf, ref, pin, rule, fact)
                )
        return out

    def _pullup(self, ref, pin, net, ground, rule, circuit, cite) -> list[Finding]:
        """A resistor from the pin to a supply net that is not the part's
        own ground. The fact cannot name the rail, which is the board's."""
        name = f"{ref} pin {pin}"
        up = [
            (r, ohms, to)
            for r, ohms, to in circuit.resistors_from(net)
            if to in circuit.supplies and to != ground
        ]
        if not up:
            others = [
                f"{r} to {to}"
                for r, _, to in circuit.resistors_from(net)
                if to != ground
            ]
            seen = (
                f"; {', '.join(others)} goes to a net no part has a power pin on"
                if others
                else ""
            )
            return [
                Finding(
                    key=f"{ref}:{pin}:pullup",
                    detail=(
                        f"{name} ({net}) has no pull-up: no resistor from it to "
                        f"a supply net{seen}: {cite}"
                    ),
                )
            ]
        limits = rule.min_ohm is not None or rule.max_ohm is not None
        if limits and not any(v is not None and _in_range(rule, v) for _, v, _ in up):
            return [
                Finding(
                    key=f"{ref}:{pin}:pullup-value",
                    detail=(
                        f"{name} ({net}) needs a pull-up of {_range(rule)}, and "
                        f"has {_fitted([(r, v) for r, v, _ in up])}: {cite}"
                    ),
                )
            ]
        return []

    def _series(self, ref, pin, net, rule, circuit) -> str:
        """What is wrong with the series resistor at this pin, as the rest
        of a sentence, or "" when it is as the rule asks. A pin wired to
        nothing has no path to put a resistor in, and passes."""
        if circuit.floating(ref, pin):
            return ""
        others = [n for n in circuit.nodes[net] if n != (ref, pin)]
        resistor = others[0][0] if len(others) == 1 else None
        if resistor is None or resistor not in circuit.ohms:
            there = ", ".join(f"{r}.{p}" for r, p in sorted(others)[:4])
            more = f" and {len(others) - 4} more" if len(others) > 4 else ""
            return (
                f"needs a series resistor of {_range(rule)} as the only thing "
                f"on the pin, and is wired to {there}{more}"
            )
        ohms = circuit.ohms[resistor]
        if ohms is None:
            return (
                f"needs a series resistor of {_range(rule)}; could not read a "
                f"resistance from {resistor}"
            )
        if not _in_range(rule, ohms):
            return (
                f"needs a series resistor of {_range(rule)}, and {resistor} is "
                f"{_ohm(ohms)}"
            )
        return ""

    def _capacitors(self, wanted_caps, circuit, derating) -> list[Finding]:
        """Each rule that asks for a capacitor between two nets needs one of
        its own, large enough. The largest request takes the largest
        capacitor, and so on down: if that leaves a request without one, no
        other sharing-out would have served it.

        A rule with `effective_uf` asks for that much to be left at the DC
        voltage across the capacitor, as well as for its nominal minimum.
        On a pair of nets such a rule asks about, each capacitor counts as
        what it keeps there (_Derating). One that cannot be derated, for
        want of its curve or a declared voltage, is counted both ways: as
        nothing and at its marked value. A rule met either way, or missed
        either way, is settled; only where the two differ is the missing
        curve or voltage the finding.

        A rule marked `together` is met by all the capacitors between the
        two nets added up, and takes none from the others. A rule's maximum
        is always of them all, at their marked values: it is the load the
        pin sees."""
        out = []
        for pair, wanted in sorted(wanted_caps.items(), key=lambda kv: sorted(kv[0])):
            fitted = circuit.caps.get(pair, [])
            unread = [ref for ref, uf in fitted if uf is None]
            derate = any(w[3].effective_uf is not None for w in wanted)
            volts = derating.across(pair) if derate else None
            # (nominal, left at the voltage across or None, ref)
            caps = [
                (uf, derating.left(ref, pair) if derate else uf, ref)
                for ref, uf in fitted
                if uf is not None
            ]
            unknown = [c for c in caps if c[1] is None]
            a, b = sorted(pair)
            there = (
                f"{len(caps)} capacitor(s) between {a} and {b} ("
                + (
                    ", ".join(
                        f"{nominal:g} uF"
                        + (
                            f", {left:.2g} uF left at {volts:g} V"
                            if derate and left is not None
                            else ""
                        )
                        for nominal, left, _ in caps
                    )
                    or "none"
                )
                + ")"
            )
            if unread:
                there += f"; could not read a capacitance from {', '.join(unread)}"

            pessimist = _shared(caps, at_marked=False)
            optimist = _shared(caps, at_marked=True)

            wanted = sorted(
                wanted,
                key=lambda w: (-(w[3].effective_uf or 0), -w[0], w[1], w[2]),
            )
            alone = [w for w in wanted if not w[3].together]
            low = _matched(alone, pessimist, volts)
            high = _matched(alone, optimist, volts)
            for (_, ref, pin, rule, fact), met, could in zip(
                alone, low, high, strict=True
            ):
                if met:
                    continue
                if not could:
                    out.append(
                        Finding(
                            key=f"{ref}:{pin}:cap",
                            detail=(
                                f"{ref} pin {pin} needs a capacitor of its own, "
                                f"{_asks(rule, volts)}, to the net of pin "
                                f"{rule.to}. {len(alone)} such request(s) here "
                                f"and {there}: {rule.why} ({fact.source})"
                            ),
                        )
                    )
                    continue
                # Met only if a capacitor that could not be derated keeps
                # enough: those large enough to serve are to blame.
                for n, _, r in unknown:
                    if not _short(rule, n, n, volts):
                        derating.blame(r, pair)
            for _, ref, pin, rule, fact in wanted:
                cite = f"{rule.why} ({fact.source})"
                if rule.together:
                    low = _short(
                        rule,
                        sum(c[0] for c in pessimist),
                        sum(c[1] for c in pessimist),
                        volts,
                    )
                    nominal = sum(c[0] for c in optimist)
                    left = sum(c[1] for c in optimist)
                    high = _short(rule, nominal, left, volts)
                    if high:
                        has = f"{nominal:g} uF"
                        if rule.effective_uf is not None and volts is not None:
                            has += f", {left:.2g} uF left at {volts:g} V"
                        out.append(
                            Finding(
                                key=f"{ref}:{pin}:cap",
                                detail=(
                                    f"{ref} pin {pin} needs {high} to the net of "
                                    f"pin {rule.to} from its capacitors together, "
                                    f"and has {has}: {there}: {cite}"
                                ),
                            )
                        )
                    elif low:
                        for _, _, r in unknown:
                            derating.blame(r, pair)
                total = sum(c[0] for c in caps)
                if rule.max_uf is not None and total > rule.max_uf * (2 - _SLACK):
                    out.append(
                        Finding(
                            # Its own key: too much is not the same defect
                            # as too little.
                            key=f"{ref}:{pin}:cap-max",
                            detail=(
                                f"{ref} pin {pin} may have at most "
                                f"{rule.max_uf:g} uF to the net of pin {rule.to}, "
                                f"and has {total:g} uF: {there}: {cite}"
                            ),
                        )
                    )
        return out
