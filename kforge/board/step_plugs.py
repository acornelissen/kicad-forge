"""Mated plugs, added to a board STEP as solids of their own.

A receptacle's model is all a board STEP holds of a connector; the plug in
it, which a case has to make room for, is not there. For each fitted part
with a plug fact (kforge/facts/plugs), this works out the room its plug
takes up, placed on the part's body in the STEP, and writes it into the
file as one more occurrence of the board assembly, named
"<ref> mated plug". A tool that reads every solid in the file, as a fit
check does, then keeps clear of the plug as it does of the parts.

Each envelope is a prism: a box for a plug that goes in one way, and for
one that turns on its post, the 24-sided prism around its circle. Plane
faces only, so any STEP reader takes it, and the prism holds the whole
circle, so a check against it can only err on the side of room.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from kforge import ForgeError
from kforge.board.step_bodies import _IDENTITY, Body, _from_frame, _length_scale, _Step
from kforge.facts.plugs import PlugFact
from kforge.model import Design, Part, library_basename

SIDES_AROUND = 24


@dataclass(frozen=True)
class Plug:
    """One envelope, in the STEP's frame and millimetres: a convex outline,
    counter-clockwise seen from above, and the z it runs between."""

    name: str
    outline: tuple[tuple[float, float], ...]
    z0: float
    z1: float


def _to_step(part: Part, u: float, v: float) -> tuple[float, float]:
    """A vector in the footprint's own frame (x right, y down, as drawn on
    the front) as the same vector in the STEP's frame, which is y up. A
    part on the back is stored mirrored in y, and turned by its angle the
    way vias.absolute_point turns a stored point."""
    if part.side == "B":
        v = -v
    rad = math.radians(-(part.rotation_deg or 0.0))
    dx = u * math.cos(rad) - v * math.sin(rad)
    dy = u * math.sin(rad) + v * math.cos(rad)
    return dx, -dy


def _heights(part: Part, fact: PlugFact, face: float) -> tuple[float, float]:
    if part.side == "B":
        return face - fact.height_mm, face - fact.base_mm
    return face + fact.base_mm, face + fact.height_mm


def plug(part: Part, fact: PlugFact, body: Body, face: float) -> Plug:
    """Where `part`'s plug sits, from its fact and its body in the STEP,
    whose box centre the fact's positions are measured from."""
    want = library_basename(fact.footprint)
    if library_basename(part.footprint) != want:
        raise ForgeError(
            f"{part.ref} ({fact.ident.label}): its plug fact is measured on "
            f"footprint {want}, and this board's is "
            f"{library_basename(part.footprint)}: add a plug fact for it in "
            f"kforge.facts/plugs/{fact.ident.key.filename}"
        )
    lo, hi = body.box.lo, body.box.hi
    cx, cy = (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2
    z0, z1 = _heights(part, fact, face)
    name = f"{part.ref} mated plug"
    if fact.kind == "turns":
        dx, dy = _to_step(part, *fact.axis_mm)
        r = fact.reach_mm / math.cos(math.pi / SIDES_AROUND)
        outline = tuple(
            (
                cx + dx + r * math.cos(2 * math.pi * (i + 0.5) / SIDES_AROUND),
                cy + dy + r * math.sin(2 * math.pi * (i + 0.5) / SIDES_AROUND),
            )
            for i in range(SIDES_AROUND)
        )
        return Plug(name, outline, z0, z1)
    if (part.rotation_deg or 0.0) % 90:
        raise ForgeError(
            f"{part.ref} ({fact.ident.label}) is turned {part.rotation_deg:g} degrees: "
            "kforge places a plug that goes in one way only at a multiple of 90"
        )
    u, v = {"+x": (1, 0), "-x": (-1, 0), "+y": (0, 1), "-y": (0, -1)}[fact.side]
    dx, dy = (round(c) for c in _to_step(part, u, v))
    half = fact.width_mm / 2
    if dx:
        edge = hi[0] if dx > 0 else lo[0]
        xs = sorted((edge, edge + dx * fact.length_mm))
        ys = [cy - half, cy + half]
    else:
        edge = hi[1] if dy > 0 else lo[1]
        ys = sorted((edge, edge + dy * fact.length_mm))
        xs = [cx - half, cx + half]
    outline = ((xs[0], ys[0]), (xs[1], ys[0]), (xs[1], ys[1]), (xs[0], ys[1]))
    return Plug(name, outline, z0, z1)


def plugs_for(
    design: Design,
    found: dict[str, Body],
    face: dict[str, float],
    facts: dict[str, PlugFact],
) -> list[Plug]:
    """The plug of every part in `design` that has a plug fact, which must
    have a body in the STEP to sit on. `facts` is each part's plug fact by
    reference (kforge.board.step.facts_by_ref)."""
    out = []
    for part in sorted(design.parts.values(), key=lambda p: p.ref):
        fact = facts.get(part.ref)
        if fact is None or part.dnp:
            continue
        side = "B" if part.side == "B" else "F"
        if part.ref not in found or side not in face:
            raise ForgeError(
                f"{part.ref} ({fact.ident.label}) has a plug fact, and no body in the "
                "STEP to place its plug on: give its footprint a 3D model"
            )
        out.append(plug(part, fact, found[part.ref], face[side]))
    return out


# Writing.


def _real(v: float) -> str:
    text = f"{v:.6f}".rstrip("0")
    return "0." if text in ("-0.", "0.") else text


def _quote(text: str) -> str:
    """A STEP string, all ASCII: a quote and a backslash doubled, anything
    past ASCII as \\X2\\hhhh\\X0\\ (ISO 10303-21's escape)."""
    out = []
    for ch in text:
        if ch in "'\\":
            out.append(ch * 2)
        elif " " <= ch <= "~":
            out.append(ch)
        elif ord(ch) <= 0xFFFF:
            out.append(f"\\X2\\{ord(ch):04X}\\X0\\")
        else:
            out.append("?")
    return "'" + "".join(out) + "'"


class _Writer:
    def __init__(self, first: int):
        self.next = first
        self.lines: list[str] = []

    def add(self, body: str) -> int:
        n = self.next
        self.next += 1
        self.lines.append(f"#{n} = {body};")
        return n

    def point(self, p) -> int:
        return self.add(f"CARTESIAN_POINT('',({','.join(_real(c) for c in p)}))")

    def direction(self, d) -> int:
        return self.add(f"DIRECTION('',({','.join(_real(c) for c in d)}))")

    def axis(self, origin, z, x) -> int:
        return self.add(
            f"AXIS2_PLACEMENT_3D('',#{self.point(origin)},"
            f"#{self.direction(z)},#{self.direction(x)})"
        )

    def prism(self, outline, z0: float, z1: float) -> int:
        """A MANIFOLD_SOLID_BREP: `outline` (convex, counter-clockwise from
        above) run from z0 up to z1. Every face is planar; each loop runs
        counter-clockwise about its face's outward normal."""
        n = len(outline)
        low = [
            self.add(f"VERTEX_POINT('',#{self.point((x, y, z0))})") for x, y in outline
        ]
        high = [
            self.add(f"VERTEX_POINT('',#{self.point((x, y, z1))})") for x, y in outline
        ]

        def edge(a, b, pa, pb) -> int:
            d = [q - p for p, q in zip(pa, pb)]
            length = math.sqrt(sum(c * c for c in d))
            way = self.direction([c / length for c in d])
            vector = self.add(f"VECTOR('',#{way},{_real(length)})")
            line = self.add(f"LINE('',#{self.point(pa)},#{vector})")
            return self.add(f"EDGE_CURVE('',#{a},#{b},#{line},.T.)")

        def at(i, z):
            return (outline[i % n][0], outline[i % n][1], z)

        bottom = [
            edge(low[i], low[(i + 1) % n], at(i, z0), at(i + 1, z0)) for i in range(n)
        ]
        top = [
            edge(high[i], high[(i + 1) % n], at(i, z1), at(i + 1, z1)) for i in range(n)
        ]
        rise = [edge(low[i], high[i], at(i, z0), at(i, z1)) for i in range(n)]

        def face(edges, origin, normal, ref) -> int:
            oriented = [self.add(f"ORIENTED_EDGE('',*,*,#{e},{s})") for e, s in edges]
            loop = self.add(f"EDGE_LOOP('',({','.join(f'#{o}' for o in oriented)}))")
            bound = self.add(f"FACE_OUTER_BOUND('',#{loop},.T.)")
            plane = self.add(f"PLANE('',#{self.axis(origin, normal, ref)})")
            return self.add(f"ADVANCED_FACE('',(#{bound}),#{plane},.T.)")

        faces = []
        for i in range(n):
            (x0, y0), (x1, y1) = outline[i], outline[(i + 1) % n]
            length = math.hypot(x1 - x0, y1 - y0)
            along = ((x1 - x0) / length, (y1 - y0) / length, 0.0)
            out = (along[1], -along[0], 0.0)
            faces.append(
                face(
                    [(bottom[i], ".T."), (rise[(i + 1) % n], ".T."),
                     (top[i], ".F."), (rise[i], ".F.")],
                    at(i, z0), out, along,
                )
            )  # fmt: skip
        faces.append(face([(e, ".T.") for e in top], at(0, z1), (0, 0, 1), (1, 0, 0)))
        faces.append(
            face(
                [(e, ".F.") for e in reversed(bottom)], at(0, z0), (0, 0, -1), (1, 0, 0)
            )
        )
        shell = self.add(f"CLOSED_SHELL('',({','.join(f'#{f}' for f in faces)}))")
        return self.add(f"MANIFOLD_SOLID_BREP('',#{shell})")


def _assembly(step: _Step):
    """The board's top: (its product definition, its shape representation,
    that representation's context, an identity placement among its items,
    the application context)."""
    tops = set()
    for n in step.by_type.get("NEXT_ASSEMBLY_USAGE_OCCURRENCE", []):
        nauo = step.get(n).get("NEXT_ASSEMBLY_USAGE_OCCURRENCE")
        if nauo is not None:
            tops.add(int(nauo[3]))
    children = {
        int(step.get(n)["NEXT_ASSEMBLY_USAGE_OCCURRENCE"][4])
        for n in step.by_type.get("NEXT_ASSEMBLY_USAGE_OCCURRENCE", [])
    }
    tops -= children
    if len(tops) != 1:
        raise ForgeError("the STEP has no single top assembly to add plugs to")
    top = tops.pop()
    rep = None
    for n in step.by_type.get("SHAPE_DEFINITION_REPRESENTATION", []):
        sdr = step.get(n).get("SHAPE_DEFINITION_REPRESENTATION")
        pds = step.get(sdr[0]).get("PRODUCT_DEFINITION_SHAPE") if sdr else None
        if sdr and pds is not None and int(pds[2]) == top:
            rep = int(sdr[1])
    if rep is None:
        raise ForgeError("the STEP's top assembly has no shape to add plugs to")
    args = next(iter(step.get(rep).values()))
    identity = next(
        (
            int(item)
            for item in args[1]
            if step.has(int(item), "AXIS2_PLACEMENT_3D")
            and _from_frame(step.frame(int(item))) == _IDENTITY
        ),
        None,
    )
    if identity is None:
        raise ForgeError("the STEP's top assembly has no origin to place plugs at")
    contexts = step.by_type.get("APPLICATION_CONTEXT", [])
    if not contexts:
        raise ForgeError("the STEP has no application context")
    return top, rep, int(args[2]), identity, contexts[0]


def add_plugs(text: str, found: list[Plug]) -> str:
    """`text`, a board STEP from KiCad, with each plug added as an
    occurrence of the board assembly named for it."""
    if not found:
        return text
    end = text.rfind("ENDSEC;")
    return text[:end] + plug_records(text, found) + text[end:]


def add_plugs_to_file(path, found: list[Plug], text: str) -> None:
    """Add each plug to the STEP file at `path`, whose contents read as
    `text`. The records go into the file's own bytes, so nothing KiCad
    wrote is changed by being read and written back."""
    if not found:
        return
    raw = path.read_bytes()
    end = raw.rfind(b"ENDSEC;")
    block = plug_records(text, found).encode("ascii")
    path.write_bytes(raw[:end] + block + raw[end:])


def plug_records(text: str, found: list[Plug]) -> str:
    """The records that add each plug to `text`, a board STEP from KiCad,
    as an occurrence of the board assembly named for it: ASCII, one record
    a line, to go before the DATA section's ENDSEC."""
    if text.rfind("ENDSEC;") < text.find("DATA;"):
        raise ForgeError("the STEP's DATA section has no end")
    step = _Step(text)
    scale = _length_scale(step)
    top, rep, context, identity, app = _assembly(step)
    w = _Writer(max(step.raw) + 1)
    for k, p in enumerate(found, 1):
        outline = tuple((x / scale, y / scale) for x, y in p.outline)
        name = _quote(p.name)
        origin = w.axis((0, 0, 0), (0, 0, 1), (1, 0, 0))
        solid = w.prism(outline, p.z0 / scale, p.z1 / scale)
        shape = w.add(
            f"ADVANCED_BREP_SHAPE_REPRESENTATION({name},(#{origin},#{solid}),#{context})"
        )
        product_context = w.add(f"PRODUCT_CONTEXT('',#{app},'mechanical')")
        product = w.add(f"PRODUCT({name},{name},'',(#{product_context}))")
        formation = w.add(f"PRODUCT_DEFINITION_FORMATION('','',#{product})")
        definition_context = w.add(
            f"PRODUCT_DEFINITION_CONTEXT('part definition',#{app},'design')"
        )
        definition = w.add(
            f"PRODUCT_DEFINITION('design','',#{formation},#{definition_context})"
        )
        w.add(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,(#{product}))")
        pds = w.add(f"PRODUCT_DEFINITION_SHAPE('','',#{definition})")
        w.add(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{shape})")
        transform = w.add(f"ITEM_DEFINED_TRANSFORMATION('','',#{origin},#{identity})")
        relation = w.add(
            f"( REPRESENTATION_RELATIONSHIP('','',#{shape},#{rep}) "
            f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#{transform}) "
            "SHAPE_REPRESENTATION_RELATIONSHIP() )"
        )
        usage = w.add(
            f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('plug-{k}',{name},'',#{top},#{definition},$)"
        )
        placement = w.add(
            f"PRODUCT_DEFINITION_SHAPE('Placement','Placement of an item',#{usage})"
        )
        w.add(f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{relation},#{placement})")
    return "\n".join(w.lines) + "\n"
