"""SYM-KLC: project-local symbol libraries against a first slice of
KiCad Library Convention rules.

Origin: 2026-08-16 community research pass - the
official kicad-library-utils checker targets KiCad's own library, not a
project's custom parts, and hasn't been touched since 2020. Checked
against a real project's lib/*.kicad_sym: every easyeda2kicad-generated
symbol was missing footprint filters (KLC S5.2) - an assembly-catalogue
importer has no way to know what filter pattern the project wants, so
this ships empty and stays empty unless something checks for it.

The same importer types every pin `unspecified`, which ERC accepts against
anything; six of one board's symbols arrived that way. A symbol with such
a pin fails here until `kforge lib pins` sets its types from the datasheet.
"""

from __future__ import annotations

from kforge.gates.base import Context, Finding, finish, na
from kforge.sch.library import find_symbol_libraries, load_symbol_library

_REQUIRED_FIELDS = ("Reference", "Value", "Footprint", "Datasheet")


class SymKlc:
    id = "SYM-KLC"
    what = "the repo's own symbol libraries follow KiCad's library conventions"
    stages = frozenset({"sch"})
    origin = "KLC S5.2/S6.2: real easyeda2kicad-imported symbols shipped with no footprint filters at all"

    def run(self, ctx: Context):
        libs = find_symbol_libraries(ctx.repo)
        if not libs:
            return na(self, "no project-local symbol libraries")

        findings = []
        count = 0
        for lib_path in libs:
            lib = load_symbol_library(lib_path)
            for sym in lib.symbols:
                count += 1
                if not sym.has_fp_filters:
                    findings.append(
                        Finding(
                            key=f"{lib_path.name}:{sym.name}:filters",
                            detail="no footprint filters (fp_filters) declared - KLC S5.2",
                        )
                    )
                if sym.unspecified_pins:
                    findings.append(
                        Finding(
                            key=f"{lib_path.name}:{sym.name}:unspecified",
                            detail=(
                                f"pin(s) {', '.join(sym.unspecified_pins)} typed "
                                "unspecified, so ERC checks nothing on them; set them "
                                "from the datasheet with kforge lib pins"
                            ),
                        )
                    )
                missing = [f for f in _REQUIRED_FIELDS if not sym.properties.get(f)]
                if missing:
                    findings.append(
                        Finding(
                            key=f"{lib_path.name}:{sym.name}:fields",
                            detail=(
                                f"missing/empty required field(s): "
                                f"{', '.join(missing)} - KLC S6.2"
                            ),
                        )
                    )

        plural = "y" if len(libs) == 1 else "ies"
        return finish(
            self, ctx, findings, f"{count} symbol(s) across {len(libs)} librar{plural}"
        )
