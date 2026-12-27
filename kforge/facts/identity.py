"""Which part a fact is about: its manufacturer and MPN, and the numbers
distributors sell it under.

Part, body, plug, DC-bias and mating facts are about a manufacturer's
component, so they key on who makes it and the maker's part number. The same component bought
from LCSC, DigiKey or Mouser is the same component; each distributor's
number for it is one mapping the fact carries, not its name:

    manufacturer = "Texas Instruments"   # as the datasheet names the maker
    mpn = "TPD4E05U06DQAR"               # the orderable part number
    lcsc = "C138714"                     # optional, as are digikey, mouser

The file is named <MAKER>__<MPN>.toml, TI__TPD4E05U06DQAR.toml here.
<MAKER> is the manufacturer's token: the one kforge/facts/manufacturers.toml
gives it, or for a maker not listed there, its name with everything but
letters and digits taken out ("SHOU HAN" is SHOUHAN). A token is letters
and digits only, so the first "__" in a file name always ends it. In the
MPN, anything a path cannot hold becomes "_" (74LVC1G17GM,115 is filed as
74LVC1G17GM_115); the file body keeps the MPN verbatim.

A board names a part's maker however its library wrote it: "TI", "Texas
Instruments", "TEXAS INSTRUMENTS". manufacturers.toml lists the names each
token goes by, and a board repo's own kforge.facts/manufacturers.toml can
add to them. Names are compared without case, punctuation or a trailing
"Inc", "Ltd" and the like.

Rotation facts are not here: they measure how EasyEDA draws an LCSC part,
which is a fact about the distributor's model, and stay keyed on LCSC.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from kforge import ForgeError
from kforge.config import read_toml
from kforge.model import Part, lcsc_number

MANUFACTURERS = "manufacturers.toml"

# The distributor numbers a fact may carry. Only LCSC's has a shape kforge
# knows; the others are checked to be one word a terminal can show.
DISTRIBUTORS = ("lcsc", "digikey", "mouser")
IDENTITY_KEYS = frozenset({"manufacturer", "mpn", *DISTRIBUTORS})

_TOKEN = re.compile(r"[A-Za-z0-9]+")
_DISTRIBUTOR_PN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+#-]{0,63}")
_LEGACY_NAME = re.compile(r"C\d+")
# Words a company's name ends in that say nothing about which company.
_SUFFIXES = frozenset(
    {
        "inc", "incorporated", "corp", "corporation", "co", "company", "ltd",
        "limited", "llc", "gmbh", "ag", "sa", "plc", "bv", "kk", "srl", "spa",
    }
)  # fmt: skip


def _norm(text: str) -> str:
    """A maker's name for comparing: lower case, letters and digits only,
    with a trailing "Inc", "Ltd" and the like dropped."""
    words = re.findall(r"[a-z0-9]+", text.casefold())
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    return "".join(words)


def _names(text: str) -> set[str]:
    """Every name `text` gives a maker. A catalogue writes some makers as
    "ISSI(Integrated Silicon Solution)" or "Analog Devices Inc./Maxim
    Integrated", so each part in brackets or between slashes is a name too."""
    pieces = [text, *re.split(r"[()/]", text)]
    return {n for n in (_norm(p) for p in pieces) if n}


def shown(text: str) -> str:
    """Text from a board file, safe to print: it is someone else's data."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


@dataclass(frozen=True)
class Makers:
    """The manufacturers kforge knows by token, and the names each goes by."""

    names: dict[str, str]  # token -> the maker's name
    by_alias: dict[str, str]  # a normalised name -> token

    def token(self, text: str) -> str | None:
        """The listed token `text` names, or None: when it names no listed
        maker, or names two (which only a badly written field does)."""
        found = {self.by_alias[n] for n in _names(text) if n in self.by_alias}
        return found.pop() if len(found) == 1 else None

    def file_token(self, manufacturer: str) -> str:
        """The token a fact for `manufacturer` is filed under."""
        return self.token(manufacturer) or re.sub(r"[^A-Za-z0-9]", "", manufacturer)

    def same(self, board: str, ident: PartId) -> bool:
        """Does a board's Manufacturer field name the maker of `ident`? A
        legacy fact that names no maker is taken to be anyone's."""
        if not ident.maker:
            return True
        token = self.token(board)
        if token is not None:
            return token == ident.maker
        if self.token(ident.manufacturer) is not None:
            # A listed maker is known by its listed names only.
            return False
        return bool(_names(board) & _names(ident.manufacturer))


