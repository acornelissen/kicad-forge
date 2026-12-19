"""Set a board's stackup: its copper finish, copper weights, and each
dielectric's thickness, relative permittivity (Er) and type (core or
prepreg).

pcbnew's SWIG API does not wrap BOARD_STACKUP (GetStackupDescriptor
returns an opaque object), so none of these can be set through pcbnew, and
without them FAB-STACKUP sees no finish and FAB-DFM no copper weight.
This is the one place kforge edits a board file as text, by permission and
for that reason only. It is held narrow:

  * Only the (stackup ...) block inside (setup ...) and the board's
    (general (thickness ...)) are written; everything else in the file is
    spliced back byte for byte.
  * A board with no stackup gets one if it has two copper layers, with one
    core making up the declared thickness. A multilayer board gets one only
    when its caller names the inner copper and every dielectric: how its
    thickness splits into cores and prepregs is a fab decision kforge does
    not guess, and the board's thickness becomes the sum.
  * Changing a thickness in an existing stackup changes the board's total
    thickness; (general (thickness ...)) is set to the new sum, as KiCad's
    Board Setup does, and the report says so.
  * set_stackup then has kicad-cli plot the gerber job file and checks
    that KiCad reads back the finish and thickness written. If not, the
    original file is put back.
"""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.kicad import _run
from kforge.model.from_pcb import _copper_layers, load_pcb
from kforge.sexpr import child_span, close_span, parse

_OZ_MM = 0.035
_MASK_MM = 0.01
_OUTER = ("F.Cu", "B.Cu")


@dataclass
class StackupReport:
    finish: str
    copper_mm: dict[str, float]
    thickness_mm: float
    created: bool


def _fmt(mm: float) -> str:
    return f"{round(mm, 6):g}"


def _new_stackup(copper: tuple[str, ...], board_mm: float, cu_mm: float) -> str:
    if len(copper) != 2:
        raise ForgeError(
            f"the board has {len(copper)} copper layers and no stackup; kforge "
            "creates one only for 2 copper layers. Set this board's cores and "
            "prepregs once in Board Setup, then kforge can set its finish and copper"
        )
    core = board_mm - 2 * cu_mm - 2 * _MASK_MM
    if core <= 0:
        raise ForgeError(
            f"{_fmt(cu_mm)} mm copper on each side is thicker than the board "
            f"({_fmt(board_mm)} mm) leaves room for"
        )
    t = "\t\t\t"

    def layer(name: str, kind: str, extra: str = "") -> str:
        return f'{t}(layer "{name}"\n{t}\t(type "{kind}")\n{extra}{t})\n'

    def thick(mm: float) -> str:
        return f"{t}\t(thickness {_fmt(mm)})\n"

    return (
        "\t\t(stackup\n"
        + layer("F.SilkS", "Top Silk Screen")
        + layer("F.Paste", "Top Solder Paste")
        + layer("F.Mask", "Top Solder Mask", thick(_MASK_MM))
        + layer("F.Cu", "copper", thick(cu_mm))
        + layer(
            "dielectric 1",
            "core",
            thick(core) + f'{t}\t(material "FR4")\n{t}\t(epsilon_r 4.5)\n'
            f"{t}\t(loss_tangent 0.02)\n",
        )
        + layer("B.Cu", "copper", thick(cu_mm))
        + layer("B.Mask", "Bottom Solder Mask", thick(_MASK_MM))
        + layer("B.Paste", "Bottom Solder Paste")
        + layer("B.SilkS", "Bottom Silk Screen")
        + '\t\t\t(copper_finish "FINISH")\n'
        + "\t\t\t(dielectric_constraints no)\n"
        + "\t\t)\n"
    )


