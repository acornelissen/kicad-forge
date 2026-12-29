"""Facts store: provenance-carrying, measured facts about specific parts.

No fact is ever keyed on package name. Two parts in the exact same physical
package can require a ninety-degree different pick-and-place rotation -
proven empirically by C205990 (a T45 board's TPS22810, SOT-23-6, measures
270 degrees) versus C58756 (an L45 board's TPS61165, also SOT-23-6, measures
180 degrees). A table keyed on package name cannot be right about both.

Beyond that, each kind of fact is keyed by whatever its provenance actually
identifies, rather than one key for everything:

  * ROTATIONS key on LCSC part number, because that is what they are about.
    A rotation fact measures how the part is drawn in EasyEDA's library
    against KiCad's footprint, for JLCPCB's CPL convention - read C205990's
    own note ("EasyEDA draws the SOT-23-6 rows horizontal, so this is NOT
    KiBot's 180"). That is a fact about a distributor's part model, not about
    the manufacturer's component, and MPN would be the wrong identity for it.
  * PART, BODY, PLUG, BIAS and MATING facts key on manufacturer and MPN
    (decided 2026-12-26), because each is read from the manufacturer's own
    data: the same component bought from any distributor has the same
    requirements, body and DC-bias curve. Each carries its distributor numbers (lcsc, digikey,
    mouser) as mappings. A board part finds its fact by its Manufacturer and
    MPN fields, or failing those by the LCSC number a fact carries
    (kforge.facts.identity).
  * LANDS key on manufacturer part number and footprint, because a land
    pattern is measured from the manufacturer's datasheet. The MPN is
    matched on its letters and digits, without case (land_key).

The practical consequence, worth knowing before assuming otherwise: a board
that carries no MPN on its parts cannot be land-checked at all. That is not
hypothetical - T45 carries LCSC numbers on 89 of 100 parts and MPN on zero of
them, while L45 and the ICARUS coupon carry both on nearly everything. The
facts keyed on manufacturer and MPN reach such a board through their lcsc
mapping.

Every fact records HOW it was measured and WHEN it was verified. An
unprovenanced fact is exactly the kind of silently-trusted, quietly-wrong
data this store exists to prevent, so a rotation fact missing its
provenance fields raises at load time rather than being accepted.

Zero runtime dependencies: stdlib `tomllib` to read, `importlib.resources`
to locate the package data.
"""

from __future__ import annotations

import dataclasses
import datetime
import importlib.resources
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kforge import ForgeError
from kforge.config import CONFIG, FACTS_DIR, read_toml, repo_path
from kforge.facts.identity import mpn_key
from kforge.model import Design, lcsc_number, library_basename, same_land
from kforge.toml_write import toml_escape

_ROTATION_PROVENANCE_FIELDS = ("measured_by", "residual_mm", "verified_on")


@dataclass(frozen=True)
class RotationFact:
    lcsc: str
    rotation: int
    measured_by: str
    residual_mm: float
    verified_on: str
    # The land this was measured on, and the only one it holds on: the same
    # part measures 270 on one footprint and 0 on another drawn a quarter
    # turn round (C189624). Empty only in facts older than the rule.
    footprint: str = ""
    note: str = ""
    contradicts: str = ""
    imported_from: str = ""
    # Where EasyEDA's footprint origin sits in this fact's footprint, Y-up
    # mm (kforge.model.rotation_match.origin_offset): the CPL names it.
    origin_dx_mm: float | None = None
    origin_dy_mm: float | None = None
    # Every pad of that footprint as (number, x, y) in its own frame, y up
    # (kforge.model.rotation_match.board_pads_for_matching). A footprint's
    # name does not say how it is drawn: a project copy can keep a stock
    # name with its pads a quarter turn round. Empty in a fact recorded
    # before this, which is then matched by name alone.
    pads: tuple[tuple[str, float, float], ...] = ()
    # Why this part cannot be placed on this footprint at any angle, with
    # its source: C49435764's large pad is its anode, LED_PLCC_2835's its
    # cathode. Empty for a part that fits. A fact that says it leaves
    # `rotation` out; FAB-ROT fails the part with this reason.
    incompatible: str = ""

    def says(self) -> str:
        """The fact in a few words: its angle, or that the part does not
        fit the footprint."""
        if self.incompatible:
            return "no angle, as the part does not fit this footprint"
        return f"{self.rotation} degrees"


# How far a pad may sit from where a fact has it and still be the same
# land: well under any pad's size, well over what a library rounds to.
PAD_MATCH_MM = 0.02


def same_pads(
    a: tuple[tuple[str, float, float], ...], b: tuple[tuple[str, float, float], ...]
) -> bool:
    """Do two footprints have the same pads in the same places? Each pad of
    one is paired with a pad of the other that has its number and sits
    within PAD_MATCH_MM of it; several pads may share a number."""
    if len(a) != len(b):
        return False
    left = list(b)
    for number, x, y in a:
        for i, (n, bx, by) in enumerate(left):
            if (
                n == number
                and abs(bx - x) <= PAD_MATCH_MM
                and abs(by - y) <= PAD_MATCH_MM
            ):
                del left[i]
                break
        else:
            return False
    return True


@dataclass(frozen=True)
class LandFact:
    mpn: str
    footprint: str  # library basename: which land this was measured for
    pad_count: int
    pads: tuple[tuple[float, float, float, float], ...]  # (x, y, sx, sy) sorted
    source: str
    verified_on: str


def _root():
    """The facts package root. A monkeypatchable seam for tests."""
    return importlib.resources.files("kforge.facts")


OVERLAY_DIR = FACTS_DIR


def overlay_root(repo: Path | None):
    """A board repo's own facts directory, or None when it has none.

    The shipped store is what kforge knows; the overlay is what this board's
    owner measured. Without it, a repo with a part kforge has never seen cannot
    record its rotation or land without editing kforge itself - which is
    exactly what ICARUS had to work around on 2026-08-20, copying the whole
    repo into a scratchpad to test one land fact.
    """
    if repo is None:
        return None
    d = repo_path(repo, OVERLAY_DIR)
    return d if d.is_dir() else None


