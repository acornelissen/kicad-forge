"""The KiCad 11 backend: board edits over KiCad's IPC API, headless.

kicad-cli api-server (KiCad 11 and later) opens the board without the GUI,
and kicad-python (kipy) talks to it. This backend carries out only
primitives: the edits of kforge.board.edits ("apply"), a Specctra DSN
export (kicad-cli's own, new in KiCad 11) and a Specctra session import.
A step that still runs its whole logic in pcbnew
(kforge/board/_swig39.py) is refused here, with what to do. Each step
moves over once kforge decides it itself.

kicad-python's headless support is in its 0.10 line, which is not on PyPI
yet; until it is, install it from the commit kforge's CI tests against
(.github/kicad-python.txt). KiCad 11 saves the board in its own format,
which KiCad 10 cannot open.
"""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from pathlib import Path

from kforge import ForgeError
from kforge.kicad import _run as _cli
from kforge.kicad import kicad_cli
from kforge.sexpr import child_span

# Steps this backend carries out. Any other is refused.
MODES = frozenset({"apply", "export_dsn", "import_ses"})
# The board commands that run on KiCad 11, for kforge doctor: those that
# need the steps above, and board place, which needs no KiCad at all.
COMMANDS = (
    "board sync",
    "board unroute",
    "board clean",
    "board route",
    "board place",
    "board widen",
    "board fixvias",
    "board stitch",
    "board fanout",
    "board join",
)

# A headless server loads KiCad's libraries before it answers.
_TIMEOUT_MS = 120_000
# kipy's LibraryType and LibraryLoadStatus (library_types.proto), by their
# numbers on the wire: the footprint table, and a library read or failed.
_FOOTPRINT = 2
_LOADED, _ERROR = 3, 4


class IpcBackend:
    """KiCad 11: the step runs over the IPC API of a headless api-server."""

    name = "KiCad IPC API (kicad-cli api-server)"

    def run(self, plan: dict, mode: str) -> dict:
        if mode not in MODES:
            raise ForgeError(
                f"kforge board {mode} does not run on KiCad 11 yet: it still "
                "needs pcbnew, which KiCad 11 removed. Run it with KiCad 10 "
                "(KFORGE_KICAD_CLI and KFORGE_KICAD_PYTHON); kforge doctor "
                "says which steps run on KiCad 11"
            )
        pcb = Path(plan["pcb"]).resolve()
        if mode == "export_dsn":
            _cli(["pcb", "export", "specctra", "-o", str(plan["dsn"]), str(pcb)])
            return {}
        try:
            from kipy import KiCad
        except ImportError as e:
            raise ForgeError(
                "kforge edits boards on KiCad 11 through kicad-python 0.10 or "
                "later, which is not installed; install the version in "
                "kforge's .github/kicad-python.txt"
            ) from e
        # What the ids of new items follow from: the board as the step found
        # it, before anything here writes it.
        seed = _seed(plan.get("seed_pcb") or pcb, plan.get("seed_step", mode))
        edits = list(plan.get("edits", []))
        new = edits[0] if edits and edits[0]["op"] == "new_board" else None
        if new is not None:
            _create(KiCad, pcb, new)
        settings = _Settings.of(edits, new)
        settings.write(pcb)
        with KiCad(
            headless=True,
            file_path=str(pcb),
            kicad_cli_path=kicad_cli(),
            timeout_ms=_TIMEOUT_MS,
        ) as kicad:
            if mode == "import_ses":
                return import_ses(kicad, kicad.get_board(), plan["ses"], seed)
            rest = [e for e in edits if e["op"] not in ("new_board", "set_layer_type")]
            report = apply(kicad.get_board(), rest, seed, kicad)
        settings.check(pcb)
        return report