def same_maker(a: str, b: str, makers: Makers) -> bool:
    """Do two manufacturer names, each as some catalogue or board wrote it,
    name the same maker? Listed makers compare by token; otherwise their
    names must share one, compared as _names() reads them."""
    ta, tb = makers.token(a), makers.token(b)
    if ta is not None and tb is not None:
        return ta == tb
    if ta is not None or tb is not None:
        # A listed maker is known by its listed names only.
        return False
    return bool(_names(a) & _names(b))


def load_makers(repo: Path | None = None) -> Makers:
    """kforge's list of manufacturers, with what a board repo's own
    kforge.facts/manufacturers.toml adds: makers of its own, or more names
    for one kforge lists. A name two makers share is refused, since a board
    that writes it would match either."""
    from kforge.facts import _root, overlay_root

    names: dict[str, str] = {}
    by_alias: dict[str, str] = {}
    files = [Path(str(_root() / MANUFACTURERS))]
    overlay = overlay_root(repo)
    if overlay is not None:
        files.append(overlay / MANUFACTURERS)
    for path in files:
        if path.is_file():
            _add_makers(read_toml(path), str(path), names, by_alias)
    return Makers(names, by_alias)


def _add_makers(
    data: dict, where: str, names: dict[str, str], by_alias: dict[str, str]
) -> None:
    for token, entry in data.items():
        if not _TOKEN.fullmatch(token):
            raise ForgeError(
                f"{where}: [{token}] is not a maker's token: letters and digits only"
            )
        if not isinstance(entry, dict):
            raise ForgeError(f'{where}: write [{token}] with name = "..." under it')
        unknown = set(entry) - {"name", "aliases"}
        if unknown:
            raise ForgeError(f"{where}: [{token}] has unknown key(s) {sorted(unknown)}")
        name = entry.get("name", names.get(token))
        if not isinstance(name, str) or not name.strip():
            raise ForgeError(
                f'{where}: [{token}] needs name = "...", the maker\'s name'
            )
        aliases = entry.get("aliases", [])
        if not isinstance(aliases, list) or not all(
            isinstance(a, str) and a.strip() for a in aliases
        ):
            raise ForgeError(f'{where}: [{token}] aliases is a list, ["...", ...]')
        names.setdefault(token, name.strip())
        for alias in (token, name, *aliases):
            for n in _names(alias):
                other = by_alias.setdefault(n, token)
                if other != token:
                    raise ForgeError(
                        f"{where}: {alias!r} names both {other} and {token}; "
                        "give it to one of them"
                    )


def mpn_key(mpn: str) -> str:
    """An MPN as kforge compares it: its letters and digits, without case.
    No maker sells two parts told apart by case or punctuation alone, and
    catalogues do not agree on either: Molex prints 104031-0811 where LCSC
    lists 1040310811, and LCSC has both 32.768kHz and 32.768KHZ in Micro
    Crystal's part numbers."""
    return "".join(c for c in mpn.casefold() if c.isalnum())


@dataclass(frozen=True, eq=False)
class PartKey:
    """A fact's identity: a maker's token and its part number, the number
    compared by mpn_key()."""

    maker: str
    mpn: str

    def _folded(self) -> tuple[str, str]:
        return self.maker.casefold(), mpn_key(self.mpn)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, PartKey) and self._folded() == other._folded()

    def __hash__(self) -> int:
        return hash(self._folded())

    def __str__(self) -> str:
        return f"{self.maker} {self.mpn}"

    @property
    def filename(self) -> str:
        return fact_filename(self.maker, self.mpn)