@dataclass(frozen=True)
class FactConflict:
    """A repo-local fact that has a shipped counterpart.

    Local wins - a measurement made against the board in hand is the more
    specific evidence - but never silently: shadowing a shipped fact without
    saying so is how a bad local measurement survives. `redundant` marks the
    other case, where the local fact agrees and should be promoted upstream
    rather than duplicated in every repo forever.
    """

    kind: str  # "rotation" | "land" | "part"
    key: str
    detail: str
    redundant: bool


class Rotations(Mapping):
    """Rotation facts, read by LCSC number.

    A part measured on several footprints has a fact for each, since a fact
    holds only on the footprint it was measured on. on() picks the one for
    a part's footprint, and is what places a part. Indexing by LCSC number
    alone gives the part's only fact, or the first by footprint name where
    it has several: enough to list and to ask "has anyone measured this".
    """

    def __init__(self, facts: dict[tuple[str, str], RotationFact]):
        self._facts = dict(sorted(facts.items()))
        self._by_lcsc: dict[str, list[RotationFact]] = {}
        for (lcsc, _land), fact in self._facts.items():
            self._by_lcsc.setdefault(lcsc, []).append(fact)

    def __getitem__(self, lcsc: str) -> RotationFact:
        return self._by_lcsc[lcsc][0]

    def __iter__(self):
        return iter(self._by_lcsc)

    def __len__(self) -> int:
        return len(self._by_lcsc)

    def all(self) -> tuple[RotationFact, ...]:
        """Every fact, by LCSC number and then footprint name."""
        return tuple(self._facts.values())

    def on(self, lcsc: str | None, footprint: str | None) -> RotationFact | None:
        """The fact to place `lcsc` by on `footprint`: the one measured on
        that footprint; failing that, one from before facts named their
        footprint; failing that, one measured elsewhere, which
        resolve_placement refuses by name. None if nobody measured it."""
        facts = self._by_lcsc.get(lcsc or "")
        if not facts:
            return None
        return (
            self._facts.get((lcsc, library_basename(footprint)))
            or self._facts.get((lcsc, ""))
            or facts[0]
        )


def load_rotations(repo: Path | None = None) -> Rotations:
    """Every rotation fact kforge ships, overlaid with the repo's own.

    A repo-local fact wins over the shipped one for the same part on the
    same footprint; a fact for another footprint sits beside it. Ask
    fact_conflicts() for the ones that won, so a gate can report them: the
    gate is where a shadowed fact has to surface, not a log line nobody
    answers for.

    Raises ForgeError, naming the file, if any entry is missing a
    provenance field (measured_by, residual_mm, verified_on) - local facts
    included, since making the overlay the unprovenanced path would defeat
    the store's whole discipline.
    """
    merged = _rotations_from(_root() / "rotations")
    overlay = overlay_root(repo)
    if overlay is not None:
        merged.update(_rotations_from(overlay / "rotations"))
    return Rotations(merged)


def rotation_fact_filename(lcsc: str, footprint: str) -> str:
    """The file a rotation fact is kept in: its LCSC number and the name of
    the footprint it was measured on, as land facts are named for an MPN
    and a footprint. A footprint's name is free text, so only what a path
    can hold is kept; the file body has it verbatim."""
    land = library_basename(footprint)
    name = f"{lcsc}__{land}" if land else lcsc
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) + ".toml"


def _rotations_from(rotations_dir) -> dict[tuple[str, str], RotationFact]:
    """The facts in one directory, by (LCSC number, footprint name). Files
    from before a fact was named for its footprint (C12345.toml) load the
    same way. Two files for one part on one footprint are refused: nothing
    says which is right."""
    facts: dict[tuple[str, str], RotationFact] = {}
    files: dict[tuple[str, str], str] = {}
    if not rotations_dir.is_dir():
        return facts
    for entry in sorted(rotations_dir.iterdir(), key=lambda p: p.name):
        if not entry.name.endswith(".toml") or entry.name == "nonpolar.toml":
            continue
        data = read_toml(entry)
        for name in _ROTATION_PROVENANCE_FIELDS:
            if name not in data:
                raise ForgeError(
                    f"{entry.name}: fact missing provenance field {name!r}"
                )
        lcsc = data.get("lcsc", entry.name.removesuffix(".toml").split("__")[0])
        footprint = data.get("footprint", "")
        incompatible = data.get("incompatible", "")
        if not isinstance(incompatible, str):
            raise ForgeError(
                f"{entry.name}: 'incompatible' is the reason the part does not "
                "fit the footprint, as text"
            )
        incompatible = incompatible.strip()
        if incompatible and not footprint:
            raise ForgeError(
                f"{entry.name}: a part is incompatible with a footprint, so "
                "the fact must name the footprint"
            )
        if "rotation" not in data and not incompatible:
            raise ForgeError(f"{entry.name}: fact missing 'rotation'")
        key = (lcsc, library_basename(footprint))
        if key in facts:
            raise ForgeError(
                f"two rotation facts for {lcsc} on "
                f"{key[1] or 'no named footprint'}: {files[key]} and "
                f"{entry.name} in {rotations_dir}. Delete the one that is wrong"
            )
        files[key] = entry.name
        facts[key] = RotationFact(
            lcsc=lcsc,
            rotation=0 if incompatible else data["rotation"],
            measured_by=data["measured_by"],
            residual_mm=data["residual_mm"],
            verified_on=str(data["verified_on"]),
            footprint=footprint,
            note=data.get("note", ""),
            contradicts=data.get("contradicts", ""),
            imported_from=data.get("imported_from", ""),
            origin_dx_mm=data.get("origin_dx_mm"),
            origin_dy_mm=data.get("origin_dy_mm"),
            pads=tuple(
                (str(n), float(x), float(y)) for n, x, y in data.get("pads", [])
            ),
            incompatible=incompatible,
        )
    return facts