def _create(KiCad, pcb: Path, e: dict) -> None:
    """A new board, saved with its copper layer count. KiCad's server needs
    no file to start; it makes a project for the board when there is none."""
    from kipy.proto.common.types import base_types_pb2

    with KiCad(
        headless=True, kicad_cli_path=kicad_cli(), timeout_ms=_TIMEOUT_MS
    ) as kicad:
        kicad.create_document(str(pcb), base_types_pb2.DocumentType.DOCTYPE_PCB)
        board = kicad.get_board()
        if e.get("copper_layers"):
            board.set_enabled_layers(
                int(e["copper_layers"]), board.get_enabled_layers()
            )
        board.save()


class _Settings:
    """Board settings KiCad 11's API cannot write: a board's thickness
    (UpdateBoardStackup has no handler in 11.0.0-rc1) and a layer's type
    (no message carries it). Each is one token in the board file, written
    before KiCad opens the board, then read back from the board KiCad
    saves: if KiCad did not keep it, the step fails."""

    def __init__(self, thickness_nm: int | None, types: dict[str, str]):
        self.thickness_nm = thickness_nm
        self.types = types

    @classmethod
    def of(cls, edits: list[dict], new: dict | None) -> _Settings:
        return cls(
            (new or {}).get("thickness_nm"),
            {e["layer"]: e["kind"] for e in edits if e["op"] == "set_layer_type"},
        )

    def write(self, pcb: Path) -> None:
        if self.thickness_nm is None and not self.types:
            return
        text = pcb.read_text()
        if self.thickness_nm is not None:
            general = child_span(text, 0, len(text), "general")
            th = child_span(text, *general, "thickness") if general else None
            if th is None:
                raise ForgeError(f"{pcb.name} declares no thickness in (general ...)")
            mm = f"{round(self.thickness_nm / 1e6, 6):g}"
            text = text[: th[0]] + f"(thickness {mm})" + text[th[1] :]
        for name, kind in self.types.items():
            layers = child_span(text, 0, len(text), "layers")
            if layers is None:
                raise ForgeError(f"{pcb.name} has no (layers ...) table")
            block = text[layers[0] : layers[1]]
            entry = re.compile(r'(\(\d+\s+"' + re.escape(name) + r'"\s+)[a-z_]+')
            if not entry.search(block):
                raise ForgeError(f"unknown layer {name}")
            block = entry.sub(lambda m, kind=kind: m.group(1) + kind, block, count=1)
            text = text[: layers[0]] + block + text[layers[1] :]
        pcb.write_text(text)

    def check(self, pcb: Path) -> None:
        if self.thickness_nm is None and not self.types:
            return
        from kforge.board.sync_plan import read_board
        from kforge.model.from_pcb import load_pcb

        if self.thickness_nm is not None:
            got = load_pcb(pcb).stackup.board_thickness_mm
            if got is None or round(got * 1e6) != self.thickness_nm:
                raise ForgeError(
                    f"KiCad 11 did not keep the board's thickness: {got} mm"
                )
        types = read_board(pcb).layer_types
        for name, kind in self.types.items():
            if types.get(name) != kind:
                raise ForgeError(
                    f"KiCad 11 did not keep {name} typed {kind}: {types.get(name)}"
                )


