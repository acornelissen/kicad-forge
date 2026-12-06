"""Minimal TOML string escaping for kforge's own hand-written writers.

stdlib gives us `tomllib` to read but no writer, and kforge writes only
single flat key/value entries (facts, overrides) - not full documents -
so a small escaper is enough; a real serializer would be overkill.
"""

from __future__ import annotations

_SHORT = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def toml_escape(s: str) -> str:
    """`s` as the inside of a TOML basic string. A raw control character is
    not legal there, and a raw newline would end the string and let the rest
    be read as new keys, so each is written as an escape."""
    out = []
    for ch in s:
        if ch in _SHORT:
            out.append(_SHORT[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)
