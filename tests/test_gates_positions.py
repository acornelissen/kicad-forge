"""A finding says where on the board it is, and a notice is printed once.

One layout run printed a single annular_width finding 22 times with no
coordinates: nothing said which 22 vias. KiCad's DRC report gives each item
it names a position, in millimetres on the page, as its own editor shows.
"""

import json

from kforge.cli import main
from kforge.gates.base import Context, Finding, finish
from kforge.gates.pcb_drc import PcbDrc
from kforge.gates.pcb_drc_other import PcbDrcOther
from kforge.gates.pcb_silk import PcbSilk

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'
SCH = '(kicad_sch (version 20260306) (symbol (lib_id "Device:R") (property "Reference" "R1")))'


def _item(text, x, y):
    return {"description": text, "pos": {"x": x, "y": y}}


def _run(tmp_path, monkeypatch, gate, report):
    from kforge.gates import base

    report = {"violations": [], "unconnected_items": [], **report}
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    return gate.run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))


DANGLING = {
    "type": "via_dangling",
    "description": "Via is not connected or connected on only one layer",
    "items": [_item("Via [CS12] on F.Cu - B.Cu", 44.7, 26.5)],
}


def test_a_drc_finding_carries_where_kicad_put_its_first_item(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, PcbDrc(), {"violations": [DANGLING]})
    (finding,) = r.findings
    assert finding.at == ((44.7, 26.5),)
    assert "44.7" not in finding.detail  # the words stay the same, so they group


def test_a_silk_finding_carries_it_too(tmp_path, monkeypatch):
    clipped = {
        "type": "silk_over_copper",
        "description": "Silkscreen clipped by solder mask",
        "items": [
            _item("Circle of U5 on B.Silkscreen", 32.81, 29.71),
            _item("Pad 1 [/driver/N$2] of R7 on B.Cu", 32.48, 29.59),
        ],
    }
    r = _run(tmp_path, monkeypatch, PcbSilk(), {"violations": [clipped]})
    assert [f.at for f in r.findings if f.key.startswith("silk_over_copper")] == [
        ((32.81, 29.71),)
    ]


def test_an_unrouted_net_lists_each_missing_connection(tmp_path, monkeypatch):
    missing = [
        {
            "type": "unconnected_items",
            "description": "Missing connection between items",
            "items": [_item(f"Pad {n} [/SDA] of U1 on F.Cu", x, 5.0), _item("Via [/SDA]", 9, 9)],
        }
        for n, x in ((1, 10.0), (2, 20.0))
    ]  # fmt: skip
    r = _run(tmp_path, monkeypatch, PcbDrc(), {"unconnected_items": missing})
    (finding,) = r.findings
    assert finding.at == ((10.0, 5.0), (20.0, 5.0))


def test_a_violation_kicad_gives_no_item_has_no_position(tmp_path, monkeypatch):
    sliver = {"type": "via_dangling", "description": "d", "items": []}
    r = _run(tmp_path, monkeypatch, PcbDrc(), {"violations": [sliver]})
    assert r.findings[0].at == ()


# --- a category no gate owns: the notice once, not on every finding

UNOWNED = [
    {
        "type": "track_angle",
        "description": "Track angle too acute",
        "items": [_item(f"Track [/N{n}] on F.Cu", float(n), 2.0)],
    }
    for n in range(1, 4)
] + [
    {
        "type": "a_category_from_the_future",
        "description": "Something new",
        "items": [_item("Pad 1 of R9 on F.Cu", 7.0, 7.0)],
    }
]


def test_a_category_no_gate_owns_is_explained_once(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, PcbDrcOther(), {"violations": UNOWNED})
    assert [f.detail for f in r.findings] == [
        "Track angle too acute",
        "Track angle too acute",
        "Track angle too acute",
        "Something new",
    ]
    assert len(r.notes) == 2
    future, angle = sorted(r.notes)
    assert future.startswith("a_category_from_the_future: ")
    assert "kforge.gates.drc_types" in future
    assert angle.startswith("track_angle: no gate owns this category yet")


# --- what a person and a program are shown


def _placed(monkeypatch, findings, notes=()):
    from kforge import gates

    class Placed:
        id, stages, origin = "PLACED", frozenset({"sch"}), "22 rings, no coordinates"
        what = "a test stub"

        def run(self, ctx):
            return finish(self, ctx, list(findings), "looked", notes=notes)

    monkeypatch.setattr(gates, "all_gates", lambda: [Placed()])


def _lines(tmp_path, capsys, *extra):
    (tmp_path / "b.kicad_sch").write_text(SCH)
    main(["gate", "--stage", "sch", "--repo", str(tmp_path), *extra])
    return capsys.readouterr().out.splitlines()


def test_a_finding_is_printed_with_its_position(tmp_path, capsys, monkeypatch):
    _placed(
        monkeypatch, [Finding(key="via:CS12", detail="via hangs", at=((44.7, 26.5),))]
    )
    assert "        [via:CS12] via hangs, at (44.70, 26.50) mm" in _lines(
        tmp_path, capsys
    )


def test_a_repeated_finding_names_its_first_places_and_counts_the_rest(
    tmp_path, capsys, monkeypatch
):
    rings = [
        Finding(key="annular", detail="ring is thin", at=((float(n), 1.0),))
        for n in range(22)
    ]
    _placed(monkeypatch, rings)
    lines = _lines(tmp_path, capsys)
    assert (
        "        [annular] ring is thin (x22), at (0.00, 1.00), (1.00, 1.00), "
        "(2.00, 1.00), (3.00, 1.00) mm and 18 more"
    ) in lines

    every = _lines(tmp_path, capsys, "--all")
    (line,) = [x for x in every if x.startswith("        [annular]")]
    assert "(21.00, 1.00) mm" in line and "more" not in line


def test_a_gates_notes_are_printed_once_under_its_findings(
    tmp_path, capsys, monkeypatch
):
    same = [Finding(key=f"k{n}", detail="clipped") for n in range(3)]
    _placed(monkeypatch, same, notes=["silk_edge_clearance: no gate owns it yet"])
    lines = _lines(tmp_path, capsys)
    assert lines.count("        note: silk_edge_clearance: no gate owns it yet") == 1
    assert lines.index("        [k2] clipped") < lines.index(
        "        note: silk_edge_clearance: no gate owns it yet"
    )


def test_json_carries_positions_and_notes(tmp_path, capsys, monkeypatch):
    _placed(
        monkeypatch,
        [
            Finding(key="via:CS12", detail="via hangs", at=((44.7, 26.5),)),
            Finding(key="R1", detail="no position known"),
        ],
        notes=["read this once"],
    )
    (tmp_path / "b.kicad_sch").write_text(SCH)
    main(["gate", "--stage", "sch", "--repo", str(tmp_path), "--json"])
    (gate,) = json.loads(capsys.readouterr().out)["gates"]
    assert gate["findings"] == [
        {"key": "via:CS12", "detail": "via hangs", "at": [[44.7, 26.5]]},
        {"key": "R1", "detail": "no position known"},
    ]
    assert gate["notes"] == ["read this once"]