def _layer(name: str) -> int:
    """KiCad's own layer name, such as "In1.Cu" or "User.1", as the API's."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    try:
        return BoardLayer.Value("BL_" + name.replace(".", "_"))
    except ValueError:
        raise ForgeError(f"unknown layer {name}") from None


def _v(p):
    from kipy.geometry import Vector2

    return Vector2.from_xy(int(p[0]), int(p[1]))


def apply(board, edits: list[dict], seed: str = "", kicad=None) -> dict:
    """Carry out the edits on an open board and save it. Every item an edit
    names is looked up before any is changed. New items get ids that follow
    from `seed` and what they are (named), as on KiCad 10 they follow from
    its seeded generator."""
    ops = {e["op"] for e in edits}
    unknown = ops - set(_OPS)
    if unknown:
        raise ForgeError(f"kforge cannot apply an edit of kind {min(unknown)}")
    items = {
        item.id.value: item
        for item in [*board.get_tracks(), *board.get_vias(), *board.get_zones()]
    }
    named_ = []
    for e in edits:
        named_ += e.get("uuids", [])
        if e["op"] in ("update_footprint", "set_track", "set_via", "set_label"):
            named_.append(e["uuid"])
        if e["op"] == "add_footprint" and e["replaces"]:
            named_.append(e["replaces"])
    # Footprints and drawings only when an edit needs them: board route
    # applies edits to the routing alone, on boards of hundreds of parts.
    footprints = {}
    if ops & {"add_footprint", "update_footprint", "set_label"} or any(
        u not in items for u in named_
    ):
        footprints = {fp.id.value: fp for fp in board.get_footprints()}
        items.update({s.id.value: s for s in board.get_shapes()})
        items.update(footprints)
    missing = [u for u in named_ if u not in items]
    if missing:
        raise ForgeError(f"no track, via or zone {missing[0]} on the board")
    applied = 0
    for e in edits:
        if e["op"] == "set_origin":
            _set_origin(board, e)
            applied += 1
        elif e["op"] == "enable_layers":
            _enable_layers(board, e["layers"])
            applied += 1
    locked = []
    for e in edits:
        if e["op"] == "lock":
            for u in e["uuids"]:
                items[u].locked = e["locked"]
                locked.append(items[u])
    if locked:
        board.update_items(locked)
    applied += len(locked)
    moved = [_set_track(items[e["uuid"]], e) for e in edits if e["op"] == "set_track"]
    moved += [_set_via(items[e["uuid"]], e) for e in edits if e["op"] == "set_via"]
    if moved:
        board.update_items(moved)
    applied += len(moved)
    changed = _footprints(board, edits, footprints, seed, kicad)
    applied += changed
    if "set_label" in ops:
        if changed:
            # The footprints as the edits above left them.
            footprints = {fp.id.value: fp for fp in board.get_footprints()}
        applied += _set_labels(board, edits, footprints)
    doomed = [u for e in edits if e["op"] == "remove" for u in e["uuids"]]
    now = [items[u] for u in doomed if u not in footprints]
    if now:
        board.remove_items(now)
    new = [_shape(e) for e in edits if e["op"] == "add_shape"]
    new += [_zone(e) for e in edits if e["op"] == "add_zone"]
    new += [_track(e) for e in edits if e["op"] == "add_track"]
    new += [_via(e) for e in edits if e["op"] == "add_via"]
    if new:
        board.create_items(named(new, seed))
    # Footprints go last, as on KiCad 10, once every other edit is made.
    gone = [items[u] for u in doomed if u in footprints]
    gone += [footprints[e["replaces"]] for e in edits
             if e["op"] == "add_footprint" and e["replaces"]]  # fmt: skip
    if gone:
        board.remove_items(gone)
    board.save()
    return {"applied": applied + len(doomed) + len(new)}


_OPS = (
    "remove", "lock", "set_origin", "enable_layers", "add_nets", "add_footprint",
    "update_footprint", "park", "add_shape", "add_zone", "add_track", "set_track",
    "set_via", "add_via", "set_label",
)  # fmt: skip


def _set_labels(board, edits: list[dict], footprints: dict) -> int:
    """Show each footprint's reference label where its SetLabel says,
    centred, as KiCad 10's apply does (_swig39._set_label)."""
    from kipy.board_types import FootprintInstance
    from kipy.proto.common.types import enums_pb2 as enums

    changed = []
    for e in edits:
        if e["op"] != "set_label":
            continue
        proto = footprints[e["uuid"]].proto
        field = proto.reference_field
        field.visible = True
        field.text.layer = _layer(e["layer"])
        text = field.text.text
        text.position.CopyFrom(_v((e["x"], e["y"])).proto)
        a = text.attributes
        a.size.x_nm = a.size.y_nm = int(e["height"])
        a.stroke_width.value_nm = int(e["thickness"])
        a.horizontal_alignment = enums.HorizontalAlignment.HA_CENTER
        a.vertical_alignment = enums.VerticalAlignment.VA_CENTER
        a.angle.value_degrees = float(e["angle"])
        changed.append(FootprintInstance(proto))
    if changed:
        board.update_items(changed)
    return len(changed)


