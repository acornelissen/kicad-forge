"""Golden netlist: the design document's connectivity, in executable form.

A board repo writes every net it promised, with its member pins, into a YAML
file. This module answers one question against an exported netlist: does the
board match, and where doesn't it?

The answer is graded rather than binary. Nets in a real golden file span
sheets - a bus net names the MCU, three connectors and a series resistor - so
a board captured one sheet at a time has almost nothing that is whole until
the last sheet lands. A net holding some of its members is PARTIAL, which is
progress, not a defect. A member sitting on a net it was never listed for is
a SHORT, which is the mis-wire the file exists to catch, and that is a defect
from the first sheet onwards.

Which of those blocks a stage is the gates' business, not this module's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.model import Design

SUPPORTED_VERSION = 1

# KiCad's own name for a pin the designer marked no-connect. The declaration
# and the violation look identical at the pin; only the net name separates a
# deliberate no-connect from a pin someone forgot to wire.
_SYNTHETIC_PREFIX = "unconnected-("


@dataclass(frozen=True)
class Issue:
    kind: str  # short | missing | partial | ambiguous | no-connect
    key: str  # the override key: a net name, or a REF:PIN member
    detail: str


@dataclass
class GoldenBoard:
    name: str
    nets: dict[str, list[str]] = field(default_factory=dict)
    no_connect: list[str] = field(default_factory=list)


@dataclass
class Golden:
    boards: dict[str, GoldenBoard] = field(default_factory=dict)


def _split_member(member: str, where: str) -> tuple[str, str]:
    ref, sep, pin = member.partition(":")
    if not sep or not ref or not pin:
        raise ForgeError(f"{where}: member {member!r} is not REF:PIN")
    return ref, pin


def load_golden(path: Path) -> Golden:
    import yaml

    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ForgeError(f"{path}: {e}") from e

    version = data.get("version")
    if version != SUPPORTED_VERSION:
        raise ForgeError(f"{path}: version {version!r}, expected {SUPPORTED_VERSION}")

    no_connect = data.get("no_connect") or {}
    golden = Golden()
    for name, cfg in (data.get("boards") or {}).items():
        cfg = cfg or {}
        nets = cfg.get("nets") or {}
        for net, members in nets.items():
            for m in members:
                _split_member(m, f"{path}: board {name}, net {net}")
        ncs = list(no_connect.get(name) or [])
        for m in ncs:
            _split_member(m, f"{path}: board {name}, no_connect")
        golden.boards[name] = GoldenBoard(name=name, nets=nets, no_connect=ncs)
    return golden


def _index(design: Design):
    """Two lookups over the netlist.

    pins: (ref, token) -> the pin numbers that token could mean, where a token
    is either a pin number or a datasheet pin name. A golden file is written
    from the datasheet, so it says U1:IO9; the netlist carries IO9 on pin 10.
    A token that could mean two different pins of one part is never guessed.

    owner: (ref, pin number) -> the net that pin sits on.
    """
    pins: dict[tuple[str, str], set[str]] = {}
    owner: dict[tuple[str, str], str] = {}
    for net in design.nets.values():
        for ref, pin in net.nodes:
            pins.setdefault((ref, pin), set()).add(pin)
            owner[(ref, pin)] = net.name
        for ref, pin, pin_name in net.functions:
            pins.setdefault((ref, pin_name), set()).add(pin)
    return pins, owner


def _resolve_names(
    board: GoldenBoard, design: Design
) -> tuple[dict[str, str], list[Issue]]:
    """Golden net name -> the net in the exported netlist.

    Exact match first. Failing that, the last path segment, because a net
    local to a hierarchical sheet is exported as "/Panel A/PREVGH" and a
    sheet shared by two boards cannot name its locals after either one.
    """
    by_leaf: dict[str, list[str]] = {}
    for actual in design.nets:
        by_leaf.setdefault(actual.rsplit("/", 1)[-1], []).append(actual)

    resolved: dict[str, str] = {}
    issues: list[Issue] = []
    for name in board.nets:
        if name in design.nets:
            resolved[name] = name
            continue
        candidates = by_leaf.get(name, [])
        if len(candidates) == 1:
            resolved[name] = candidates[0]
        elif len(candidates) > 1:
            issues.append(
                Issue(
                    "ambiguous",
                    name,
                    f"net name matches {len(candidates)} nets on the board: "
                    + ", ".join(sorted(candidates)),
                )
            )
    return resolved, issues


def check_board(board: GoldenBoard, design: Design) -> list[Issue]:
    pins, owner = _index(design)
    resolved, issues = _resolve_names(board, design)
    ambiguous_nets = {i.key for i in issues}

    # Every board net some golden net claims. A member found on one of these,
    # but listed for a different golden net, is a short rather than a pin that
    # simply has not been drawn yet.
    claimed = set(resolved.values())

    for actual, names in _grouped(resolved).items():
        if len(names) > 1:
            issues.append(
                Issue(
                    "short",
                    " ".join(sorted(names)),
                    f"{len(names)} golden nets are one net on the board "
                    f"({actual}): " + ", ".join(sorted(names)),
                )
            )

    for name, members in board.nets.items():
        if name in ambiguous_nets:
            continue
        actual = resolved.get(name)
        if actual is None:
            issues.append(Issue("missing", name, f"net {name} is not on the board"))
            continue

        absent = []
        for member in members:
            ref, token = _split_member(member, f"board {board.name}, net {name}")
            candidates = pins.get((ref, token), set())
            if len(candidates) > 1:
                issues.append(
                    Issue(
                        "ambiguous",
                        member,
                        f"{member} matches pins "
                        + ", ".join(sorted(candidates))
                        + f" of {ref}; name it unambiguously",
                    )
                )
                continue
            if not candidates:
                absent.append(member)
                continue
            on = owner[(ref, candidates.pop())]
            if on == actual:
                continue
            if on in claimed:
                issues.append(
                    Issue(
                        "short",
                        member,
                        f"{member} is listed on {name} but sits on {on}",
                    )
                )
            else:
                absent.append(member)

        if absent:
            issues.append(
                Issue(
                    "partial",
                    name,
                    f"{len(members) - len(absent)}/{len(members)} members; "
                    "not yet on this net: " + ", ".join(absent),
                )
            )

    for member in board.no_connect:
        ref, token = _split_member(member, f"board {board.name}, no_connect")
        for pin in pins.get((ref, token), set()):
            on = owner[(ref, pin)]
            if not on.startswith(_SYNTHETIC_PREFIX):
                issues.append(
                    Issue(
                        "no-connect",
                        member,
                        f"{member} must stay unconnected but sits on {on}",
                    )
                )
    return issues


def _grouped(resolved: dict[str, str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for golden_name, actual in resolved.items():
        out.setdefault(actual, []).append(golden_name)
    return out
