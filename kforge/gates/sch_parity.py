from kforge.gates.base import Context, Finding, finish, na
from kforge.sch.read import load_hierarchy, to_design

_FIELDS = (("value", "Value"), ("mpn", "MPN"), ("lcsc", "LCSC"))


class SchParity:
    id = "SCH-PARITY"
    what = "each part's value, MPN and LCSC number agree between schematic and board"
    stages = frozenset({"sch", "layout", "fab"})
    origin = "IDEN45's 4.22R resistors described as 60 mA parts"

    def run(self, ctx: Context):
        if ctx.sch is None or ctx.pcb is None:
            return na(self, "needs both schematic and pcb")

        # Every sheet: most of a hierarchical design's parts are below the root.
        sch_design = to_design(load_hierarchy(ctx.sch))
        pcb_design = ctx.load_pcb()

        common = sorted(set(sch_design.parts) & set(pcb_design.parts))
        findings = []
        for ref in common:
            sch_part = sch_design.parts[ref]
            pcb_part = pcb_design.parts[ref]
            for field, label in _FIELDS:
                sv = getattr(sch_part, field)
                pv = getattr(pcb_part, field)
                if sv == pv:
                    continue
                if sv is None:
                    detail = f"{label} only in pcb"
                elif pv is None:
                    detail = f"{label} only in sch"
                else:
                    detail = f"{label} mismatch: sch={sv!r} pcb={pv!r}"
                findings.append(Finding(key=ref, detail=detail))

        return finish(
            self,
            ctx,
            findings,
            f"{len(common)} refs compared, "
            f"{len(sch_design.parts)} in sch, {len(pcb_design.parts)} in pcb",
        )
