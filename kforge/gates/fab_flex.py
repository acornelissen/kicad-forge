"""FAB-FLEX: a flex board must carry what only a flex order needs.

Two things go wrong on a flex board that no rigid check sees:

  * The stiffener has no KiCad layer. JLCPCB reads it from a gerber layer of
    its own, drawn as filled polygons, and a board that draws it on F.Fab
    (where a footprint's notes go) or as an outline orders a flex with no
    stiffener, or one the fab has to guess at. The board names the user
    layer it draws it on, kforge.toml's [boards.<name>] stiffener_layer, and
    every shape there must be a filled rectangle, polygon or circle.
  * The drawing says where the stiffener goes, not what it is. The order
    also needs its side, material and thickness (PI 0.2 mm under a
    connector's fingers), which no file carried. The board declares them
    as stiffener_side ("F" or "B"), stiffener_material and
    stiffener_thickness_mm, and the material and thickness must be ones
    the house lists; `kforge board fab` writes them into the job file.
  * KiCad cannot save a one-copper-layer board: SetCopperLayerCount(1)
    reloads as 2 (KiCad 10.0.3). A single-layer flex is therefore a two-layer
    board with B.Cu left empty, declared with [boards.<name>] layers = 1.
    Anything that lands on B.Cu anyway would either order a second copper
    layer or be dropped from the gerbers without a word.

Only boards whose fab profile is a flex process (flex = true in
kforge/facts/fab/) are checked, so a rigid board never gets an opinion here.

Origin: a single-layer hinge flex, 2026-09-28. Its stiffener was an
unfilled rectangle on F.Fab and `kforge board fab` plotted an empty B.Cu; it
passed the fab gate with three overrides standing in for a flex process
kforge did not know.
"""

from __future__ import annotations

from kforge import ForgeError
from kforge.config import board_table
from kforge.facts import load_fab_profile
from kforge.gates.base import Context, Finding, finish, na

_CLOSED = ("rect", "poly", "circle")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


def _on_b_cu(design) -> list[str]:
    """What sits on B.Cu, as phrases for one finding."""
    out = []
    tracks = sum(1 for t in design.tracks if t.layer == "B.Cu")
    if tracks:
        out.append(_plural(tracks, "track"))
    if design.vias:
        out.append(_plural(len(design.vias), "via"))
    back = sorted(p.ref for p in design.parts.values() if p.side == "B")
    if back:
        out.append(f"parts on the back: {', '.join(back)}")
    pads = sorted(
        f"{p.ref} pad {land.number}"
        for p in design.parts.values()
        if p.side != "B"
        for land in p.lands
        if land.pad_type != "np_thru_hole"
        and ("B.Cu" in land.layers or "*.Cu" in land.layers)
    )
    if pads:
        out.append(f"pads through to B.Cu: {', '.join(pads)}")
    zones = sum(
        1
        for z in design.zone_outlines
        if not z.is_keepout
        and any(layer in ("B.Cu", "F&B.Cu", "*.Cu") for layer in z.layers)
    )
    if zones:
        out.append(_plural(zones, "zone"))
    drawings = sum(1 for g in design.graphics if g.layer == "B.Cu")
    if drawings:
        out.append(_plural(drawings, "drawing"))
    return out


def _spec_text(cfg: dict) -> str:
    keys = ("stiffener_side", "stiffener_material", "stiffener_thickness_mm")
    said = [cfg.get(k) for k in keys]
    if None in said:
        return ""
    side, material, mm = said
    return f", {material} {mm:g} mm on {side}"