def _enable_layers(board, names: list[str]) -> None:
    """Turn the named layers on, and keep every layer on that was. Only
    layers other than copper: a copper layer is one of the board's count."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    on = list(board.get_enabled_layers())
    on += [_layer(n) for n in names if _layer(n) not in on]
    other = [n for n in on if not BoardLayer.Name(n).endswith("_Cu")]
    board.set_enabled_layers(board.get_copper_layer_count(), other)


def _set_origin(board, e: dict) -> None:
    from kipy.proto.board.board_commands_pb2 import BoardOriginType

    at = _v((e["x"], e["y"]))
    board.set_origin(BoardOriginType.BOT_DRILL, at)
    board.set_origin(BoardOriginType.BOT_GRID, at)


def _footprints(board, edits: list[dict], footprints: dict, seed: str, kicad) -> int:
    """Add, describe, place and park footprints. Nets need no edit of their
    own here: naming one on a pad makes it."""
    adds = [e for e in edits if e["op"] == "add_footprint"]
    updates = [e for e in edits if e["op"] == "update_footprint"]
    if not adds and not updates:
        return 0
    from kipy.board_types import FootprintInstance
    from kipy.errors import ApiError
    from kipy.geometry import Angle
    from kipy.proto.board.board_types_pb2 import BoardLayer

    if adds:
        if kicad is None:
            raise ForgeError("adding footprints needs KiCad's libraries")
        # A headless server has no library loaded until asked.
        kicad.load_all_libraries()
        _wait_for_footprints(kicad, timeout_s=_TIMEOUT_MS / 1000)
    made = {}
    for e in adds:
        old = footprints.get(e["replaces"]) if e["replaces"] else None
        if e["place"]:
            at = (e["place"]["x"], e["place"]["y"])
            back, turn = e["place"]["back"], e["place"]["rotation"]
        elif old is not None:
            at = (old.position.x, old.position.y)
            back, turn = old.layer == BoardLayer.BL_B_Cu, old.orientation.degrees
        else:
            at, back, turn = e["at"], False, 0.0
        try:
            # KiCad 11 turns it, then flips it to the back, which leaves it
            # turned 180 less the turn: given 180 less the turn wanted, it
            # ends there (measured on 11.0.0-rc1 at 0, 30, 90 and 180).
            fp = board.place_footprint_from_library(
                e["footprint"],
                _v(at),
                Angle.from_degrees(180.0 - turn if back else turn),
                BoardLayer.BL_B_Cu if back else BoardLayer.BL_F_Cu,
            )
        except ApiError as err:
            raise ForgeError(
                f"{e['describe']['ref']}: KiCad 11 could not place {e['footprint']} "
                f"from its library tables ({err}); kforge found it in {e['lib_dir']}, "
                "so add that library to KiCad's footprint library table"
            ) from None
        if _off(fp.orientation.degrees, turn):
            raise ForgeError(
                f"{e['describe']['ref']}: KiCad turned it {fp.orientation.degrees:g} "
                f"degrees where kforge asked {turn:g}; this KiCad flips a "
                "footprint other than 11.0.0-rc1 did, so kforge stops"
            )
        proto = fp.proto
        if old is not None:
            proto.locked = old.proto.locked
            proto.symbol_path.CopyFrom(old.proto.symbol_path)
            proto.symbol_sheet_name = old.proto.symbol_sheet_name
            proto.symbol_sheet_filename = old.proto.symbol_sheet_filename
            _keep_label(proto, old.proto)
        _describe(proto, e["describe"])
        made[e["describe"]["ref"]] = FootprintInstance(proto)
    changed = []
    for e in updates:
        fp = footprints[e["uuid"]]
        place = e["place"]
        if place and (fp.layer == BoardLayer.BL_B_Cu) != place["back"]:
            from kipy.proto.board.board_commands_pb2 import BoardFlipDirection

            board.flip_items([fp], BoardFlipDirection.BFD_TOP_BOTTOM)
            fp = next(f for f in board.get_footprints() if f.id.value == e["uuid"])
        if place:
            fp.position = _v((place["x"], place["y"]))
            fp.orientation = Angle.from_degrees(place["rotation"])
        proto = fp.proto
        _describe(proto, e["describe"])
        changed.append(FootprintInstance(proto))
    for e in edits:
        if e["op"] == "park":
            _park(board, [made[r] for r in e["refs"]], e["origin"])
    if made:
        # KiCad gives a placed footprint and everything in it new random
        # ids, and keeps the ids a client names only on an update: so the
        # footprint goes back in under a named id, and its contents are
        # named by an update.
        placed = list(made.values())
        board.remove_items(placed)
        for fp in placed:
            fp.proto.id.value = _name(
                seed, "footprint", fp.proto.reference_field.text.text.text
            )
        created = board.create_items(placed)
        changed += [_name_contents(fp, seed) for fp in created]
    if changed:
        board.update_items(changed)
    return len(adds) + len(updates)


def _wait_for_footprints(kicad, timeout_s: float, poll_s: float = 0.5) -> None:
    """Wait until KiCad has read, or failed to read, every footprint library
    in its tables. KiCad 11.0.0-rc1 reads them in a thread pool a few at a
    time, and calls one it has not reached yet invalid, not loading; so
    kipy's wait_for_libraries, which stops once none is loading, could stop
    between two libraries, with dozens not read (seen with a pool of four
    threads, as on a four-CPU runner)."""
    deadline = time.monotonic() + timeout_s
    while True:
        unread = [
            lib.nickname
            for lib in kicad.get_library_statuses(_FOOTPRINT)
            if lib.status not in (_LOADED, _ERROR)
        ]
        if not unread:
            return
        if time.monotonic() >= deadline:
            raise ForgeError(
                f"KiCad 11 had not read {len(unread)} footprint libraries "
                f"after {timeout_s:g} s ({', '.join(unread[:5])}"
                f"{', ...' if len(unread) > 5 else ''}), so kforge cannot "
                "place footprints from them"
            )
        time.sleep(poll_s)


def _off(a: float, b: float) -> bool:
    """Whether two turns differ, in degrees, any way round."""
    d = (a - b) % 360.0
    return min(d, 360.0 - d) > 1e-6


def _name(seed: str, *parts: str) -> str:
    digest = hashlib.sha256("\0".join((seed, *parts)).encode()).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


def _name_contents(fp, seed: str):
    """The footprint with each item in it named from its own id and place:
    every kind KiCad 11 serialises with an id, so a kind added later (11's
    reference points were) is named too, not left random."""
    from kipy.board_types import FootprintInstance
    from kipy.proto.board import board_types_pb2 as bt

    proto = fp.proto
    own = proto.id.value
    for key in (
        "reference_field",
        "value_field",
        "datasheet_field",
        "description_field",
    ):
        getattr(proto, key).text.id.value = _name(own, key)
    for n, any_ in enumerate(proto.definition.items):
        kind = getattr(bt, any_.TypeName().rpartition(".")[2], None)
        if kind is None:
            raise ForgeError(
                f"KiCad put a {any_.TypeName()} in a footprint, which kforge "
                "cannot name; the board would not be the same twice"
            )
        item = kind()
        any_.Unpack(item)
        # A field's own id is its number; its item id is on its text.
        holder = item.text if kind is bt.Field else item
        field = holder.DESCRIPTOR.fields_by_name.get("id")
        if field is not None and field.message_type.name == "KIID":
            holder.id.value = _name(own, str(n))
            any_.Pack(item)
    return FootprintInstance(proto)


def _describe(proto, d: dict) -> None:
    """Set what kforge says of the part (kforge.board.edits.Describe) on a
    footprint's message."""
    from kipy.proto.board import board_types_pb2 as bt
    from kipy.proto.common.types import enums_pb2 as enums

    proto.reference_field.text.text.text = d["ref"]
    proto.value_field.text.text.text = d["value"]
    if d["path"]:
        del proto.symbol_path.path[:]
        for part in d["path"].strip("/").split("/"):
            proto.symbol_path.path.add().value = part
        proto.symbol_sheet_name = d["sheet"]
        proto.symbol_sheet_filename = d["sheet_file"]
    own = {
        "Reference": proto.reference_field,
        "Value": proto.value_field,
        "Datasheet": proto.datasheet_field,
        "Description": proto.description_field,
    }
    items = proto.definition.items
    fields = {}
    for any_ in items:
        if any_.Is(bt.Field.DESCRIPTOR):
            f = bt.Field()
            any_.Unpack(f)
            fields[f.name] = (any_, f)
    for key, value in d["fields"]:
        if key in own:
            own[key].text.text.text = value
            own[key].visible = False
            continue
        any_, f = fields.get(key, (None, None))
        if f is None:
            # Where KiCad 10's pcbnew puts a field it adds: on the
            # footprint's own spot, on the silkscreen of its side.
            f = bt.Field()
            f.name = key
            f.text.layer = (
                bt.BoardLayer.BL_B_SilkS
                if proto.layer == bt.BoardLayer.BL_B_Cu
                else bt.BoardLayer.BL_F_SilkS
            )
            f.text.text.position.CopyFrom(proto.position)
            # A message's defaults are not a new field's: say KiCad's own
            # (1.27 mm, upright, centred, single-spaced) as pcbnew makes it.
            a = f.text.text.attributes
            a.angle.value_degrees = proto.orientation.value_degrees
            a.size.x_nm = a.size.y_nm = 1_270_000
            a.keep_upright = True
            a.line_spacing = 1.0
            a.horizontal_alignment = enums.HorizontalAlignment.HA_CENTER
            a.vertical_alignment = enums.VerticalAlignment.VA_CENTER
            any_ = items.add()
        f.text.text.text = value
        f.visible = False
        any_.Pack(f)
    attrs = proto.attributes
    attrs.do_not_populate = bool(d["dnp"])
    attrs.exclude_from_bill_of_materials = bool(d["out_of_bom"])
    attrs.exclude_from_position_files = bool(d["out_of_pos"])
    nets = dict(d["pads"])
    keep = []
    for any_ in items:
        if any_.Is(bt.Pad.DESCRIPTOR):
            pad = bt.Pad()
            any_.Unpack(pad)
            pad.net.name = nets.get(pad.number, "")
            if pad.number in d["solid"]:
                pad.pad_stack.zone_settings.zone_connection = (
                    bt.ZoneConnectionStyle.ZCS_FULL
                )
            any_.Pack(pad)
        if d["no_model"] and any_.Is(bt.Footprint3DModel.DESCRIPTOR):
            continue
        keep.append(any_)
    if len(keep) != len(items):
        del items[:]
        items.extend(keep)