def _new_multilayer(
    copper: tuple[str, ...],
    cu_mm: float,
    inner_mm: float | None,
    dielectric_mm: dict[int, float],
) -> str:
    """A multilayer stackup built only from what the caller names: every
    dielectric's thickness and the inner copper weight. Its types follow how
    a multilayer board is laminated, prepreg against each outer foil and
    cores and prepregs alternating between; the thicknesses are the caller's.
    """
    n = len(copper)
    want = set(range(1, n))
    if inner_mm is None or set(dielectric_mm) != want:
        raise ForgeError(
            f"the board has {n} copper layers and no stackup; kforge creates one "
            f"only when the inner copper weight and every dielectric "
            f"(1-{n - 1}) are named, because how a {n}-layer board splits into "
            "cores and prepregs is the fab's decision, not kforge's. Name them, "
            "or set them once in Board Setup"
        )
    inner = sorted((c for c in copper if c not in _OUTER), key=lambda c: int(c[2:-3]))
    order = ["F.Cu", *inner, "B.Cu"]
    t = "\t\t\t"

    def layer(name: str, kind: str, extra: str = "") -> str:
        return f'{t}(layer "{name}"\n{t}\t(type "{kind}")\n{extra}{t})\n'

    def thick(mm: float) -> str:
        return f"{t}\t(thickness {_fmt(mm)})\n"

    fr4 = f'{t}\t(material "FR4")\n{t}\t(epsilon_r 4.5)\n{t}\t(loss_tangent 0.02)\n'
    out = (
        "\t\t(stackup\n"
        + layer("F.SilkS", "Top Silk Screen")
        + layer("F.Paste", "Top Solder Paste")
        + layer("F.Mask", "Top Solder Mask", thick(_MASK_MM))
    )
    for i, name in enumerate(order):
        out += layer(name, "copper", thick(cu_mm if name in _OUTER else inner_mm))
        if i < n - 1:
            kind = "prepreg" if (i + 1) % 2 else "core"
            out += layer(f"dielectric {i + 1}", kind, thick(dielectric_mm[i + 1]) + fr4)
    return (
        out
        + layer("B.Mask", "Bottom Solder Mask", thick(_MASK_MM))
        + layer("B.Paste", "Bottom Solder Paste")
        + layer("B.SilkS", "Bottom Silk Screen")
        + '\t\t\t(copper_finish "FINISH")\n'
        + "\t\t\t(dielectric_constraints no)\n"
        + "\t\t)\n"
    )


def _set_thickness(block: str, name: str, mm: float) -> str:
    """Set one stackup layer's (thickness ...) inside the stackup block."""
    span = _layer_span(block, name)
    if span is None:
        raise ForgeError(f'the stackup has no layer "{name}"')
    body = block[span[0] : span[1]]
    th = child_span(body, 0, len(body), "thickness")
    if th is None:
        raise ForgeError(f"stackup layer {name} carries no thickness")
    body = body[: th[0]] + f"(thickness {_fmt(mm)})" + body[th[1] :]
    return block[: span[0]] + body + block[span[1] :]


def _inner_copper(block: str) -> list[str]:
    return [
        layer.atom()
        for layer in parse(block).all("layer")
        if layer.atoms()
        and (kind := layer.first("type"))
        and kind.atoms()
        and kind.atom() == "copper"
        and layer.atom() not in _OUTER
    ]


def _edit_stackup(
    block: str,
    finish: str | None,
    cu_mm: float | None,
    inner_mm: float | None = None,
    dielectric_mm: dict[int, float] | None = None,
) -> str:
    """Set the finish, copper and dielectric thicknesses inside one stackup
    block."""
    if finish is not None:
        span = child_span(block, 0, len(block), "copper_finish")
        new = f'(copper_finish "{finish}")'
        if span:
            block = block[: span[0]] + new + block[span[1] :]
        else:
            cut = block.rindex(")")
            block = block[:cut] + f"\t{new}\n\t\t" + block[cut:]
    if cu_mm is not None:
        for name in _OUTER:
            if _layer_span(block, name) is not None:
                block = _set_thickness(block, name, cu_mm)
    if inner_mm is not None:
        inner = _inner_copper(block)
        if not inner:
            raise ForgeError("the stackup has no inner copper to set")
        for name in inner:
            block = _set_thickness(block, name, inner_mm)
    for n, mm in (dielectric_mm or {}).items():
        name = f"dielectric {n}"
        span = _layer_span(block, name)
        if span is None:
            raise ForgeError(f'the stackup has no layer "{name}"')
        if _has_sublayers(block[span[0] : span[1]]):
            raise ForgeError(
                f"{name} has sublayers; one thickness cannot say how it splits "
                "across them. Set it in Board Setup"
            )
        block = _set_thickness(block, name, mm)
    return block


