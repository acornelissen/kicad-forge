"""Set a library symbol's pin types and names from a datasheet table.

easyeda2kicad types every pin `unspecified`, so KiCad's ERC checks nothing
on that part, and its names are often wrong or missing: a USBLC6-2SC6 came
with pins named only "1" to "6", a MAX17048 with `~{ALRT}`. Fixing them by
hand left no record of what each pin was set from. A pin spec is that
record: one TOML per symbol, kept in the board repo, citing the datasheet
table it was read from.

    symbol = "MAX17048G+T10"
    source = "Analog Devices MAX17048 datasheet rev 7, Pin Description"

    [pins]
    1 = { type = "input", name = "CTG" }
    3 = { type = "power_in", name = "VDD" }

The spec must cover every pin of the symbol and name only pins it has, so
a pass from the datasheet is a whole pass. Only each pin's type and name
are written; everything else in the library file is kept as it was.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from kforge import ForgeError
from kforge.config import read_toml
from kforge.sexpr import Quoted, child_span, parse, spans

# KiCad's pin electrical types, less `unspecified`: a spec that says
# "unspecified" has not read the datasheet.
PIN_TYPES = frozenset(
    {
        "input",
        "output",
        "bidirectional",
        "tri_state",
        "passive",
        "free",
        "power_in",
        "power_out",
        "open_collector",
        "open_emitter",
        "no_connect",
    }
)


@dataclass(frozen=True)
class PinSpec:
    symbol: str
    source: str
    pins: dict[str, tuple[str, str | None]]  # number -> (type, name or None)


def load_pin_spec(path: Path) -> PinSpec:
    data = read_toml(Path(path))
    for key in ("symbol", "source"):
        if not str(data.get(key, "")).strip():
            raise ForgeError(f"{Path(path).name}: no {key!r}; cite the datasheet table")
    pins = {}
    for number, entry in data.get("pins", {}).items():
        kind = entry.get("type")
        if kind not in PIN_TYPES:
            raise ForgeError(
                f"{Path(path).name}: pin {number} has type {kind!r}; use one of "
                f"{', '.join(sorted(PIN_TYPES))}"
            )
        pins[str(number)] = (kind, entry.get("name"))
    return PinSpec(symbol=data["symbol"], source=data["source"], pins=pins)


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def apply_pins(text: str, spec: PinSpec) -> str:
    """The library text with spec.symbol's pins set. Pure."""
    found = [
        s
        for s in spans(text, 0, len(text), "symbol")
        if parse(text[s[0] : s[1]]).atom() == spec.symbol
    ]
    if not found:
        raise ForgeError(f"no symbol {spec.symbol!r} in the library")
    start, end = found[0]
    pins = spans(text, start, end, "pin")
    numbers = [parse(text[a:b]).need("number").atom() for a, b in pins]
    missing = [n for n in numbers if n not in spec.pins]
    if missing:
        raise ForgeError(
            f"{spec.symbol}: pin {', '.join(missing)} on the symbol but not in the spec"
        )
    extra = sorted(set(spec.pins) - set(numbers))
    if extra:
        raise ForgeError(
            f"{spec.symbol}: pin {', '.join(extra)} in the spec but not on the symbol"
        )
    # Replace from the end, so earlier spans keep their offsets.
    for (a, b), number in sorted(zip(pins, numbers), reverse=True):
        kind, name = spec.pins[number]
        pin = text[a:b]
        head_end = pin.index(" ", len("(pin "))
        pin = f"(pin {kind}" + pin[head_end:]
        if name is not None:
            n = child_span(pin, 0, len(pin), "name")
            if n is None:
                raise ForgeError(f"{spec.symbol} pin {number}: no name to set")
            old = parse(pin[n[0] : n[1]]).atom()
            if not isinstance(old, Quoted):
                raise ForgeError(f"{spec.symbol} pin {number}: unquoted name")
            at = pin.index('"', n[0])
            close = at + len(_quoted(old))
            pin = pin[:at] + _quoted(name) + pin[close:]
        text = text[:a] + pin + text[b:]
    return text


def set_pins(lib: Path, spec_path: Path) -> PinSpec:
    """Apply the spec at spec_path to the symbol library file lib."""
    spec = load_pin_spec(spec_path)
    lib = Path(lib)
    lib.write_text(apply_pins(lib.read_text(), spec))
    return spec
