import re

from kforge.harness.splice import append_block, splice

BEGIN_RE = re.compile(r"<!--\s*mark:begin\s+v([0-9.]+)\s*-->")
END_TEXT = "<!-- mark:end -->"
END = re.compile(r"<!--\s*mark:end\s*-->")


def test_append_to_empty_text():
    assert append_block("", "BLOCK\n") == "BLOCK\n"


def test_append_after_existing_content():
    assert append_block("hello\n", "BLOCK\n") == "hello\n\nBLOCK\n"


def test_splice_appends_when_no_marker_present():
    assert splice("hello\n", "BLOCK\n", BEGIN_RE, END) == "hello\n\nBLOCK\n"


def test_splice_replaces_existing_marker_pair():
    text = f"before\n<!-- mark:begin v0.0.1 -->\nold\n{END_TEXT}\nafter\n"
    result = splice(text, "NEW\n", BEGIN_RE, END)
    assert result == "before\nNEW\nafter\n"


def test_splice_preserves_content_outside_markers():
    text = f"kept above\n<!-- mark:begin v1.0.0 -->\nstale\n{END_TEXT}\nkept below\n"
    result = splice(text, "NEW\n", BEGIN_RE, END)
    assert "kept above" in result and "kept below" in result
    assert "stale" not in result


def test_splice_falls_back_to_append_when_end_marker_missing():
    text = "<!-- mark:begin v1.0.0 -->\nstale, no end marker\n"
    result = splice(text, "NEW\n", BEGIN_RE, END)
    assert result == text.rstrip("\n") + "\n\nNEW\n"