def _stiffener_spec(cfg: dict, profile, table: str) -> list[Finding]:
    """What the board says its stiffener is, against what the house lists."""
    findings = []
    side = cfg.get("stiffener_side")
    if side not in ("F", "B"):
        findings.append(
            Finding(
                key="stiffener_side",
                detail=(
                    f'{table} stiffener_side must be "F" or "B", the side the '
                    f"stiffener is bonded to, not {side!r}"
                    if side is not None
                    else f'no stiffener_side in {table}: "F" or "B", the side '
                    "the stiffener is bonded to"
                ),
            )
        )
    listed = {st.material: st for st in profile.stiffeners}
    choices = "; ".join(f"{m} {st.listed()}" for m, st in listed.items())
    material = cfg.get("stiffener_material")
    stiffener = listed.get(material)
    if stiffener is None:
        said = f"{material!r} is not one" if material is not None else "none given"
        findings.append(
            Finding(
                key="stiffener_material",
                detail=(
                    f"stiffener_material in {table}: {said} of the stiffeners "
                    f"{profile.name} lists ({choices or 'none recorded'})"
                ),
            )
        )
    mm = cfg.get("stiffener_thickness_mm")
    if isinstance(mm, bool) or not isinstance(mm, (int, float)):
        findings.append(
            Finding(
                key="stiffener_thickness_mm",
                detail=f"no stiffener_thickness_mm in {table}, a number in mm",
            )
        )
    elif stiffener is not None:
        offered = stiffener.offers(float(mm))
        if offered is not True:
            why = (
                f"{profile.name} publishes no {material} stiffener thickness; "
                "ask the house and accept this with its answer"
                if offered is None
                else f"{profile.name} lists {material} at {stiffener.listed()}"
            )
            findings.append(
                Finding(
                    key="stiffener_thickness_mm",
                    detail=f"stiffener_thickness_mm = {mm:g} in {table}: {why}",
                )
            )
    return findings


class FabFlex:
    id = "FAB-FLEX"
    what = "a flex board carries what only a flex order needs: a drawn stiffener, one copper layer kept to"
    stages = frozenset({"layout", "fab"})
    origin = (
        "A hinge flex drew its stiffener as an outline "
        "on F.Fab and plotted an empty B.Cu"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        cfg = ctx.board_config()
        house = cfg.get("fab")
        if not house:
            return na(self, "no fab house declared in kforge.toml")
        try:
            profile = load_fab_profile(house)
        except ForgeError as e:
            # FAB-DFM reports an unknown house; one finding is enough.
            return na(self, str(e))
        if not profile.flex:
            return na(self, f"{profile.name} {profile.process} is not a flex process")

        design = ctx.load_pcb()
        findings: list[Finding] = []
        layers = cfg.get("layers")
        if layers == 1:
            on_back = _on_b_cu(design)
            if on_back:
                findings.append(
                    Finding(
                        key="b_cu",
                        detail=(
                            "board is declared single-layer (layers = 1) but "
                            f"B.Cu carries {'; '.join(on_back)}"
                        ),
                    )
                )

        stiffener = cfg.get("stiffener_layer")
        shapes = [g for g in design.graphics if g.layer == stiffener]
        if not stiffener:
            findings.append(
                Finding(
                    key="stiffener_layer",
                    detail=(
                        f"no stiffener_layer in {board_table(ctx.repo, ctx.board_names)}; "
                        f"{profile.name} reads a flex board's stiffener from a "
                        "gerber layer of its own, drawn filled"
                    ),
                )
            )
        elif not shapes:
            findings.append(
                Finding(
                    key="stiffener",
                    detail=f"nothing is drawn on {stiffener}, the stiffener layer",
                )
            )
        else:
            open_shapes = sorted(
                f"{g.kind} ({g.ref or 'board'})"
                for g in shapes
                if not (g.filled and g.kind in _CLOSED)
            )
            if open_shapes:
                findings.append(
                    Finding(
                        key="stiffener_fill",
                        detail=(
                            f"{stiffener} must hold filled shapes only, as "
                            f"{profile.name} reads them; not filled: "
                            f"{', '.join(open_shapes)}"
                        ),
                    )
                )

        findings += _stiffener_spec(
            cfg, profile, board_table(ctx.repo, ctx.board_names)
        )
        return finish(
            self,
            ctx,
            findings,
            f"{profile.name} {profile.process}: "
            f"{_plural(layers, 'layer') if layers else 'layer count undeclared'}, "
            f"stiffener on {stiffener or 'no layer'} "
            f"({_plural(len(shapes), 'shape')})" + _spec_text(cfg),
        )