def _keep_label(proto, old) -> None:
    """Put the new copy's reference label where the old one's was, as KiCad
    10's sync does (_swig39._keep_label)."""
    new, was = proto.reference_field, old.reference_field
    new.text.layer = was.text.layer
    new.visible = was.visible
    a, b = new.text.text.attributes, was.text.text.attributes
    a.size.CopyFrom(b.size)
    a.stroke_width.CopyFrom(b.stroke_width)
    a.horizontal_alignment = b.horizontal_alignment
    a.vertical_alignment = b.vertical_alignment
    a.angle.CopyFrom(b.angle)
    new.text.text.position.CopyFrom(was.text.text.position)


def _park(board, footprints: list, origin) -> None:
    """New parts with no placement, in rows below the board's edges, as
    KiCad 10's sync lays them (_swig39._park)."""
    from kipy.proto.board import board_commands_pb2 as bc

    if not footprints:
        return
    cmd = bc.GetBoardBoundingBox()
    cmd.board.CopyFrom(board.document)
    cmd.mode = bc.BoardBoundingBoxMode.BBBM_BOARD_EDGES_ONLY
    edges = board._kicad.send(cmd, bc.BoardBoundingBoxResponse).box
    if edges.size.x_nm > 0:
        left = edges.position.x_nm
        top = edges.position.y_nm + edges.size.y_nm + 5_000_000
        width = edges.size.x_nm
    else:
        left, top, width = int(origin[0]), int(origin[1]) + 5_000_000, 0
    width = max(width, 50_000_000)
    gap = 1_000_000
    x, y, row = left, top, 0
    boxes = board.get_item_bounding_box(footprints, include_text=False)
    for fp, box in zip(footprints, boxes, strict=True):
        w, h = box.size.x, box.size.y
        if x > left and x + w > left + width:
            x, y, row = left, y + row + gap, 0
        at = fp.position
        fp.position = _v((x + at.x - box.pos.x, y + at.y - box.pos.y))
        x += w + gap
        row = max(row, h)


