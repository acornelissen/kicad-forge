"""PCB-AMPACITY: every net that declares a current has copper to carry it.

A net declares its current in kforge.toml, beside its voltage:

    [nets.VBAT]
    amps = 2.0          # what it carries, steady
    fault_amps = 3.0    # optional: what it must survive
    source = "J1"       # the part the current comes from
    rise_k = 10         # optional: the temperature rise allowed, K
    load = "U3"         # optional: the part it goes to

The gate sweeps circles out from the source's pads on that net
(kforge.model.ampacity.min_ampacity) as far as the load's nearest pad on
it, or without a load as far as the net's farthest pad, and
takes the narrowest copper any circle crosses, every layer summed: the
current that leaves the source crosses each circle once, whatever path it
takes. That copper must carry fault_amps, or amps when no fault figure is
given, at rise_k by IPC-2221.

Without a load, a branch that runs past the net's real load to a small
one (a sense divider at the far end) is counted as if the whole current
crossed it, and fails: name the load.
"""

from __future__ import annotations

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na
from kforge.model.ampacity import far_end, min_ampacity, reach, source_cluster

_STEP_MM = 0.2


class PcbAmpacity:
    id = "PCB-AMPACITY"
    what = "every net that declares a current in kforge.toml has copper to carry it"
    stages = frozenset({"layout", "fab"})
    origin = (
        "a board's VBAT, 2 A at its peaks, took its net class's 0.25 mm "
        "minimum for about 18 mm, and kforge ampacity check from the "
        "connector gave 0.63 A at 10 K: nothing ran that check (2026-12-11)"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        specs = {n: s for n, s in ctx.net_specs().items() if s.amps is not None}
        if not specs:
            return na(
                self,
                'no net declares a current in kforge.toml ([nets."NET"] '
                'amps = A, source = "J1")',
            )

        design = ctx.load_pcb()
        layers = design.stackup.copper_layers
        thin = [x for x in layers if not design.stackup.copper_thickness_mm.get(x)]
        if not layers or thin:
            # Without a thickness a layer's copper carries nothing, and the
            # gate could not tell a narrow net from an unknown stackup.
            missing = ", ".join(thin) or "every copper layer"
            return finish(
                self, ctx,
                [
                    Finding(
                        key="stackup",
                        detail=(
                            f"the board's stackup gives no copper thickness for "
                            f"{missing}: set it in Board Setup > Physical Stackup"
                        ),
                    )
                ],
                f"{len(specs)} net(s) declare a current; none could be checked",
            )  # fmt: skip

        findings = []
        margins = []
        for net, spec in sorted(specs.items()):
            need = spec.fault_amps if spec.fault_amps is not None else spec.amps
            which = "fault_amps" if spec.fault_amps is not None else "amps"
            source = spec.source
            if need is None or source is None:
                # net_specs refuses an amps without a source, and specs holds
                # only nets with amps
                raise ForgeError(f"{net}: declares no current or no source")
            try:
                cx, cy, r_min = source_cluster(design, source, net)
            except ForgeError:
                where = (
                    "is not on this board"
                    if source not in design.parts
                    else f"has no pad on {net}"
                )
                findings.append(
                    Finding(
                        key=f"{net}:source",
                        detail=(
                            f"{net}: its source, {source}, {where}: name the "
                            f'part the current comes from as [nets."{net}"] source'
                        ),
                    )
                )
                continue
            if spec.load is not None:
                far = reach(design, net, spec.load, cx, cy)
                if far is None or spec.load == source:
                    if spec.load == source:
                        why = f"{spec.load} is its source"
                    elif spec.load not in design.parts:
                        why = f"its load, {spec.load}, is not on this board"
                    else:
                        why = f"its load, {spec.load}, has no pad on {net}"
                    findings.append(
                        Finding(
                            key=f"{net}:load",
                            detail=(
                                f"{net}: {why}: name the part the current goes "
                                f'to as [nets."{net}"] load'
                            ),
                        )
                    )
                    continue
            else:
                far = far_end(design, net, source, cx, cy)
            if far is None:
                findings.append(
                    Finding(
                        key=f"{net}:no-load",
                        detail=(
                            f"{net}: no part but {source} has a pad on it, "
                            "so the current has nowhere to go"
                        ),
                    )
                )
                continue
            amps, r_at = min_ampacity(
                design, layers, net, cx, cy, r_min, max(far, r_min), spec.rise_k,
                r_step_mm=_STEP_MM,
            )  # fmt: skip
            margins.append((amps / need, net))
            if amps < need:
                findings.append(
                    Finding(
                        key=net,
                        detail=(
                            f"{net}: its narrowest copper"
                            + (f" to {spec.load}" if spec.load else "")
                            + f", {r_at:.1f} mm from {source}'s pads, carries {amps:.2f} A at "
                            f"{spec.rise_k:g} K rise; it must carry {need:g} A "
                            f"({which}). Widen the track or pour there"
                        ),
                    )
                )

        evidence = f"{len(specs)} net(s) held to their current"
        if margins:
            least, net = min(margins)
            evidence += f"; least margin {least:.2f}x on {net}"
        return finish(self, ctx, findings, evidence)