def _set_er(block: str, n: int, er: float) -> str:
    """Set "dielectric n"'s relative permittivity. A fab quotes it per
    material: JLCPCB's JLC04161H-7628 is 4.4 for its prepreg and 4.6 for
    its core, where kforge wrote 4.5 for every dielectric, and that is the
    difference between a USB pair at 90 ohms and not (MRBP v3)."""
    name = f"dielectric {n}"
    span = _layer_span(block, name)
    if span is None:
        raise ForgeError(f'the stackup has no layer "{name}"')
    body = block[span[0] : span[1]]
    if _has_sublayers(body):
        raise ForgeError(
            f"{name} has sublayers; one Er cannot say which of them it is. "
            "Set it in Board Setup"
        )
    new = f"(epsilon_r {_fmt(er)})"
    er_span = child_span(body, 0, len(body), "epsilon_r")
    if er_span is not None:
        body = body[: er_span[0]] + new + body[er_span[1] :]
    else:
        th = child_span(body, 0, len(body), "thickness")
        if th is None:
            raise ForgeError(f"stackup layer {name} carries no thickness")
        indent = body[body.rindex("\n", 0, th[0]) + 1 : th[0]]
        body = body[: th[1]] + "\n" + indent + new + body[th[1] :]
    return block[: span[0]] + body + block[span[1] :]


_DIELECTRIC_TYPES = ("core", "prepreg")


def _set_type(block: str, n: int, kind: str) -> str:
    """Set "dielectric n"'s type, core or prepreg. A standard 4-layer is
    prepreg against each outer foil and a core between; dyad.ink's two
    boards called the same build each way round, and only Board Setup
    could change it."""
    name = f"dielectric {n}"
    span = _layer_span(block, name)
    if span is None:
        raise ForgeError(f'the stackup has no layer "{name}"')
    body = block[span[0] : span[1]]
    if _has_sublayers(body):
        raise ForgeError(
            f"{name} has sublayers; one type cannot say which of them it is. "
            "Set it in Board Setup"
        )
    t = child_span(body, 0, len(body), "type")
    if t is None:
        raise ForgeError(f"stackup layer {name} carries no type")
    body = body[: t[0]] + f'(type "{kind}")' + body[t[1] :]
    return block[: span[0]] + body + block[span[1] :]


def _layer_span(block: str, name: str) -> tuple[int, int] | None:
    i = block.find(f'(layer "{name}"')
    return (i, close_span(block, i)) if i >= 0 else None


def _has_sublayers(layer_text: str) -> bool:
    """KiCad marks each further sublayer of a dielectric with a bare
    `addsublayer` word among the layer's children, followed by that
    sublayer's own (thickness ...) and material. It is not a node: looking
    for "(addsublayer" never matched a file KiCad wrote."""
    return "addsublayer" in parse(layer_text).atoms()


def _stackup_sum(block: str) -> float:
    """Every thickness in the stackup: a dielectric of several sublayers
    carries one for each, and all of them are board."""
    root = parse(block)
    return sum(
        float(t.atom())
        for layer in root.all("layer")
        for t in layer.all("thickness")
        if t.atoms()
    )