def fact_filename(maker: str, mpn: str) -> str:
    """<MAKER>__<MPN>.toml, with what a path cannot hold in the MPN made
    "_". Stable and unambiguous, not reversible: the file keeps the MPN."""
    return f"{maker}__{re.sub(r'[^A-Za-z0-9._-]', '_', mpn.strip())}.toml"


@dataclass(frozen=True)
class PartId:
    """Who makes the part a fact is about, and where it can be bought."""

    manufacturer: str  # as the fact gives it
    maker: str  # its token
    mpn: str
    lcsc: str = ""
    digikey: str = ""
    mouser: str = ""
    # Read from a board repo's file still named for its LCSC number, as
    # facts were filed before they keyed on manufacturer and MPN. Its
    # maker may be unknown (""), and it is found through its lcsc.
    legacy: bool = False

    @property
    def key(self) -> PartKey:
        if self.legacy and not (self.maker and self.mpn):
            return PartKey("", self.lcsc)
        return PartKey(self.maker, self.mpn)

    @property
    def label(self) -> str:
        return f"{self.manufacturer} {self.mpn}".strip() or self.lcsc

    @property
    def listed(self) -> str:
        """The maker and MPN with the distributor numbers, as a listing
        shows them: "Texas Instruments TPS7A0233PDQNR  [LCSC C2860046]"."""
        numbers = ", ".join(
            f"{name} {number}"
            for name, number in (
                ("LCSC", self.lcsc),
                ("DigiKey", self.digikey),
                ("Mouser", self.mouser),
            )
            if number
        )
        return self.label + (f"  [{numbers}]" if numbers else "")

    @property
    def stem(self) -> str:
        """What findings call the fact by: its file name less .toml, or for
        a legacy file, its LCSC number, as findings called it before."""
        if self.legacy:
            return self.lcsc
        return self.key.filename.removesuffix(".toml")


def read_part_id(data: dict, path: Path, makers: Makers, kind: str) -> PartId:
    """The identity a fact file gives, checked against the name it is filed
    under. A board repo's file still named for an LCSC number, as these
    facts were filed before they keyed on manufacturer and MPN, is read as
    a legacy fact, found through its lcsc and whatever maker and MPN it
    gives; legacy_fact_warnings() says how to move it."""
    where = path.name
    raw_maker, raw_mpn = data.get("manufacturer"), data.get("mpn")
    manufacturer = raw_maker.strip() if isinstance(raw_maker, str) else ""
    mpn = raw_mpn.strip() if isinstance(raw_mpn, str) else ""
    numbers = _distributor_numbers(data, where)
    if _LEGACY_NAME.fullmatch(path.stem):
        if numbers.get("lcsc", path.stem) != path.stem:
            raise ForgeError(
                f"{where}: lcsc must be the LCSC number the file is named for"
            )
        numbers["lcsc"] = path.stem
        maker = makers.file_token(manufacturer) if manufacturer else ""
        return _part_id(manufacturer, maker, mpn, numbers, legacy=True)
    if not (manufacturer and mpn):
        missing = " and ".join(
            f'{key} = "..."'
            for key, has in (("manufacturer", manufacturer), ("mpn", mpn))
            if not has
        )
        raise ForgeError(
            f"{where}: needs {missing}: a {kind} fact is keyed on the maker "
            "and its part number, as the datasheet gives them"
        )
    maker = makers.file_token(manufacturer)
    if not maker:
        raise ForgeError(f"{where}: manufacturer {manufacturer!r} has no letters")
    want = fact_filename(maker, mpn)
    if path.name != want:
        raise ForgeError(f"{where}: is for {manufacturer} {mpn}, so name it {want}")
    return _part_id(manufacturer, maker, mpn, numbers)