def _shape(e: dict):
    from kipy.board_types import BoardArc, BoardCircle, BoardSegment

    pts = [_v(p) for p in e["points"]]
    if e["kind"] == "line":
        s = BoardSegment()
        s.start, s.end = pts
    elif e["kind"] == "circle":
        s = BoardCircle()
        s.center, s.radius_point = pts
    else:
        s = BoardArc()
        s.start, s.mid, s.end = pts
    s.layer = _layer(e["layer"])
    s.attributes.stroke.width = int(e["width"])
    return s


def _track(e: dict):
    from kipy.board_types import Net, Track

    t = Track()
    t.start, t.end = _v(e["start"]), _v(e["end"])
    t.width = int(e["width"])
    t.layer = _layer(e["layer"])
    t.net = Net(name=e["net"])
    t.locked = bool(e.get("locked"))
    return t


def _via(e: dict):
    """A via, one ring on every copper layer it spans (a normal padstack):
    through, or a microvia between the two layers e["layers"] names, its
    drill's start and end as KiCad keeps a via's layer pair."""
    from kipy.board_types import Net, Via
    from kipy.proto.board import board_types_pb2 as bt

    v = Via()
    v.position = _v(e["at"])
    span = e.get("layers") or []
    if span:
        try:
            v.proto.type = bt.ViaType.Value("VT_MICRO")
        except ValueError:
            raise ForgeError("this KiCad's API has no microvia type") from None
        v.proto.pad_stack.drill.start_layer = _layer(span[0])
        v.proto.pad_stack.drill.end_layer = _layer(span[1])
    # A normal padstack's one ring is its F.Cu entry, which a new Via may
    # already hold: a second entry would be read after it, and win.
    layers = v.proto.pad_stack.copper_layers
    ring = layers[0] if layers else layers.add()
    ring.layer = _layer("F.Cu")
    ring.shape = bt.PadStackShape.PSS_CIRCLE
    ring.size.x_nm = ring.size.y_nm = int(e["width"])
    v.drill_diameter = int(e["drill"])
    v.net = Net(name=e["net"])
    v.locked = bool(e.get("locked"))
    return v


