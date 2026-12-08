"""What to say about a reply that was not what a service's API sends.

A reply is somebody else's text, and it is never printed as it arrived. A
web page runs to lines of markup that bury the finding it lands in, and a
terminal acts on a control character whoever sent it. So an error names
the kind of reply, and quotes at most a short, printable start of it.
"""

from __future__ import annotations

_SHOWN = 80


def printable(text: str) -> str:
    """TEXT with each character a terminal would act on written out."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def shown(text: object, limit: int = _SHOWN) -> str:
    """The start of TEXT on one line, with nothing a terminal would act on."""
    flat = " ".join(str(text).split())
    return printable(flat[:limit]) + ("..." if len(flat) > limit else "")


def is_web_page(text: str) -> bool:
    """A page for a browser where an API's data should be: what a service
    sends when it is limiting requests, or has put a challenge in the way."""
    return text.lstrip()[:20].lower().startswith(("<!doctype", "<html"))


def not_json(text: str) -> str:
    """Why TEXT, which should have been JSON, could not be read as it."""
    if is_web_page(text):
        return (
            "not JSON: the service sent a web page where its data should be. "
            "It may be limiting requests; wait a minute and run this again"
        )
    if not text.strip():
        return "not JSON: the service sent an empty reply"
    return f"not JSON; the reply began: {shown(text)}"
