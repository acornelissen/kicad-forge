"""Minimal KiCad S-expression reader and writer.

Numbers are kept as strings deliberately - callers convert at the point
of use, so a value that never gets compared numerically can never be
mangled by a float round-trip.

Quoting is kept too. KiCad's reader is strict about it both ways: a
number written as "1.27" is refused where a number is expected, and a
keyword such as `passive` must stay bare. A quoted atom parses to a
`Quoted`, which is an ordinary str to every reader, so `dump` can write
back exactly what it read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError


class Quoted(str):
    """An atom that was, or must be, written in double quotes."""


@dataclass
class Node:
    head: str
    items: list[Node | str] = field(default_factory=list)

    def all(self, head: str) -> list[Node]:
        return [i for i in self.items if isinstance(i, Node) and i.head == head]

    def first(self, head: str) -> Node | None:
        for i in self.items:
            if isinstance(i, Node) and i.head == head:
                return i
        return None

    def need(self, head: str) -> Node:
        """The first `(head ...)` child, which the file must have."""
        node = self.first(head)
        if node is None:
            raise ForgeError(f"({self.head} ...) has no ({head} ...)")
        return node

    def atoms(self) -> list[str]:
        return [i for i in self.items if isinstance(i, str)]

    def atom(self, i: int = 0) -> str:
        a = self.atoms()
        if i >= len(a):
            raise ForgeError(f"({self.head} ...) has no atom index {i}")
        return a[i]

    def properties(self) -> dict[str, str]:
        """Collect this node's `(property NAME VALUE ...)` children.

        The KiCad `property` shape is shared by .kicad_sch symbols and
        .kicad_pcb footprints alike, so this lives on Node rather than
        being reimplemented per reader.
        """
        out = {}
        for p in self.all("property"):
            atoms = p.atoms()
            if len(atoms) >= 2:
                out[atoms[0]] = atoms[1]
        return out


# What a backslash and a letter stand for inside a quoted string. KiCad
# writes a line break in a field as \n; any other escaped character
# (a quote, a backslash) stands for itself.
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t"}


def _tokenize(text: str):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c in "()":
            yield c
            i += 1
        elif c == '"':
            j, out = i + 1, []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    out.append(_ESCAPES.get(text[j + 1], text[j + 1]))
                    j += 2
                else:
                    out.append(text[j])
                    j += 1
            if j >= n:
                raise ForgeError("unterminated string")
            yield ("str", Quoted("".join(out)))
            i = j + 1
        else:
            j = i
            while j < n and text[j] not in ' \t\r\n()"':
                j += 1
            yield ("str", text[i:j])
            i = j


def parse(text: str) -> Node:
    stack: list[Node] = []
    root: Node | None = None
    for tok in _tokenize(text):
        if tok == "(":
            stack.append(Node(head=""))
        elif tok == ")":
            if not stack:
                raise ForgeError("unbalanced ')'")
            node = stack.pop()
            if stack:
                stack[-1].items.append(node)
            elif root is None:
                root = node
            else:
                raise ForgeError("multiple top-level expressions")
        else:
            _, value = tok
            if not stack:
                raise ForgeError(f"atom {value!r} outside any expression")
            cur = stack[-1]
            if cur.head == "" and not cur.items:
                cur.head = value
            else:
                cur.items.append(value)
    if stack:
        raise ForgeError("unbalanced '(' - input truncated?")
    if root is None:
        raise ForgeError("empty input")
    return root


# An unquoted atom that contains any of these would re-parse differently.
_NEEDS_QUOTES = set(' \t\r\n()"\\')


def parse_file(path: Path) -> Node:
    """Parse the KiCad file at PATH. What is wrong with it is said with its
    name: "unbalanced ')'" alone does not say which of a project's files."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ForgeError(f"{path} is not a text file, so not a KiCad file") from None
    try:
        return parse(text)
    except ForgeError as e:
        raise ForgeError(f"{path} could not be read as a KiCad file: {e}") from None


def _atom(a: str) -> str:
    if isinstance(a, Quoted) or not a or _NEEDS_QUOTES & set(a):
        # The backslash first, or it would double the ones added after it.
        escaped = a.replace("\\", "\\\\").replace('"', '\\"')
        for letter, char in _ESCAPES.items():
            escaped = escaped.replace(char, "\\" + letter)
        return f'"{escaped}"'
    return a


def dump(node: Node, depth: int = 0) -> str:
    """Write a node the way KiCad does: a node holding only atoms on one
    line, otherwise its leading atoms beside the head and everything from
    the first child node on indented one tab below it. Item order is kept,
    since a few KiCad nodes carry a bare atom after a child."""
    pad = "\t" * depth
    lead = []
    for i in node.items:
        if isinstance(i, Node):
            break
        lead.append(_atom(i))
    rest = node.items[len(lead) :]
    head = " ".join([node.head, *lead])
    if not rest:
        return f"{pad}({head})"
    lines = [f"{pad}({head}"]
    for i in rest:
        if isinstance(i, Node):
            lines.append(dump(i, depth + 1))
        else:
            lines.append(f"{pad}\t{_atom(i)}")
    lines.append(f"{pad})")
    return "\n".join(lines)


# ----------------------------------------------------------- in-place edits


def _past_string(text: str, i: int) -> int:
    """Index just past the quoted string that opens at text[i] == '"'."""
    i += 1
    while text[i] != '"':
        i += 2 if text[i] == "\\" else 1
    return i + 1


def close_span(text: str, start: int) -> int:
    """Index just past the expression that opens at text[start] == "(",
    skipping quoted strings and their escapes."""
    depth, i, n = 0, start, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i = _past_string(text, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ForgeError("unbalanced s-expression")


def child_span(text: str, start: int, end: int, head: str) -> tuple[int, int] | None:
    """The span of the first direct child `(head ...)` of the expression
    spanning text[start:end]."""
    i = text.index("(", start) + 1
    while i < end - 1:
        c = text[i]
        if c == '"':
            i = _past_string(text, i)
            continue
        if c == "(":
            close = close_span(text, i)
            if text.startswith(f"({head}", i) and text[i + 1 + len(head)] in " \t\n)":
                return i, close
            i = close
            continue
        i += 1
    return None


def spans(text: str, start: int, end: int, head: str) -> list[tuple[int, int]]:
    """Every `(head ...)` expression inside text[start:end], at any depth,
    in order. For editing a KiCad file in place: a span is replaced and the
    rest of the text is kept exactly as written."""
    out, i = [], start
    while i < end:
        c = text[i]
        if c == '"':
            i = _past_string(text, i)
            continue
        if (
            c == "("
            and text.startswith(f"({head}", i)
            and text[i + 1 + len(head)] in " \t\n)"
        ):
            close = close_span(text, i)
            out.append((i, close))
            i = close
            continue
        i += 1
    return out