def _set_track(track, e: dict):
    from kipy.board_types import Track

    if not isinstance(track, Track):
        raise ForgeError(f"{e['uuid']} is not a straight track")
    track.start, track.end = _v(e["start"]), _v(e["end"])
    track.width = int(e["width"])
    return track


def _set_via(via, e: dict):
    from kipy.board_types import Via

    if not isinstance(via, Via):
        raise ForgeError(f"{e['uuid']} is not a via")
    via.position = _v(e["at"])
    via.diameter = int(e["width"])
    via.drill_diameter = int(e["drill"])
    return via


def _zone(e: dict):
    from kipy.board_types import Zone
    from kipy.proto.board import board_types_pb2 as bt

    z = Zone()
    p = z.proto
    p.name = e["name"]
    p.layers.extend(_layer(name) for name in e["layers"])
    poly = p.outline.polygons.add()
    for x, y in e["points"]:
        poly.outline.nodes.add().point.CopyFrom(_v((x, y)).proto)
    poly.outline.closed = True
    if e["rule_area"]:
        p.type = bt.ZoneType.ZT_RULE_AREA
        forbid = set(e["forbid"])
        r = p.rule_area_settings
        r.keepout_tracks = "tracks" in forbid
        r.keepout_vias = "vias" in forbid
        r.keepout_pads = "pads" in forbid
        r.keepout_copper = "zones" in forbid
        r.keepout_footprints = "footprints" in forbid
        return Zone(p)
    p.type = bt.ZoneType.ZT_COPPER
    p.priority = int(e["priority"])
    c = p.copper_settings
    c.net.name = e["net"]
    c.clearance.value_nm = int(e["clearance"])
    c.min_thickness.value_nm = int(e["min_width"])
    c.connection.zone_connection = (
        bt.ZoneConnectionStyle.ZCS_FULL
        if e["full_pads"]
        else bt.ZoneConnectionStyle.ZCS_THERMAL
    )
    c.connection.thermal_spokes.gap.value_nm = int(e["thermal_gap"])
    c.connection.thermal_spokes.width.value_nm = int(e["spoke"])
    return Zone(p)


