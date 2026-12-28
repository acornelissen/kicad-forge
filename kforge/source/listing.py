"""One distributor's listing of a part, as SRC-LIVE reads it.

Each distributor adapter (kforge.source.mouser, kforge.source.digikey)
answers with these, so the gate judges a part the same way whoever was
asked.
"""

from __future__ import annotations

from dataclasses import dataclass

# Lifecycle stages that are no warning: Mouser says "New Product" and "New
# at Mouser", DigiKey "Active" and "Preliminary".
_CURRENT = ("new", "active", "preliminary")


@dataclass(frozen=True)
class Listing:
    distributor: str  # "Mouser", "DigiKey": who was asked
    mpn: str  # the manufacturer part number as the distributor writes it
    manufacturer: str
    stock: int | None  # None: the reply gave no number we could read
    distributor_pn: str = ""
    lifecycle: str = ""  # as the distributor words it; "" when it says nothing

    @property
    def obsolete(self) -> bool:
        return self.lifecycle.strip().lower() == "obsolete"

    @property
    def aging(self) -> bool:
        """End of Life, Not Recommended or For New Designs, Last Time Buy,
        Discontinued at Digi-Key: a stage that can still be bought but is a
        warning. Obsolete is not aging: it is judged on its own."""
        stage = self.lifecycle.strip().lower()
        return bool(stage) and not stage.startswith(_CURRENT) and not self.obsolete