def _part_id(
    manufacturer: str, maker: str, mpn: str, numbers: dict[str, str], legacy=False
) -> PartId:
    return PartId(
        manufacturer=manufacturer,
        maker=maker,
        mpn=mpn,
        lcsc=numbers.get("lcsc", ""),
        digikey=numbers.get("digikey", ""),
        mouser=numbers.get("mouser", ""),
        legacy=legacy,
    )


def _distributor_numbers(data: dict, where: str) -> dict[str, str]:
    numbers: dict[str, str] = {}
    for key in DISTRIBUTORS:
        value = data.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ForgeError(f"{where}: {key} must be a string")
        if key == "lcsc":
            numbers[key] = lcsc_number(value, where) or ""
        elif not _DISTRIBUTOR_PN.fullmatch(value.strip()):
            raise ForgeError(
                f"{where}: {key} {shown(value)!r} is not a distributor part number"
            )
        else:
            numbers[key] = value.strip()
    return numbers


class Identified(Protocol):
    @property
    def ident(self) -> PartId: ...


@dataclass(frozen=True)
class Found[F: Identified]:
    """What a board part's fields find among the facts.

    status is one of:

      "ok"            the fact, found `via` the part's "mpn" (with its
                      manufacturer) or its "lcsc" number. `doubt` is set
                      when another of its fields disagrees with the fact
                      the LCSC number found: the fact is the one the part
                      is bought by, and the disagreement is for a gate to
                      report, never to pass over
      "missing"       the part is identified and no fact is for it;
                      `detail` may say why a near miss did not count
      "unidentified"  its fields cannot find a fact: no manufacturer and
                      MPN, and no LCSC number a fact carries
      "conflict"      its fields find two facts, and nothing says which
                      holds. A gate refuses it
    """

    status: str
    fact: F | None = None
    detail: str = ""
    via: str = ""
    doubt: str = ""


