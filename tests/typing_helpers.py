"""Helpers that narrow an optional value for the type checker.

A test that reads `re.search(...).group(1)` or `parse(text).first("x").atom()`
already fails with an AttributeError if the value is missing. `must` says so
in a way the type checker accepts, and fails with a plain assertion instead.
"""

from collections.abc import Iterable
from typing import cast


def must[T](value: T | None) -> T:
    """Return value, failing the test when it is None."""
    assert value is not None
    return value


def only[T](items: Iterable[object], kind: type[T] | tuple[type[T], ...]) -> list[T]:
    """Return items as a list of `kind`, failing the test on any other."""
    out = list(items)
    assert all(isinstance(i, kind) for i in out)
    return cast("list[T]", out)