def stackup_text(
    text: str,
    *,
    finish: str | None,
    copper_oz: float | None,
    inner_copper_oz: float | None = None,
    dielectric_mm: dict[int, float] | None = None,
    dielectric_er: dict[int, float] | None = None,
    dielectric_type: dict[int, str] | None = None,
) -> str:
    """The board file text with its stackup set. Pure: no file is touched."""
    given = [copper_oz, inner_copper_oz, *(dielectric_mm or {}).values()]
    if any(v is not None and v <= 0 for v in given):
        raise ForgeError("every copper weight and dielectric thickness must be above 0")
    if any(er < 1 for er in (dielectric_er or {}).values()):
        raise ForgeError("a dielectric's Er is 1 or more: 1 is a vacuum")
    wrong = [k for k in (dielectric_type or {}).values() if k not in _DIELECTRIC_TYPES]
    if wrong:
        raise ForgeError(f"a dielectric is core or prepreg, not {wrong[0]!r}")
    text = _stackup_text(text, finish, copper_oz, inner_copper_oz, dielectric_mm)
    if not dielectric_er and not dielectric_type:
        return text
    whole = (0, len(text))
    setup = _need_span(text, *whole, "setup")
    stack = child_span(text, *setup, "stackup")
    if stack is None:
        raise ForgeError(
            "the board has no stackup; set its cores and prepregs once in Board "
            "Setup, then kforge can set their Er and type"
        )
    block = text[stack[0] : stack[1]]
    for n, er in sorted((dielectric_er or {}).items()):
        block = _set_er(block, n, er)
    for n, kind in sorted((dielectric_type or {}).items()):
        block = _set_type(block, n, kind)
    return text[: stack[0]] + block + text[stack[1] :]


def _need_span(text: str, start: int, end: int, head: str) -> tuple[int, int]:
    """Where `(head ...)` sits in text[start:end], which the board must have."""
    span = child_span(text, start, end, head)
    if span is None:
        raise ForgeError(f"board file has no ({head} ...) block")
    return span


def _stackup_text(
    text: str,
    finish: str | None,
    copper_oz: float | None,
    inner_copper_oz: float | None,
    dielectric_mm: dict[int, float] | None,
) -> str:
    copper = _copper_layers(parse(text))
    cu_mm = copper_oz * _OZ_MM if copper_oz is not None else None
    inner_mm = inner_copper_oz * _OZ_MM if inner_copper_oz is not None else None
    whole = (0, len(text))
    setup = child_span(text, *whole, "setup")
    general = child_span(text, *whole, "general")
    if setup is None or general is None:
        raise ForgeError("board file has no (setup ...) or (general ...) block")
    stack = child_span(text, *setup, "stackup")
    if stack is None and len(copper) > 2:
        block = _new_multilayer(copper, cu_mm if cu_mm is not None else _OZ_MM,
                                inner_mm, dielectric_mm or {})  # fmt: skip
        block = block.replace("FINISH", finish or "None")
        body_start = text.index("\n", setup[0]) + 1
        text = text[:body_start] + block + text[body_start:]
        general = _need_span(text, 0, len(text), "general")
        g = text[general[0] : general[1]]
        th = child_span(g, 0, len(g), "thickness")
        if th is None:
            raise ForgeError("board declares no thickness in (general ...)")
        g = g[: th[0]] + f"(thickness {_fmt(_stackup_sum(block))})" + g[th[1] :]
        return text[: general[0]] + g + text[general[1] :]
    if stack is None and (inner_mm is not None or dielectric_mm):
        raise ForgeError(
            "the board has no stackup; set its cores and prepregs once in Board "
            "Setup, then kforge can set inner copper and dielectrics"
        )
    if stack is None:
        g = text[general[0] : general[1]]
        th = child_span(g, 0, len(g), "thickness")
        if th is None:
            raise ForgeError("board declares no thickness in (general ...)")
        board_mm = float(g[th[0] : th[1]].split()[1].rstrip(")"))
        block = _new_stackup(copper, board_mm, cu_mm if cu_mm is not None else _OZ_MM)
        block = block.replace("FINISH", finish or "None")
        body_start = text.index("\n", setup[0]) + 1
        return text[:body_start] + block + text[body_start:]

    old = text[stack[0] : stack[1]]
    new = _edit_stackup(old, finish, cu_mm, inner_mm, dielectric_mm)
    text = text[: stack[0]] + new + text[stack[1] :]
    if cu_mm is not None or inner_mm is not None or dielectric_mm:
        general = _need_span(text, 0, len(text), "general")
        g = text[general[0] : general[1]]
        th = _need_span(g, 0, len(g), "thickness")
        total = f"(thickness {_fmt(_stackup_sum(new))})"
        g = g[: th[0]] + total + g[th[1] :]
        text = text[: general[0]] + g + text[general[1] :]
    return text


