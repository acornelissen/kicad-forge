import tomllib

import pytest

from kforge.toml_write import toml_escape


@pytest.mark.parametrize(
    "value",
    [
        "plain",
        'a "quoted" word',
        "back\\slash",
        "two\nlines",
        "tab\there",
        "cr\rhere",
        "bell\x07 and del\x7f",
        'x"\n[env]\nY = "1',
        "unicode µ Ω",
        "",
    ],
)
def test_an_escaped_value_reads_back_unchanged(value):
    """Forge writes facts, overrides and task stubs by hand. A value that
    ends the string early would be read as new keys."""
    doc = tomllib.loads(f'key = "{toml_escape(value)}"\n')
    assert doc == {"key": value}