@dataclass(frozen=True)
class Nonpolar:
    """The chip footprints that need no measured rotation: two-terminal,
    non-polar, and drawn in KiCad the way EasyEDA draws them, so the
    correction is 0 and both origins are the body centre.

    Listed, not inferred, so a polarised part in a similar-looking package
    fails FAB-ROT instead of quietly passing. And listed by library as well
    as by name: only KiCad's own chip footprints are known to be drawn that
    way round. A project footprint called C_0603 with its pads top and
    bottom would be placed a quarter turn out with every gate green.
    """

    libraries: tuple[str, ...]
    prefixes: tuple[str, ...]

    def covers(self, footprint: str | None) -> bool:
        library, _, name = (footprint or "").rpartition(":")
        return library in self.libraries and name.startswith(self.prefixes)


def load_nonpolar() -> Nonpolar:
    data = tomllib.loads((_root() / "rotations" / "nonpolar.toml").read_text())
    return Nonpolar(tuple(data["libraries"]), tuple(data["prefixes"]))


@dataclass(frozen=True)
class Placement:
    """What kforge knows about placing one part at JLCPCB, or why it cannot
    say. FAB-ROT and the placement file both read this, so the gate cannot
    pass a part the package then refuses.

    status is "ok", or the reason there is nothing to place by:
    "missing" (no fact), "elsewhere" (the fact was measured on another
    footprint), "redrawn" (on a footprint of the same name whose pads sit
    elsewhere), "no_origin" (the fact does not say where EasyEDA's origin
    sits), "unknown_land" (the fact does not say which footprint it
    measured) or "incompatible" (the fact says the part does not fit this
    footprint at any angle).
    """

    status: str
    fact: RotationFact | None = None
    rotation: int = 0
    origin: tuple[float, float] = (0.0, 0.0)


def resolve_placement(
    footprint: str | None,
    fact: RotationFact | None,
    nonpolar: Nonpolar,
    pads: tuple[tuple[str, float, float], ...] | None = None,
) -> Placement:
    """The rotation correction and EasyEDA origin for a part on `footprint`
    whose LCSC number has `fact`, or none.

    A fact holds on the land it was measured on. Measured on another
    footprint, it is refused for the angle as much as for the origin: which
    way round a footprint is drawn is its author's choice. A listed chip
    needs no fact, and none for its origin, so a fact from another land
    leaves it as if it had none.

    `pads` is the part's own pads (board_pads_for_matching). A fact that
    recorded its footprint's pads holds only where they match: the same
    name on another drawing is another land.
    """
    chip = nonpolar.covers(footprint)
    if fact is None:
        return Placement("ok") if chip else Placement("missing")
    if fact.footprint and not same_land(fact.footprint, footprint):
        # A fact measured on another land says nothing about this one; a
        # listed chip needed none in the first place (C17477's fact is for
        # an inductor's L_0805, and refused a resistor on R_0805).
        return Placement("ok") if chip else Placement("elsewhere", fact)
    if fact.pads and pads is not None and not same_pads(fact.pads, pads):
        return Placement("redrawn", fact)
    if fact.incompatible:
        return Placement("incompatible", fact)
    measured = fact.origin_dx_mm is not None and fact.origin_dy_mm is not None
    origin = (fact.origin_dx_mm, fact.origin_dy_mm) if measured else (0.0, 0.0)
    if chip:
        return Placement("ok", fact, fact.rotation, origin)
    if not measured:
        return Placement("no_origin", fact)
    if not fact.footprint:
        return Placement("unknown_land", fact)
    return Placement("ok", fact, fact.rotation, origin)