class FactIndex[F: Identified](Mapping[PartKey, F]):
    """One kind of fact, by identity, found from a board part's fields."""

    def __init__(self, facts: dict[PartKey, F], makers: Makers, kind: str):
        self.facts = facts
        self.makers = makers
        self.kind = kind
        self._by_mpn: dict[str, list[F]] = {}
        self._by_lcsc: dict[str, list[F]] = {}
        for fact in facts.values():
            ident = fact.ident
            self._by_mpn.setdefault(mpn_key(ident.mpn), []).append(fact)
            if ident.lcsc:
                self._by_lcsc.setdefault(ident.lcsc, []).append(fact)

    def __getitem__(self, key: PartKey) -> F:
        return self.facts[key]

    def __iter__(self) -> Iterator[PartKey]:
        return iter(self.facts)

    def __len__(self) -> int:
        return len(self.facts)

    def find(self, part: Part) -> Found[F]:
        """The fact for `part`, by its Manufacturer and MPN fields; failing
        those, by the LCSC number a fact carries, so a board that names its
        parts by LCSC number alone still finds them. Fields that find two
        facts are a conflict; a field that disagrees with the fact its LCSC
        number found is a doubt on that fact."""
        mpn = (part.mpn or "").strip()
        maker = (part.manufacturer or "").strip()
        lcsc = part.lcsc or ""
        said = f"{shown(maker)} {shown(mpn)}"
        on_lcsc = self._by_lcsc.get(lcsc, []) if lcsc else []
        if len(on_lcsc) > 1:
            return Found(
                "conflict",
                detail=(
                    f"{lcsc} is carried by more than one {self.kind} fact ("
                    + ", ".join(sorted(f.ident.stem for f in on_lcsc))
                    + "), so it cannot say which. Give the part its "
                    "Manufacturer and MPN, or take the number off the fact "
                    "it is not for"
                ),
            )
        by_lcsc = on_lcsc[0] if on_lcsc else None
        same_mpn = self._by_mpn.get(mpn_key(mpn), []) if mpn else []
        if mpn and maker:
            hits = [f for f in same_mpn if self.makers.same(maker, f.ident)]
            if len(hits) > 1:
                return Found(
                    "conflict",
                    detail=(
                        f"{said} finds more than one {self.kind} fact ("
                        + ", ".join(sorted(f.ident.stem for f in hits))
                        + "); tell their makers apart in manufacturers.toml"
                    ),
                )
            if hits:
                if by_lcsc is not None and by_lcsc is not hits[0]:
                    return Found(
                        "conflict",
                        detail=(
                            f"its Manufacturer and MPN find "
                            f"{hits[0].ident.label}, and its LCSC number "
                            f"{lcsc} finds {by_lcsc.ident.label}. Correct "
                            "whichever field is wrong"
                        ),
                    )
                return Found("ok", hits[0], via="mpn")
        if by_lcsc is not None:
            return Found("ok", by_lcsc, via="lcsc", doubt=self._doubt(part, by_lcsc))
        if mpn and maker:
            if same_mpn:
                makers = ", ".join(sorted({f.ident.manufacturer for f in same_mpn}))
                return Found(
                    "missing",
                    detail=(
                        f"kforge has {self.kind} facts for {shown(mpn)} only "
                        f"from {makers}, and its Manufacturer is "
                        f"{shown(maker)!r}. If that is the same maker, add "
                        "the name to its aliases in "
                        "kforge.facts/manufacturers.toml"
                    ),
                )
            return Found("missing")
        if mpn:
            return Found(
                "unidentified",
                detail=(
                    f"has MPN {shown(mpn)} and no Manufacturer field, and "
                    f"{self.kind} facts are keyed on both. Give the part its "
                    "Manufacturer"
                ),
            )
        if lcsc:
            return Found("missing")
        return Found(
            "unidentified",
            detail=(
                f"has no Manufacturer and MPN, nor an LCSC number, so no "
                f"{self.kind} fact can be found for it. Give the part its "
                "Manufacturer and MPN"
            ),
        )

    def _doubt(self, part: Part, fact: F) -> str:
        """What the part's other fields say against the fact its LCSC
        number found, or "". A legacy fact, filed under its LCSC number,
        is found by that number as it always was, and is not doubted until
        it is moved to its maker and MPN (legacy_fact_warnings)."""
        if fact.ident.legacy:
            return ""
        mpn = (part.mpn or "").strip()
        maker = (part.manufacturer or "").strip()
        other_maker = bool(maker) and not self.makers.same(maker, fact.ident)
        wrong = []
        if mpn and mpn_key(mpn) != mpn_key(fact.ident.mpn):
            wrong.append(f"its MPN is {shown(mpn)}")
        if other_maker:
            wrong.append(f"its Manufacturer is {shown(maker)!r}")
        if not wrong:
            return ""
        text = (
            f"{' and '.join(wrong)}, and its LCSC number {part.lcsc} is "
            f"{fact.ident.label} in the {self.kind} facts. Correct whichever "
            "field is wrong"
        )
        if other_maker:
            text += (
                "; where it is the same maker by another name, add the name "
                "to its aliases in kforge.facts/manufacturers.toml"
            )
        return text


def load_index[F: Identified](
    kind: str,
    folder: str,
    read: Callable[[Path, Makers], F],
    repo: Path | None = None,
) -> FactIndex[F]:
    """Every fact of one kind kforge ships, overlaid with the repo's own: a
    repo's fact for the same manufacturer and MPN replaces the shipped one.
    `read(path, makers)` reads one file. Two files in one folder for one
    part are refused, since nothing says which is right.

    A repo's legacy fact, filed under its LCSC number, replaces the shipped
    fact carrying that number, as it did when facts were keyed on it, and
    takes that fact's maker and MPN where it names none of its own."""
    from kforge.facts import _root, overlay_root

    makers = load_makers(repo)
    merged: dict[PartKey, F] = {}
    overlay = overlay_root(repo)
    for root in (Path(str(_root())), overlay):
        if root is None or not (root / folder).is_dir():
            continue
        here: dict[PartKey, str] = {}
        for path in sorted((root / folder).glob("*.toml")):
            fact = read(path, makers)
            if fact.ident.legacy:
                fact = _stand_in(fact, merged)
            key = fact.ident.key
            if key in here:
                raise ForgeError(
                    f"two {kind} facts for {key}: {here[key]} and {path.name} "
                    f"in {root / folder}. Delete the one that is wrong"
                )
            here[key] = path.name
            merged[key] = fact
    return FactIndex(merged, makers, kind)


