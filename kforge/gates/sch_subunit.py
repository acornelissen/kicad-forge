import re

from kforge.gates.base import Context, Finding, finish, na
from kforge.model import library_basename
from kforge.sch.read import load_hierarchy


class SchSubunit:
    id = "SCH-SUBUNIT"
    what = "every symbol the schematic carries is named so that KiCad loads all of its pins"
    stages = frozenset({"sch", "layout", "fab"})
    origin = (
        "2026-08-14: prefixed sub-units hard-fail; a bare parent "
        "loads with silent pin loss that no KiCad tool reports "
        "(KiCad 11 drops the whole part from the netlist, still silently)"
    )

    def run(self, ctx: Context):
        if ctx.sch is None:
            return na(self, "no schematic")
        # Every sheet: most of a hierarchical design's symbols are below the
        # root, and each sheet file carries its own lib_symbols.
        docs = load_hierarchy(ctx.sch)
        findings = []
        for doc in docs:
            # The root's keys stay bare, as overrides already record them.
            where = "" if doc is docs[0] else f"{doc.path.name}:"
            names = set()
            for lib in doc.lib_symbols:
                names.add(lib.name)
                if ":" not in lib.name:
                    findings.append(
                        Finding(
                            key=f"{where}lib:{lib.name}",
                            detail="parent lacks library prefix - loads clean, "
                            "pins silently vanish",
                        )
                    )
                bare = library_basename(lib.name)
                for sub in lib.sub_units:
                    if ":" in sub:
                        findings.append(
                            Finding(
                                key=f"{where}lib:{lib.name}/{sub}",
                                detail="sub-unit carries a library prefix - "
                                "schematic will fail to load",
                            )
                        )
                    elif not re.fullmatch(re.escape(bare) + r"_\d+_\d+", sub):
                        findings.append(
                            Finding(
                                key=f"{where}lib:{lib.name}/{sub}",
                                detail="sub-unit does not derive from parent name",
                            )
                        )
            for s in doc.symbols:
                if s.lib_id not in names:
                    findings.append(
                        Finding(
                            key=s.ref,
                            detail=f"instance lib_id {s.lib_id!r} not in lib_symbols",
                        )
                    )
        libs = sum(len(d.lib_symbols) for d in docs)
        instances = sum(len(d.symbols) for d in docs)
        sheets = f" on {len(docs)} sheets" if len(docs) > 1 else ""
        return finish(
            self,
            ctx,
            findings,
            f"{libs} lib symbols, {instances} instances{sheets}",
        )