def rotation_coverage(
    design: Design, repo: Path | None = None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Placed, in-BOM parts on `design`, partitioned into refs with a
    resolvable rotation (a measured fact, or a listed non-polar package)
    and refs still missing one. FAB-ROT enforces this; `kforge facts
    coverage` reports it - same tally, two different jobs."""
    rotations = load_rotations(repo)
    nonpolar = load_nonpolar()

    covered, missing = [], []
    for part in design.parts.values():
        # A do-not-populate part is never placed, so it needs no rotation.
        if not part.in_bom or part.dnp or not part.lands:
            continue
        if part.lcsc and part.lcsc in rotations:
            covered.append(part.ref)
            continue
        if nonpolar.covers(part.footprint):
            covered.append(part.ref)
            continue
        missing.append(part.ref)
    return tuple(sorted(covered)), tuple(sorted(missing))


def load_lands(repo: Path | None = None) -> dict[tuple[str, str], LandFact]:
    """Land-pattern facts, keyed by (MPN, footprint basename).

    Starts empty: they accumulate as real datasheets get measured, never as
    placeholders.

    Keyed on the pair rather than the MPN alone because one part legitimately
    appears on more than one land. The ICARUS coupon places the same LED on a
    datasheet land 634 times and an IPC land 622 times - that IS the
    experiment the board exists to run - and an MPN-only key made recording
    either land condemn every placement of the other, 622 findings all
    correct and all false. A hand-solder variant or a rework pad does the same
    thing on an ordinary board. Two lands, two facts.
    """
    merged = _lands_from(_root() / "lands")
    overlay = overlay_root(repo)
    if overlay is not None:
        local = _lands_from(overlay / "lands")
        # The repo's fact stands in for the shipped one for the same MPN,
        # in whatever case either writes it.
        mine = {land_key(*key) for key in local}
        merged = {k: v for k, v in merged.items() if land_key(*k) not in mine}
        merged.update(local)
    return merged


def land_key(mpn: str, footprint: str) -> tuple[str, str]:
    """A land fact's identity: its MPN as identity.mpn_key() compares it,
    as a board's MPN is matched, and its footprint's name."""
    return mpn_key(mpn), footprint


def _lands_from(lands_dir) -> dict[tuple[str, str], LandFact]:
    facts: dict[tuple[str, str], LandFact] = {}
    files: dict[tuple[str, str], tuple[str, str]] = {}
    if not lands_dir.is_dir():
        return facts
    for entry in sorted(lands_dir.iterdir(), key=lambda p: p.name):
        if not entry.name.endswith(".toml"):
            continue
        data = read_toml(entry)
        pads = tuple(sorted(tuple(p) for p in data["pads"]))
        mpn = data.get("mpn", entry.name.removesuffix(".toml"))
        footprint = library_basename(data.get("footprint", ""))
        key = land_key(mpn, footprint)
        if key in files:
            first, first_mpn = files[key]
            raise ForgeError(
                f"two land facts for {first_mpn} on {footprint}: {first} and "
                f"{entry.name} ({mpn}) in {lands_dir}. MPNs are matched "
                "without case or punctuation, so nothing says which is right: "
                "delete one"
            )
        files[key] = (entry.name, mpn)
        facts[(mpn, footprint)] = LandFact(
            mpn=mpn,
            footprint=footprint,
            pad_count=data.get("pad_count", len(pads)),
            pads=pads,
            source=data["source"],
            verified_on=str(data["verified_on"]),
        )
    return facts


def fact_conflicts(repo: Path | None) -> tuple[FactConflict, ...]:
    """Every repo-local fact that has a shipped counterpart.

    Two kinds, and both are worth surfacing. A local fact that DISAGREES has
    shadowed a shipped one, and the gate that consumed it says so, so the
    decision is visible and can be accepted with a reason like any other
    finding. A local fact that AGREES is redundant - it should go upstream
    rather than sit in one repo forever, which is how every repo ends up
    keeping a private copy of the same global truth.
    """
    overlay = overlay_root(repo)
    if overlay is None:
        return ()

    conflicts: list[FactConflict] = []
    shipped_rot = _rotations_from(_root() / "rotations")
    # A fact holds on the land it was measured on, and is filed by it: one
    # recorded for another land is its own fact, which the placement file
    # needs. Only a repo's fact for the same part on the same footprint
    # stands in for the shipped one.
    for key, local in sorted(_rotations_from(overlay / "rotations").items()):
        shipped = shipped_rot.get(key)
        if shipped is None:
            continue
        lcsc = local.lcsc
        same_angle = (shipped.rotation, shipped.incompatible) == (
            local.rotation,
            local.incompatible,
        )
        local_origin = (local.origin_dx_mm, local.origin_dy_mm)
        shipped_origin = (shipped.origin_dx_mm, shipped.origin_dy_mm)
        same_origin = local_origin == shipped_origin or local_origin == (None, None)
        if same_angle and same_origin:
            detail = (
                f"{lcsc}: this repo's rotation fact agrees with the one "
                f"kforge ships ({shipped.says()}) - promote it "
                "upstream instead of keeping a private copy"
            )
        elif same_angle:
            detail = (
                f"{lcsc}: this repo and kforge agree on {shipped.says()} "
                f"but not on the footprint origin: {local_origin} "
                f"here, {shipped_origin} shipped. The local measurement is "
                "being used"
            )
        else:
            detail = (
                f"{lcsc}: this repo measured {local.says()} "
                f"({local.measured_by}), kforge ships "
                f"{shipped.says()} ({shipped.measured_by}). The "
                "local measurement is being used"
            )
        conflicts.append(
            FactConflict(
                kind="rotation",
                key=lcsc,
                redundant=same_angle and same_origin,
                detail=detail,
            )
        )

    shipped_lands = {
        land_key(*key): fact for key, fact in _lands_from(_root() / "lands").items()
    }
    for key, local in sorted(_lands_from(overlay / "lands").items()):
        shipped = shipped_lands.get(land_key(*key))
        if shipped is None:
            continue
        same = shipped.pads == local.pads and shipped.pad_count == local.pad_count
        mpn, footprint = key
        conflicts.append(
            FactConflict(
                kind="land",
                key=f"{mpn} on {footprint}",
                redundant=same,
                detail=(
                    f"{mpn} on {footprint}: this repo's land fact agrees with "
                    "the one kforge ships - promote it upstream instead of "
                    "keeping a private copy"
                    if same
                    else (
                        f"{mpn} on {footprint}: this repo measured a different "
                        f"land ({local.source}) from the one kforge ships "
                        f"({shipped.source}). The local measurement is "
                        "being used"
                    )
                ),
            )
        )
    conflicts += _part_conflicts(overlay, repo)
    conflicts += _bias_conflicts(overlay, repo)
    conflicts += _mating_conflicts(overlay, repo)
    return tuple(conflicts)


def _twins(overlay: Path, repo: Path | None, folder: str, read) -> list[tuple]:
    """(path, repo's fact, shipped fact) for each fact in the repo's
    `folder` that kforge also ships one for the same manufacturer and MPN
    of, or for a legacy file, the same LCSC number. `read(path, makers)`
    reads one file."""
    from kforge.facts.identity import load_makers

    makers = load_makers(repo)
    shipped, by_lcsc = {}, {}
    shipped_dir = Path(str(_root())) / folder
    if shipped_dir.is_dir():
        for path in sorted(shipped_dir.glob("*.toml")):
            fact = read(path, makers)
            shipped[fact.ident.key] = fact
            by_lcsc.setdefault(fact.ident.lcsc, fact)
    out = []
    for path in sorted((overlay / folder).glob("*.toml")):
        local = read(path, makers)
        # A legacy file, named for its LCSC number, stands in for the
        # shipped fact carrying that number (identity.load_index).
        theirs = shipped.get(local.ident.key) or (
            by_lcsc.get(local.ident.lcsc) if local.ident.legacy else None
        )
        if theirs is not None:
            out.append((path, local, theirs))
    return out


def _part_conflicts(overlay: Path, repo: Path | None) -> list[FactConflict]:
    """A repo's part fact that kforge also ships a fact for: one for the
    same manufacturer and MPN.

    What a fact asks for is its rules without their wording: two people
    reading one datasheet write `why` differently and ask for the same
    capacitor.
    """
    from kforge.facts.parts import read_part_fact

    def asks(fact) -> tuple:
        rules = {
            (
                r.pins,
                r.kind,
                r.to,
                r.min_uf,
                r.near,
                r.min_ohm,
                r.max_ohm,
                r.max_uf,
                r.together,
                r.effective_uf,
                r.min_uh,
                r.max_uh,
                r.when,
            )
            for r in fact.rules
        }
        return rules, bool(fact.nothing_required)

    found: list[FactConflict] = []
    for path, local, theirs in _twins(overlay, repo, "parts", read_part_fact):
        same = asks(local) == asks(theirs)
        here = f"{overlay.name}/parts/{path.name}"
        label = local.ident.label
        found.append(
            FactConflict(
                kind="part",
                key=local.ident.stem,
                redundant=same,
                detail=(
                    f"{label}: this repo's requirements fact asks for the "
                    f"same as the one kforge ships. Delete {here}, so a "
                    "correction to the shipped fact reaches this board"
                    if same
                    else (
                        f"{label}: this repo's requirements fact "
                        f"({local.source}) asks for something other than the "
                        f"one kforge ships ({theirs.source}). The repo's is "
                        "being used"
                    )
                ),
            )
        )
    return found


def _bias_conflicts(overlay: Path, repo: Path | None) -> list[FactConflict]:
    """A repo's DC-bias curve that kforge also ships one for."""
    from kforge.facts.bias import read_bias_fact

    found: list[FactConflict] = []
    for path, local, shipped in _twins(overlay, repo, "bias", read_bias_fact):
        same = local.points == shipped.points
        here = f"{overlay.name}/bias/{path.name}"
        label = local.ident.label
        found.append(
            FactConflict(
                kind="bias",
                key=local.ident.stem,
                redundant=same,
                detail=(
                    f"{label}: this repo's DC-bias curve is the one kforge "
                    f"ships. Delete {here}, so a correction to the shipped curve "
                    "reaches this board"
                    if same
                    else (
                        f"{label}: this repo's DC-bias curve ({local.source}) "
                        f"differs from the one kforge ships ({shipped.source}). "
                        "The repo's is being used"
                    )
                ),
            )
        )
    return found


def load_fab(name: str = "jlcpcb") -> dict:
    """Fab-specific facts, including deliberately open questions (`status =
    "open"`) that have not been resolved yet."""
    f = _root() / "fab" / f"{name}.toml"
    return read_toml(f)


def render_rotation_toml(fact: RotationFact) -> str:
    lines = [
        f'lcsc = "{toml_escape(fact.lcsc)}"',
        f'incompatible = "{toml_escape(fact.incompatible)}"'
        if fact.incompatible
        else f"rotation = {fact.rotation}",
        f'measured_by = "{toml_escape(fact.measured_by)}"',
        f"residual_mm = {fact.residual_mm}",
    ]
    if fact.footprint:
        lines.append(f'footprint = "{toml_escape(fact.footprint)}"')
    if fact.note:
        lines.append(f'note = "{toml_escape(fact.note)}"')
    if fact.contradicts:
        lines.append(f'contradicts = "{toml_escape(fact.contradicts)}"')
    lines.append(f'verified_on = "{fact.verified_on}"')
    if fact.imported_from:
        lines.append(f'imported_from = "{toml_escape(fact.imported_from)}"')
    if fact.origin_dx_mm is not None and fact.origin_dy_mm is not None:
        lines.append(f"origin_dx_mm = {round(fact.origin_dx_mm, 4)}")
        lines.append(f"origin_dy_mm = {round(fact.origin_dy_mm, 4)}")
    if fact.pads:
        lines.append("pads = [")
        lines += [
            f'    ["{toml_escape(n)}", {round(x, 4)}, {round(y, 4)}],'
            for n, x, y in fact.pads
        ]
        lines.append("]")
    return "\n".join(lines) + "\n"


def _write_root(repo: Path | None):
    """Where a newly measured fact belongs: this repo's overlay when it has
    one (or is a board repo that should), the shipped store otherwise.

    Defaulting to the overlay inside a board repo is the whole ergonomic
    point - writing upstream by default is what forced ICARUS into a
    scratchpad copy of kforge to record one land."""
    if repo is None:
        return _root()
    d = repo_path(repo, OVERLAY_DIR)
    if d.is_dir() or repo_path(repo, CONFIG).is_file():
        return d
    return _root()


def fact_dest(kind: str, filename: str, repo: Path | None) -> tuple[Path, bool]:
    """(path a fact would be written to, whether that is a repo overlay).

    Asks _write_root, the same function the writers use, so what kforge SAYS
    it wrote can never drift from what it wrote. An earlier version of the
    CLI message re-derived the destination with a different predicate and
    printed a hardcoded relative path - which named no file the reader could
    go and look at once kforge was installed rather than run from a checkout.
    """
    root = _write_root(repo)
    return root / kind / filename, root != _root()


def write_rotation_fact(
    lcsc: str,
    rotation: int,
    measured_by: str,
    residual_mm: float,
    footprint: str = "",
    note: str = "",
    contradicts: str = "",
    verified_on: str | None = None,
    repo: Path | None = None,
    origin: tuple[float, float] | None = None,
    pads: tuple[tuple[str, float, float], ...] = (),
    incompatible: str = "",
) -> RotationFact:
    """Write a rotation fact, dated today unless given. With `incompatible`
    it says why the part fits the footprint at no angle, and has no rotation.

    Destination follows _write_root: a board repo's own kforge.facts/ overlay
    when it has one, the shipped store otherwise. A fact measured against one
    board belongs to that board's repo until someone decides it is general;
    fact_conflicts() flags the ones that turn out to be.
    """
    # It becomes a file name. Checked here as well as where a board is read,
    # since this is also reached straight from the command line.
    if lcsc_number(lcsc, "rotation fact") is None:
        raise ForgeError("a rotation fact needs an LCSC part number")
    if not footprint.strip():
        raise ForgeError(
            "a rotation fact names the footprint it was measured on, since it "
            "holds on no other: pass --footprint, as kforge facts "
            "verify-rotation prints it"
        )
    fact = RotationFact(
        lcsc=lcsc,
        rotation=0 if incompatible else rotation,
        incompatible=incompatible,
        measured_by=measured_by,
        residual_mm=residual_mm,
        verified_on=verified_on
        or datetime.datetime.now(tz=datetime.UTC).date().isoformat(),
        footprint=footprint,
        note=note,
        contradicts=contradicts,
        origin_dx_mm=origin[0] if origin else None,
        origin_dy_mm=origin[1] if origin else None,
        # + 0.0 turns a rounded -0.0 into 0.0, which reads better in a file.
        pads=tuple(
            sorted((str(n), round(x, 4) + 0.0, round(y, 4) + 0.0) for n, x, y in pads)
        ),
    )
    dest_dir = _write_root(repo) / "rotations"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / rotation_fact_filename(lcsc, footprint)
    # The fact this one replaces: the same file, or one for the same
    # footprint under the name facts had before they were filed by it.
    before, old_name = None, dest_dir / f"{lcsc}.toml"
    if dest.exists():
        before = dest
    elif old_name.exists() and same_land(
        read_toml(old_name).get("footprint", ""), footprint
    ):
        before = old_name
    if not note and before is not None:
        # Recording again must not lose what the note says about the part:
        # it was dropped unless typed in again.
        kept = read_toml(before).get("note", "")
        fact = dataclasses.replace(fact, note=str(kept))
    dest.write_text(render_rotation_toml(fact))
    if before is not None and before != dest:
        before.unlink()
    return fact


def render_land_toml(fact: LandFact) -> str:
    pads = ", ".join("[" + ", ".join(str(v) for v in pad) + "]" for pad in fact.pads)
    return (
        f'mpn = "{toml_escape(fact.mpn)}"\n'
        f'footprint = "{toml_escape(fact.footprint)}"\n'
        f"pad_count = {fact.pad_count}\n"
        f"pads = [{pads}]\n"
        f'source = "{toml_escape(fact.source)}"\n'
        f'verified_on = "{fact.verified_on}"\n'
    )


def land_fact_filename(mpn: str, footprint: str) -> str:
    """A filename for an MPN. Manufacturer part numbers are free-form strings,
    not tokens like LCSC codes: they carry slashes, spaces and plus signs that
    a path cannot. The file body keeps the MPN verbatim and load_lands reads it
    from there, so this only has to be stable and unambiguous, not reversible."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", f"{mpn}__{library_basename(footprint)}")
    return f"{safe}.toml"


def write_land_fact(
    mpn: str,
    footprint: str,
    pads: tuple[tuple[float, float, float, float], ...],
    source: str,
    pad_count: int | None = None,
    verified_on: str | None = None,
    repo: Path | None = None,
) -> LandFact:
    """Write kforge/facts/lands/<mpn>.toml, dated today unless given.

    Symmetric to write_rotation_fact - facts live in kforge and travel by
    commit. Used by `kforge facts add-land`.
    """
    sorted_pads = tuple(sorted(pads))
    fact = LandFact(
        mpn=mpn,
        footprint=library_basename(footprint),
        pad_count=pad_count if pad_count is not None else len(sorted_pads),
        pads=sorted_pads,
        source=source,
        verified_on=verified_on
        or datetime.datetime.now(tz=datetime.UTC).date().isoformat(),
    )
    dest_dir = _write_root(repo) / "lands"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / land_fact_filename(mpn, footprint)
    dest.write_text(render_land_toml(fact))
    return fact


_FAB_PROVENANCE_FIELDS = ("name", "source", "verified_on")


@dataclass(frozen=True)
class CopperClass:
    """One (copper weight, layer count) band of a fab house's process. Track
    width and spacing are the two limits that move with copper weight at every
    house checked so far, which is why they live here and the rest don't."""

    max_oz: float
    max_layers: int | None
    limits: dict[str, float]


@dataclass(frozen=True)
class Stiffener:
    """One stiffener material a flex house lists, and the thicknesses it
    offers: a list, a range, or neither when the house names the material
    without publishing a thickness."""

    material: str
    thicknesses_mm: tuple[float, ...] = ()
    min_mm: float | None = None
    max_mm: float | None = None

    def offers(self, mm: float) -> bool | None:
        """Is `mm` a thickness the house offers? None when it publishes none."""
        if self.thicknesses_mm:
            return any(abs(mm - t) < 1e-6 for t in self.thicknesses_mm)
        if self.min_mm is not None and self.max_mm is not None:
            return self.min_mm - 1e-6 <= mm <= self.max_mm + 1e-6
        return None

    def listed(self) -> str:
        if self.thicknesses_mm:
            return "/".join(f"{t:g}" for t in self.thicknesses_mm) + " mm"
        if self.min_mm is not None and self.max_mm is not None:
            return f"{self.min_mm:g} to {self.max_mm:g} mm"
        return "thickness not published"


@dataclass(frozen=True)
class LayupPly:
    """One sheet of dielectric in a house's layup: a core, or a prepreg ply
    named by its glass style, with the Er the house gives that style."""

    style: str
    mm: float
    er: float

    @property
    def kind(self) -> str:
        return "core" if self.style == "core" else "prepreg"


@dataclass(frozen=True)
class LayupTrace:
    """A track the house's own impedance calculator sizes on one of its
    layups: on copper layer `layer` (1 is the top), over the reference
    layers `refs`, a single track (`gap_mm` None) or a pair with that gap
    makes `ohms` at `width_mm`. Non-coplanar, under solder mask: the
    geometry a KiCad tuning profile describes."""

    ohms: float
    layer: int
    refs: tuple[int, ...]
    width_mm: float
    gap_mm: float | None
    source: str
    verified_on: str

    @property
    def kind(self) -> str:
        return "single" if self.gap_mm is None else "pair"


@dataclass(frozen=True)
class Layup:
    """A build the house publishes: each gap is the dielectric between two
    copper layers, top down, as its plies."""

    name: str
    source: str
    gaps: tuple[tuple[LayupPly, ...], ...]
    # The widths the house's calculator gives on this build (FAB-IMPEDANCE).
    traces: tuple[LayupTrace, ...] = ()


@dataclass(frozen=True)
class CostCliff:
    """A published figure a board can be built past, at a price: the house
    takes the order, and the quote jumps. FAB-DFM refuses a board over one
    unless the finding is accepted with a reason, because the order page
    shows the price only after the board is uploaded and the jump is easy to
    pay without noticing. min_layers is the smallest copper layer count the
    cliff applies to."""

    key: str
    min_drill_mm: float
    min_layers: int
    cost: str
    source: str


@dataclass(frozen=True)
class SourcedLimit:
    """A limit read later than the rest of its profile, so it carries its
    own citation: the page, where on it, and the day it was read."""

    value_mm: float
    source: str


@dataclass(frozen=True)
class MouseBites:
    """What a house asks of a snap-off tab with a row of holes to break it
    along. Only the width is a limit; `advice` is what the house recommends
    for the holes, in words, printed beside the measured figures."""

    min_tab_width_mm: float
    advice: str
    source: str


@dataclass(frozen=True)
class FabProfile:
    name: str
    source: str
    verified_on: str
    process: str
    # A number, except board_thickness_mm: a list, or for a flex house a
    # table of lists by layer count.
    limits: dict[str, Any]
    copper_classes: tuple[CopperClass, ...]
    open_questions: tuple[str, ...]
    # Published numbers that are NOT pass/fail thresholds - tolerances, cost
    # cliffs, process caveats. Kept out of `limits` deliberately: everything in
    # there is something a board can fail, and a tolerance is not.
    process_notes: dict[str, str]
    # A flexible process: FAB-FLEX checks what only a flex board needs.
    flex: bool = False
    # The house's HDI process (laser microvias, blind and buried vias), with
    # its own source page, or None for a house that declares none. Its limits
    # are only the ones that page publishes; FAB-DFM falls back to this
    # profile's own for the rest.
    hdi: FabProfile | None = None
    cost_cliffs: tuple[CostCliff, ...] = ()
    # Where the house buys parts for assembly: "lcsc" (by LCSC code, from
    # LCSC's own stock) or "mpn" (by MPN, from global distributors).
    parts_by: str = "lcsc"
    # The house adds fiducials on the panel rails for assembly, so a board
    # needs none of its own (FAB-FIDUCIAL).
    rail_fiducials: bool = False
    # The stiffeners a flex house lists, by material (FAB-FLEX).
    stiffeners: tuple[Stiffener, ...] = ()
    # The layups the house builds for impedance control (FAB-STACKUP).
    layups: tuple[Layup, ...] = ()
    # The least gap between two tracks of one net (FAB-DFM), or None for a
    # house that publishes none.
    min_same_net_spacing: SourcedLimit | None = None
    # Snap-off tabs (FAB-TABS), or None for a house whose figures are not
    # recorded.
    mouse_bites: MouseBites | None = None

    def layup(self, name: str) -> Layup | None:
        return next((lay for lay in self.layups if lay.name == name), None)

    def copper_class(self, oz: float, layers: int) -> CopperClass | None:
        """The first class the board fits, or None. None means "this house's
        published capability doesn't cover this board", which is a thing to
        report, not to approximate to the nearest class."""
        for c in self.copper_classes:
            if oz <= c.max_oz and (c.max_layers is None or layers <= c.max_layers):
                return c
        return None


def load_fab_profile(name: str) -> FabProfile:
    """A fab house's published process capability, keyed by file name.

    Every profile must carry its own provenance (name, source, verified_on) -
    a capability number without a citation is a number nobody can argue with
    when a board fails against it, and the same reasoning that makes rotation
    facts refuse to load unprovenanced applies to a limit that can block a
    fab order.

    A top-level table with status = "open" is a question this project has
    deliberately not answered - a vendor number that contradicts itself, or
    one whose meaning doesn't map cleanly onto anything KiCad states. Those
    are carried through as open_questions and never checked against.

    An [hdi] table is the house's HDI process, a separate product with its
    own page, so it carries its own source and verified_on and its own open
    questions; it loads as a nested profile named "<house> HDI".
    """
    f = _root() / "fab" / f"{name}.toml"
    if not f.is_file():
        raise ForgeError(
            f"unknown fab house {name!r}; kforge/facts/fab/ has no {name}.toml"
        )
    data = read_toml(f)
    for field_name in _FAB_PROVENANCE_FIELDS:
        if field_name not in data:
            raise ForgeError(f"{name}.toml: profile missing provenance {field_name!r}")
    hdi = data.get("hdi")
    if hdi is not None:
        for field_name in _FAB_PROVENANCE_FIELDS[1:]:
            if field_name not in hdi:
                raise ForgeError(
                    f"{name}.toml: [hdi] missing provenance {field_name!r}"
                )
        hdi = _fab_profile(hdi, f"{data['name']} HDI", "HDI")
    return _fab_profile(data, data["name"], data.get("process", ""), hdi=hdi)


def _fab_profile(
    data: dict, name: str, process: str, hdi: FabProfile | None = None
) -> FabProfile:
    classes = tuple(
        CopperClass(
            max_oz=float(c["max_oz"]),
            max_layers=c.get("max_layers"),
            limits={k: v for k, v in c.items() if k not in ("max_oz", "max_layers")},
        )
        for c in data.get("copper_class", ())
    )
    open_questions = tuple(
        sorted(
            key
            for key, val in data.items()
            if isinstance(val, dict) and val.get("status") == "open"
        )
    )
    return FabProfile(
        name=name,
        source=data["source"],
        verified_on=data["verified_on"],
        process=process,
        limits=data.get("limits", {}),
        copper_classes=classes,
        open_questions=open_questions,
        process_notes=dict(data.get("process_notes", {})),
        flex=bool(data.get("flex", False)),
        hdi=hdi,
        parts_by=_parts_by(data, name),
        rail_fiducials=bool(data.get("rail_fiducials", False)),
        stiffeners=tuple(
            Stiffener(
                material=st["material"],
                thicknesses_mm=tuple(float(t) for t in st.get("thickness_mm", ())),
                min_mm=st.get("min_thickness_mm"),
                max_mm=st.get("max_thickness_mm"),
            )
            for st in data.get("stiffener", ())
        ),
        layups=_layups(data, name),
        min_same_net_spacing=_sourced_limit(data, "min_same_net_spacing_mm", name),
        mouse_bites=_mouse_bites(data, name),
        cost_cliffs=tuple(
            CostCliff(
                key=c["key"],
                min_drill_mm=float(c["min_drill_mm"]),
                min_layers=int(c["min_layers"]),
                cost=c["cost"],
                source=c["source"],
            )
            for c in data.get("cost_cliff", ())
        ),
    )


def _sourced_limit(data: dict, key: str, name: str) -> SourcedLimit | None:
    """A [key] table of value and source, or None when the house has none.
    A number with no source, or a source with no number, is refused: it
    could block an order with nothing to argue with."""
    table = data.get(key)
    if table is None:
        return None
    if not isinstance(table, dict):
        raise ForgeError(f"{name}: {key} must be a table with value and source")
    value, source = table.get("value"), table.get("source")
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not value > 0
        or not isinstance(source, str)
        or not source.strip()
    ):
        raise ForgeError(f"{name}: [{key}] needs a positive value in mm and its source")
    return SourcedLimit(float(value), source)


def _mouse_bites(data: dict, name: str) -> MouseBites | None:
    """The [mouse_bites] table, or None when the house has none."""
    table = data.get("mouse_bites")
    if table is None:
        return None
    if not isinstance(table, dict):
        raise ForgeError(f"{name}: mouse_bites must be a table")
    width = table.get("min_tab_width_mm")
    if isinstance(width, bool) or not isinstance(width, (int, float)) or not width > 0:
        raise ForgeError(f"{name}: [mouse_bites] needs a positive min_tab_width_mm")
    words = {}
    for key in ("advice", "source"):
        text = table.get(key)
        if not isinstance(text, str) or not text.strip():
            raise ForgeError(f"{name}: [mouse_bites] needs its {key}")
        words[key] = text
    return MouseBites(float(width), words["advice"], words["source"])


def _layups(data: dict, name: str) -> tuple[Layup, ...]:
    er = data.get("layup_er", {})
    out = []
    for lay in data.get("layup", ()):
        for field_name in ("name", "source"):
            if field_name not in lay:
                raise ForgeError(f"{name}: a [[layup]] is missing {field_name!r}")
        gaps = []
        for gap in lay["gaps"]:
            plies = []
            for ply in gap:
                style = str(ply["ply"])
                if style not in er:
                    raise ForgeError(
                        f"{name} {lay['name']}: no Er for ply {style!r} in [layup_er]"
                    )
                plies.append(LayupPly(style, float(ply["mm"]), float(er[style])))
            gaps.append(tuple(plies))
        traces = tuple(
            _layup_trace(tr, f"{name} {lay['name']}") for tr in lay.get("trace", ())
        )
        out.append(Layup(lay["name"], lay["source"], tuple(gaps), traces))
    return tuple(out)


def _layup_trace(tr: dict, where: str) -> LayupTrace:
    for field_name in ("ohms", "layer", "refs", "width_mm", "source", "verified_on"):
        if field_name not in tr:
            raise ForgeError(f"{where}: a [[layup.trace]] is missing {field_name!r}")
    gap = tr.get("gap_mm")
    return LayupTrace(
        ohms=float(tr["ohms"]),
        layer=int(tr["layer"]),
        refs=tuple(sorted(int(r) for r in tr["refs"])),
        width_mm=float(tr["width_mm"]),
        gap_mm=None if gap is None else float(gap),
        source=tr["source"],
        verified_on=tr["verified_on"],
    )


def _parts_by(data: dict, name: str) -> str:
    by = data.get("parts_by", "lcsc")
    if by not in ("lcsc", "mpn"):
        raise ForgeError(f'{name}: parts_by must be "lcsc" or "mpn", not {by!r}')
    return by


def fab_houses() -> list[str]:
    """Every fab profile shipped, by the name kforge.toml would name."""
    return sorted(
        f.name.removesuffix(".toml")
        for f in (_root() / "fab").iterdir()
        if f.name.endswith(".toml")
    )


def _mating_conflicts(overlay: Path, repo: Path | None) -> list[FactConflict]:
    """A repo's mating fact that kforge also ships one for."""
    from kforge.facts.mating import read_mating_fact

    found: list[FactConflict] = []
    for path, local, shipped in _twins(overlay, repo, "mating", read_mating_fact):
        here = f"{overlay.name}/mating/{path.name}"
        same = local.what == shipped.what
        label = local.ident.label
        found.append(
            FactConflict(
                kind="mating",
                key=local.ident.stem,
                redundant=same,
                detail=(
                    f"{label}: this repo's mating fact is the one kforge "
                    f"ships. Delete {here}"
                    if same
                    else (
                        f"{label}: this repo says it takes {local.what}, "
                        f"kforge ships {shipped.what}. The repo's is being used"
                    )
                ),
            )
        )
    return found