def _stand_in[F: Identified](fact: F, merged: dict[PartKey, F]) -> F:
    """A legacy fact, in place of the shipped fact carrying its LCSC number:
    that fact leaves `merged`, and lends its maker and MPN where the legacy
    one gives none or the same."""
    ident = fact.ident
    for key, shipped in list(merged.items()):
        theirs = shipped.ident
        if theirs.legacy or theirs.lcsc != ident.lcsc:
            continue
        del merged[key]
        if not ident.maker and (
            not ident.mpn or mpn_key(ident.mpn) == mpn_key(theirs.mpn)
        ):
            ident = dataclasses.replace(
                ident,
                manufacturer=theirs.manufacturer,
                maker=theirs.maker,
                mpn=ident.mpn or theirs.mpn,
            )
    # Every fact kind is a frozen dataclass with an `ident`.
    return dataclasses.replace(cast(Any, fact), ident=ident)


def legacy_fact_warnings(repo: Path | None) -> list[str]:
    """One line for each fact file in the repo's kforge.facts/ still named
    for its LCSC number, saying how to move it. Such a file is read, found
    through its lcsc, so nothing stops; this is how it gets moved."""
    from kforge.facts import OVERLAY_DIR, _root, overlay_root

    overlay = overlay_root(repo)
    if overlay is None:
        return []
    makers = load_makers(repo)
    out = []
    for folder in LEGACY_FOLDERS:
        for path in sorted((overlay / folder).glob("C*.toml")):
            if not _LEGACY_NAME.fullmatch(path.stem):
                continue
            want = _legacy_name(path, folder, makers, Path(str(_root())))
            out.append(
                f"{OVERLAY_DIR}/{folder}/{path.name} is named for its LCSC "
                "number, as facts were before they keyed on manufacturer and "
                "MPN; it is still read, through its lcsc. To move it: add "
                'manufacturer = "..." as the datasheet names the maker, make '
                "mpn the orderable part number, keep lcsc, and rename it "
                f"{want} (CHANGELOG.md, Unreleased)"
            )
    return out


# The folders whose facts are keyed on manufacturer and MPN.
LEGACY_FOLDERS = ("parts", "bodies", "plugs", "bias", "mating")


def _legacy_name(path: Path, folder: str, makers: Makers, shipped_root: Path) -> str:
    """The name a legacy file should have, as far as it or a shipped fact
    for its LCSC number says."""
    import tomllib

    try:
        data = tomllib.loads(path.read_text())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return "<MAKER>__<MPN>.toml"
    raw_maker, raw_mpn = data.get("manufacturer"), data.get("mpn")
    maker = makers.file_token(raw_maker) if isinstance(raw_maker, str) else ""
    mpn = raw_mpn.strip() if isinstance(raw_mpn, str) else ""
    if not maker:
        for other in sorted((shipped_root / folder).glob("*.toml")):
            try:
                theirs = tomllib.loads(other.read_text())
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                continue
            if theirs.get("lcsc") == path.stem and isinstance(
                theirs.get("manufacturer"), str
            ):
                maker = makers.file_token(theirs["manufacturer"])
                mpn = mpn or str(theirs.get("mpn", ""))
                break
    if maker and mpn:
        return fact_filename(maker, mpn)
    if mpn:
        return fact_filename("<MAKER>", mpn)
    return "<MAKER>__<MPN>.toml"


def sorted_facts[F: Identified](facts: Iterable[F]) -> list[F]:
    """Facts in the order a listing shows them: by maker, then MPN."""
    return sorted(facts, key=lambda f: (f.ident.maker.casefold(), f.ident.mpn))
