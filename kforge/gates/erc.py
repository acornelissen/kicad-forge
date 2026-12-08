"""SCH-ERC and FAB-ERC: KiCad's ERC, split by what each stage can tolerate.

Origin: board repos ran `kicad-cli sch erc --exit-code-violations` outside
kforge, and a board captured one sheet at a time can never pass it. Until
the other sheets exist, every signal that leaves the drawn sheet is a label
on one pin. The only choices were a check that stayed red for weeks or one
filtered by severity, and severity is a lie.

So the split mirrors SCH-GOLDEN and FAB-GOLDEN. SCH-ERC refuses every
violation, whatever KiCad calls its severity, except a label on one pin.
FAB-ERC refuses exactly that, so nothing ships with a net that goes nowhere.
"""

from kforge import ForgeError
from kforge.gates.base import Finding, finish, na, unchecked
from kforge.gates.drc_types import ignored_in

# A label connected to one pin: the net's other end is on a sheet that has
# not been drawn yet.
PARTIAL_CAPTURE = frozenset({"isolated_pin_label"})


# The checks set to "ignore" in every schematic KiCad 10 creates (from an ERC
# report by kicad-cli 10.0.3, 2026-12-06). Any other check, ignored, is one
# someone switched off: it reports nothing, and both gates here would pass.
KICAD_IGNORES_BY_DEFAULT = frozenset(
    {
        "single_global_label",
        "four_way_junction",
        "simulation_model_issue",
        "footprint_filter",
    }
)


def _violations(ctx):
    for sheet in ctx.erc_report().get("sheets", []):
        for v in sheet.get("violations", []):
            items = "; ".join(i.get("description", "") for i in v.get("items", []))
            yield v.get("type", "unknown"), v.get("description", ""), items


def _run(gate, ctx, refuse):
    if ctx.sch is None:
        return na(gate, "no schematic")
    try:
        found = list(_violations(ctx))
    except ForgeError as e:
        return unchecked(gate, f"ERC unavailable: {e}")
    findings = [
        Finding(key=f"{kind}:{items}", detail=desc)
        for kind, desc, items in found
        if refuse(kind)
    ]
    refused = len(findings)
    # A check this gate refuses on, switched off, can never refuse.
    off = [
        Finding(
            key=f"ignored:{kind}",
            detail=(
                f"KiCad ran ERC with {kind} ignored, so a violation of it "
                "would not be reported. Set its severity in Schematic Setup"
            ),
        )
        for kind in sorted(ignored_in(ctx.erc_report()) - KICAD_IGNORES_BY_DEFAULT)
        if refuse(kind)
    ]
    tolerated = len(found) - refused
    return finish(
        gate,
        ctx,
        findings + off,
        f"{len(found)} ERC violations, {refused} refused, {tolerated} tolerated"
        + (f", {len(off)} check(s) switched off" if off else ""),
    )


class SchErc:
    id = "SCH-ERC"
    what = "KiCad's electrical rules check, allowing only a label whose other end is not drawn yet"
    stages = frozenset({"sch", "layout", "fab"})
    origin = '"a board captured sheet by sheet can never pass a plain ERC"'

    def run(self, ctx):
        return _run(self, ctx, lambda kind: kind not in PARTIAL_CAPTURE)


class FabErc:
    id = "FAB-ERC"
    what = "KiCad's electrical rules check, with every net's other end drawn"
    stages = frozenset({"fab"})
    origin = '"nothing ships with a net that goes nowhere"'

    def run(self, ctx):
        return _run(self, ctx, lambda kind: kind in PARTIAL_CAPTURE)