def _seed(pcb, step: str) -> str:
    """What the ids of a step's new items follow from: the board it starts
    from and the step, as KiCad 10's seeded run (_swig39._seed)."""
    digest = hashlib.sha256(step.encode())
    if Path(pcb).exists():  # a board sync is about to make
        digest.update(Path(pcb).read_bytes())
    return digest.hexdigest()


def import_ses(kicad, board, ses: str, seed: str) -> dict:
    """Apply a Specctra session to the open board and save it: KiCad
    deletes the unlocked tracks and vias and adds the session's, and keeps
    locked ones as they are. kicad-python 0.10 has the command but no
    method for it, so it is sent as its client sends any other.

    KiCad gives what it imports random ids and writes items in id order,
    so two identical routes wrote two different boards. The imported items
    are put back with ids that follow from `seed` and their own content,
    which KiCad keeps when kforge names them."""
    from kipy.proto.board import board_commands_pb2

    def routed():
        return [*board.get_tracks(), *board.get_vias()]

    held = {item.id.value for item in routed()}
    cmd = board_commands_pb2.ImportSpecctraSession()
    cmd.board.CopyFrom(board.document)
    cmd.session_path = str(Path(ses).resolve())
    said = kicad._client.send(cmd, board_commands_pb2.ImportSpecctraSessionResponse)
    if said.skipped_count:
        raise ForgeError(
            f"KiCad could not place {said.skipped_count} of the router's items: "
            f"{said.report.strip()[-400:]}"
        )
    new = [item for item in routed() if item.id.value not in held]
    if new:
        board.remove_items(new)
        board.create_items(named(new, seed))
    board.save()
    return {}


def named(items: list, seed: str) -> list:
    """Copies of `items` with ids that follow from `seed` and what each
    item is (its content without its id); two items exactly alike are
    told apart by a count."""
    keyed = []
    for item in items:
        copy = item.clone()
        # Not what the item is: its own id, and the open board's, which
        # each api-server session draws afresh.
        key = copy.proto.__class__()
        key.CopyFrom(copy.proto)
        key.ClearField("id")
        if key.HasField("parent"):
            key.ClearField("parent")
        keyed.append((key.SerializeToString(deterministic=True), copy))
    keyed.sort(key=lambda k: k[0])
    seen: dict[bytes, int] = {}
    out = []
    for content, copy in keyed:
        n = seen[content] = seen.get(content, -1) + 1
        name = hashlib.sha256(seed.encode() + content + str(n).encode()).digest()
        copy.id.value = str(uuid.UUID(bytes=name[:16], version=4))
        out.append(copy)
    return out