def _check_dielectrics(
    pcb: Path, wanted: dict[int, float], kinds: dict[int, str]
) -> None:
    """Prove KiCad reads each dielectric's Er and type as written. Its
    gerber job file leaves both out; its IPC-2581 export states them for
    each dielectric (Er to two places), so that is what is read."""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "board.xml"
        _run(["pcb", "export", "ipc2581", "-o", str(out), str(pcb)])
        xml = out.read_text()
    for n, kind in sorted(kinds.items()):
        m = re.search(
            rf'<Spec name="DIELECTRIC_{n}_1">.*?<Property text="Type : (\w+)"/>',
            xml,
            re.DOTALL,
        )
        if m is None or m.group(1) != kind:
            read = m.group(1) if m else "nothing"
            raise ForgeError(f"KiCad reads dielectric {n} as {read}, not {kind}")
    for n, er in sorted(wanted.items()):
        m = re.search(
            rf'<Spec name="DIELECTRIC_{n}_1">.*?type="DIELECTRIC_CONSTANT">\s*'
            r'<Property value="([0-9.]+)"',
            xml,
            re.DOTALL,
        )
        if m is None or abs(float(m.group(1)) - er) > 0.005:
            read = m.group(1) if m else "nothing"
            raise ForgeError(f"KiCad reads dielectric {n}'s Er as {read}, not {er:g}")


def set_stackup(
    pcb: Path,
    *,
    finish: str | None = None,
    copper_oz: float | None = None,
    inner_copper_oz: float | None = None,
    dielectric_mm: dict[int, float] | None = None,
    dielectric_er: dict[int, float] | None = None,
    dielectric_type: dict[int, str] | None = None,
) -> StackupReport:
    """Write the stackup into `pcb`, then prove KiCad reads it back."""
    pcb = Path(pcb)
    original = pcb.read_bytes()
    had_stackup = load_pcb(pcb).stackup.copper_thickness_mm != {}
    pcb.write_text(
        stackup_text(
            original.decode(),
            finish=finish,
            copper_oz=copper_oz,
            inner_copper_oz=inner_copper_oz,
            dielectric_mm=dielectric_mm,
            dielectric_er=dielectric_er,
            dielectric_type=dielectric_type,
        )
    )
    try:
        s = load_pcb(pcb).stackup
        with tempfile.TemporaryDirectory() as td:
            _run(
                [
                    "pcb",
                    "export",
                    "gerbers",
                    "--layers",
                    "F.Cu",
                    "-o",
                    td + "/",
                    str(pcb),
                ]
            )
            (job,) = Path(td).glob("*.gbrjob")
            specs = json.loads(job.read_text())["GeneralSpecs"]
        if finish is not None and specs.get("Finish") != finish:
            raise ForgeError(f"KiCad reads the finish as {specs.get('Finish')!r}")
        if abs(float(specs["BoardThickness"]) - (s.board_thickness_mm or 0)) > 0.0005:
            raise ForgeError(
                f"KiCad reads the board as {specs['BoardThickness']} mm thick, "
                f"kforge wrote {s.board_thickness_mm}"
            )
        if dielectric_er or dielectric_type:
            _check_dielectrics(pcb, dielectric_er or {}, dielectric_type or {})
    except Exception:
        pcb.write_bytes(original)
        raise
    return StackupReport(
        finish=specs.get("Finish", ""),
        copper_mm=s.copper_thickness_mm,
        thickness_mm=float(specs["BoardThickness"]),
        created=not had_stackup,
    )
