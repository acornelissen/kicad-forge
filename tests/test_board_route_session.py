"""board route on KiCad 10 and 11 alike, with Freerouting's answer recorded.

The sessions in fixtures/board are what Freerouting 2.4.1 returned for the
example board's DSN on KiCad 10 (10 passes): a whole re-route (--fresh) and
a route of SDA alone (--net). A stand-in for Java hands them back, so this
needs no Java and no router, and the same session goes through pcbnew on
KiCad 10 and the IPC API on KiCad 11. The counts are what kforge's pcbnew
route left on the example from those sessions."""

import shutil
import stat
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "qwiic-power"
FIX = Path(__file__).resolve().parent / "fixtures" / "board"


def _route(tmp_path, monkeypatch, form: str):
    from kforge.board import route
    from kforge.board.edits import routed_items

    for f in EXAMPLE.glob("qwiic-power.kicad_*"):
        shutil.copy(f, tmp_path / f.name)
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    ses = FIX / ("qwiic-power-fresh.ses" if form == "fresh" else "qwiic-power-sda.ses")
    given = tmp_path / "given.dsn"
    java = tmp_path / "java"
    # route runs java [JVM options] -jar JAR -de DSN -do SES ...
    java.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  -version) echo 'openjdk version \"25.0.1\"' >&2 ;;\n"
        '  *) while [ "$1" != -de ]; do shift; done\n'
        f'     cp -f "$2" "{given}"; cp -f "{ses}" "$4" ;;\n'
        "esac\n"
    )
    java.chmod(java.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("KFORGE_JAVA", str(java))
    jar = tmp_path / "freerouting.jar"
    jar.write_bytes(b"")
    before = routed_items(pcb)
    if form == "fresh":
        report = route(pcb, jar=jar, fresh=True)
    else:
        # route --net leaves a net with nothing unconnected alone, and SDA
        # is whole on the example: open it so the router is asked for it.
        from kforge.board import unroute

        unroute(pcb, nets=["SDA"])
        report = route(pcb, jar=jar, nets=["SDA"])
    after = routed_items(pcb)
    assert "(place U1 " in given.read_text()  # KiCad's export reached the router
    assert report.tracks == sum(i.kind == "segment" for i in after)
    assert report.vias == sum(i.kind == "via" for i in after)
    assert (report.tracks, report.vias) == ((81, 2) if form == "fresh" else (81, 0))
    if form == "net":
        # Nothing but SDA moved, and nothing held for the router stays locked.
        def others(items):
            return sorted(
                (i.kind, i.net, i.at, i.ends) for i in items if i.net != "SDA"
            )

        assert others(after) == others(before)
        assert not any(i.locked for i in after)
    return pcb


@pytest.mark.kicad
@pytest.mark.pcbnew
@pytest.mark.parametrize("form", ["fresh", "net"])
def test_route_applies_the_routers_session_on_kicad_10(tmp_path, monkeypatch, form):
    _route(tmp_path, monkeypatch, form)


@pytest.mark.kicad
@pytest.mark.ipc
@pytest.mark.parametrize("form", ["fresh", "net"])
def test_route_applies_the_routers_session_on_kicad_11(tmp_path, monkeypatch, form):
    pcb = _route(tmp_path, monkeypatch, form)
    assert '(generator_version "11.' in pcb.read_text()


@pytest.mark.kicad
@pytest.mark.ipc
def test_the_same_route_on_kicad_11_gives_the_same_board(tmp_path, monkeypatch):
    """KiCad gives the items it imports from a session random ids, and
    writes items in id order, so two identical routes on KiCad 11 wrote two
    different boards. kforge gives them ids that follow from the board and
    the routed copper, as KiCad 10's seeded run does."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = _route(tmp_path / "a", monkeypatch, "fresh")
    b = _route(tmp_path / "b", monkeypatch, "fresh")
    assert a.read_bytes() == b.read_bytes()
