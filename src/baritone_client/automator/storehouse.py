"""Build a stone storehouse beside the starter house, lined with double chests.

Home storage filled up inside the house. Live A1 2026-12-10: the 5x5 interior
held 7 single chests, 6 of them 25-27 of 27 slots full; one more chest sat on
the roof above the door, and 29 slots were free at home. Everything at home
(repair, the door, the respawn bed, the home anchor, lighting, interior
clearing) is keyed to that 7x7 house, so it is not enlarged. A separate
building is added instead.

Layout, ``WIDTH`` along x by ``LENGTH`` along z by ``HEIGHT``: a floor at y
(level natural ground counts; holes are filled with stone), stone walls at
y+1..y+3 and a stone roof at y+4, with a door in the north wall at x+3.
Inside, six double chests (324 slots) stand against the west and east walls,
each half placed from the aisle cell beside it so both halves face the aisle
and join. Two torches on the aisle keep the room too bright for spawns:
chests must not share a dark room with a creeper.

The site is a dry, level, clear footprint found in one ``get_view`` from the
house. It keeps clear of the house, its door approach and the farm plots, and
stays close enough that its chests count as home storage for every banking
job. Work is resumable and bounded: each house-upkeep pass does one stage's
batch: site, shell, door, light, then chests.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

Position = Tuple[int, int, int]
WIDTH, LENGTH, HEIGHT = 7, 9, 4
DOOR_DX = 3
#: (first half, second half, aisle x offset) of each double chest, relative.
CHEST_PAIRS = tuple(
    ((wall, 1, dz), (wall, 1, dz + 1), aisle)
    for wall, aisle in ((1, 2), (5, 4))
    for dz in (2, 4, 6)
)
TORCHES = ((3, 1, 3), (3, 1, 6))
#: Start only when home chests have less free room than one double chest.
FREE_SLOT_FLOOR = 54
#: Spare stone (carried plus banked at home) needed to start the shell.
START_STONE = 250
#: Keep the storehouse within home storage reach of the base anchor.
MAX_FROM_HOME = 22.0
MAX_RISE = 4
HOUSE_CLEARANCE = 3
DOOR_APPROACH = 5
PLOT_CLEARANCE = 6
VIEW_RADIUS = 24
SHELL_BATCH = 24
PAIRS_PER_PASS = 2
SCORE = 105  # above the stone re-clad (100), below house repair (110)
FAIL_RETRY_SECONDS = 3600.0
NO_SITE_RETRY_SECONDS = 86400.0
DONE_RECHECK_SECONDS = 6 * 3600.0
KEY = "storehouse"
CHEST = "minecraft:chest"
#: Furnishings found in a shell cell are kept: they close the gap and the bot relies on them.
_KEEP = ("chest", "barrel", "_bed", "door", "furnace", "crafting_table", "smoker")
_PLANTS = ("grass", "flower", "fern", "snow", "vine", "bush", "dandelion", "poppy",
           "tulip", "orchid", "allium", "bluet", "daisy", "cornflower", "lily_of")


def _record(state: Any) -> dict:
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        return {}
    record = custom.get(KEY)
    if not isinstance(record, dict):
        record = custom[KEY] = {}
    return record


def _number(record: Mapping[str, Any], key: str) -> float:
    try:
        return float(record.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def origin_of(state: Any) -> Optional[Position]:
    value = _record(state).get("origin")
    try:
        return tuple(int(v) for v in value) if value is not None and len(value) == 3 else None
    except (TypeError, ValueError):
        return None


def _at(origin: Position, offset) -> Position:
    return (origin[0] + offset[0], origin[1] + offset[1], origin[2] + offset[2])


# --- geometry -------------------------------------------------------------------

def shell_plan(origin: Position) -> List[Tuple[Position, str]]:
    """Floor, then wall courses bottom up, then roof; the doorway is left open."""
    x, y, z = origin
    cells = [((x + dx, y, z + dz), "floor") for dx in range(WIDTH) for dz in range(LENGTH)]
    for dy in range(1, HEIGHT):
        for dx in range(WIDTH):
            for dz in range(LENGTH):
                if not (dx in (0, WIDTH - 1) or dz in (0, LENGTH - 1)):
                    continue
                if dz == 0 and dx == DOOR_DX and dy in (1, 2):
                    continue
                cells.append(((x + dx, y + dy, z + dz), "wall"))
    cells += [((x + dx, y + HEIGHT, z + dz), "roof") for dx in range(WIDTH) for dz in range(LENGTH)]
    return cells


def _matches(block: str, role: str) -> bool:
    from ..common import harness_ops
    from ..common.house_clearing import STONE_SHELL_BLOCKS

    if any(token in block for token in _KEEP):
        return True
    if role == "floor":
        return harness_ops._is_solid_support_block(block) and not any(
            token in block for token in ("leaves", "_log", "torch"))
    return block in STONE_SHELL_BLOCKS


def _rect_gap(rect, x0: int, z0: int, x1: int, z1: int) -> float:
    """Horizontal distance between two inclusive rectangles (0 when touching)."""
    ax0, az0, ax1, az1 = rect
    dx = max(ax0 - x1, x0 - ax1, 0)
    dz = max(az0 - z1, z0 - az1, 0)
    return math.hypot(dx, dz)


def find_site(voxels: Iterable[Mapping[str, Any]], center: Position, *, anchor: Position,
              house: Position, keep_clear: Sequence[Position] = ()) -> Optional[Position]:
    """The best storehouse origin in one view: level, dry, clear and out of the way.

    Ground is natural ground only, so paths and placed blocks never pass as
    level earth. Above the floor every cell up to the roof must be empty, a
    plant or a torch (base lighting scatters them; the shell replaces any it
    meets): no trees, no blocks. The fewest floor holes win, then the site
    nearest the house.
    """
    from ..common.site_selection import _NATURAL_GROUND

    blocks: Dict[Position, str] = {}
    for voxel in voxels:
        try:
            blocks[(int(voxel["x"]), int(voxel["y"]), int(voxel["z"]))] = str(voxel.get("id", ""))
        except (KeyError, TypeError, ValueError):
            continue
    ground: Dict[Tuple[int, int], int] = {}
    wet: Dict[Tuple[int, int], int] = {}
    for (x, y, z), block in blocks.items():
        if block in _NATURAL_GROUND:
            ground[(x, z)] = max(y, ground.get((x, z), -64))
        if "water" in block or "lava" in block:
            wet[(x, z)] = max(y, wet.get((x, z), -64))
    hx, _hy, hz = house
    house_rect = (hx - HOUSE_CLEARANCE, hz - DOOR_APPROACH, hx + 6 + HOUSE_CLEARANCE, hz + 6 + HOUSE_CLEARANCE)
    # House fixtures (bed, furnace, the anchor) are covered by the house's own clearance.
    keep_clear = [p for p in keep_clear if _rect_gap(house_rect, p[0], p[2], p[0], p[2]) > 0]
    candidates = []
    cx, _cy, cz = center
    for ox in range(cx - VIEW_RADIUS, cx + VIEW_RADIUS - WIDTH + 2):
        for oz in range(cz - VIEW_RADIUS, cz + VIEW_RADIUS - LENGTH + 2):
            rect = (ox, oz, ox + WIDTH - 1, oz + LENGTH - 1)
            mid = (ox + (WIDTH - 1) / 2, oz + (LENGTH - 1) / 2)
            if (math.hypot(mid[0] - anchor[0], mid[1] - anchor[2]) > MAX_FROM_HOME
                    or _rect_gap(house_rect, *rect) == 0
                    or any(_rect_gap(rect, p[0], p[2], p[0], p[2]) < PLOT_CLEARANCE for p in keep_clear)):
                continue
            columns = [(ox + dx, oz + dz) for dx in range(WIDTH) for dz in range(LENGTH)]
            # The door's approach must be walkable ground too.
            approach = [(ox + DOOR_DX, oz - 1), (ox + DOOR_DX, oz - 2)]
            if any(column not in ground for column in columns + approach):
                continue
            heights = [ground[column] for column in columns]
            y0 = max(heights)
            if (y0 - min(heights) > 1 or abs(y0 + 1 - anchor[1]) > MAX_RISE
                    or any(abs(ground[column] - y0) > 1 for column in approach)
                    or any(wet.get(column, -64) >= y0 - 1 for column in columns + approach)):
                continue
            clear = all(
                not (block := blocks.get((column[0], y, column[1]), "")) or "air" in block
                or any(token in block for token in _PLANTS + ("torch",))
                for column in columns + approach
                for y in range(y0 + 1, y0 + HEIGHT + 1)
            )
            if not clear:
                continue
            holes = sum(height < y0 for height in heights)
            distance = math.hypot(mid[0] - (hx + 3), mid[1] - (hz + 3))
            candidates.append((holes, distance, ox, y0, oz))
    if not candidates:
        return None
    _holes, _distance, ox, y0, oz = min(candidates)
    return (ox, y0, oz)


# --- choosing a pass ------------------------------------------------------------

def home_free_slots(state: Any, anchor) -> Optional[int]:
    """Free slots the catalog last saw in home chests, or None without a catalog."""
    from ..common.storage_catalog import catalog_for
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    if anchor is None or not getattr(state, "checkpoint_dir", None):
        return None
    try:
        rows = catalog_for(None, state).list_containers()
    except Exception:
        return None
    free = 0
    for row in rows:
        try:
            x, y, z = int(row["x"]), int(row["y"]), int(row["z"])
            room = int(row.get("capacity_slots") or 0) - int(row.get("occupied_slots") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if ("overworld" in str(row.get("dimension", "")) and abs(y - anchor[1]) <= HOME_VERTICAL
                and math.hypot(x - anchor[0], z - anchor[2]) <= HOME_RADIUS):
            free += max(0, room)
    return free


def storehouse_wanted(state: Any, counts: Mapping[str, Any], *, now: Optional[float] = None) -> bool:
    """A started storehouse resumes; a new one needs full home chests and stone."""
    from ..common.food_supply import _base_anchor
    from .stone_house import home_stone, spare_stone

    record = _record(state)
    current = time.time() if now is None else float(now)
    if _number(record, "next_attempt") > current:
        return False
    if record.get("done"):
        return current - _number(record, "checked_at") >= DONE_RECHECK_SECONDS
    if origin_of(state) is not None:
        return True
    anchor = _base_anchor(state)
    free = home_free_slots(state, anchor)
    if free is None or free >= FREE_SLOT_FLOOR:
        return False
    carried = sum(spare_stone(counts or {}).values())
    return carried >= START_STONE or carried + home_stone(state, anchor) >= START_STONE


def storehouse_due(state: Any, signals: Any, house, *, now: Optional[float] = None) -> bool:
    """Offer a pass: building time near the house, and a storehouse wanted."""
    from .stone_house import work_window

    return (house is not None and work_window(signals, house)
            and storehouse_wanted(state, getattr(signals, "inventory", {}) or {}, now=now))


# --- the stages ---------------------------------------------------------------------

def _block(client: Any, position: Position) -> str:
    from ..common.base import _house_block_id

    return _house_block_id(client, *position)


def _choose_site(client: Any, state: Any, house: Position) -> Optional[Position]:
    """Pick a site from one view; farm plots, the bed and the food source stay clear."""
    from ..common.food_supply import _base_anchor
    from .base_lighting import base_points

    anchor = _base_anchor(state) or house
    here = client.transport.dispatch("get_state", {})
    position = here.get("block_position", here.get("position", {}))
    try:
        center = (int(position["x"]), int(position["y"]), int(position["z"]))
    except (KeyError, TypeError, ValueError):
        return None
    view = client.transport.dispatch("get_view", {"radius": VIEW_RADIUS})
    view = view.get("data", view) if isinstance(view, Mapping) else {}
    return find_site(view.get("voxels", []), center, anchor=anchor, house=house,
                     keep_clear=base_points(state))


def _build_shell(client: Any, state: Any, missing: List[Tuple[Position, str]]) -> Tuple[int, str]:
    """Place up to ``SHELL_BATCH`` missing shell blocks; ``(placed, stop reason)``."""
    from ..common import base
    from ..common.build_safety import has_build_survival_margin
    from ..common.house_clearing import HOUSE_AIR, break_house_block
    from ..common.inventory import get_inventory
    from .stone_house import fetch_stone, spare_stone

    fetch_stone(client, state, min(SHELL_BATCH, len(missing)))
    placed = 0
    client.transport.dispatch("chat", {"message": "#set allowBreak false"})
    try:
        for cell, _role in missing[:SHELL_BATCH]:
            material = next(iter(spare_stone(get_inventory(client))), None)
            if material is None:
                return placed, "out of spare stone"
            if not has_build_survival_margin(client):
                return placed, "health or hunger fell below the construction margin"
            current = _block(client, cell)
            if current not in HOUSE_AIR and not any(t in current for t in _PLANTS + ("water",)):
                break_house_block(client, *cell, current)
            if not base.robust_place(client, *cell, material):
                return placed, f"could not place {material.split(':')[-1]} at {cell}"
            placed += 1
    finally:
        client.transport.dispatch("cancel", {})
        client.transport.dispatch("chat", {"message": "#set allowBreak true"})
    return placed, ""


def _withdraw_planks(client: Any, state: Any, wanted: int) -> None:
    """Top carried planks (any wood) up to ``wanted`` from home storage."""
    from ..common.base import _ALL_PLANKS
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.inventory import count_item
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    anchor = _base_anchor(state)
    for plank in _ALL_PLANKS:
        have = sum(count_item(client, item) for item in _ALL_PLANKS)
        if have >= wanted or anchor is None:
            return
        withdraw_from_home_containers(client, state, plank, count_item(client, plank) + wanted - have,
                                      origin=anchor, radius=HOME_RADIUS, max_vertical=HOME_VERTICAL,
                                      recovery=True)


def _place_door(client: Any, state: Any, origin: Position) -> Tuple[bool, str]:
    """Craft a door from the most plentiful planks (as the house does) and hang it."""
    from ..common import base
    from ..common.inventory import count_item, craft

    door = base.first_available_item(client, base._ALL_DOORS)
    if door is None:
        _withdraw_planks(client, state, 6)
        plenty, planks = max((count_item(client, item), item) for item in base._ALL_PLANKS)
        if plenty >= 6:
            wood = planks.split(":")[-1].replace("_planks", "")
            if not craft(client, f"minecraft:{wood}_door", 1):
                craft(client, "minecraft:oak_door", 1)
        door = base.first_available_item(client, base._ALL_DOORS)
    if door is None:
        return False, "no door, and no planks at home to craft one"
    x, y, z = _at(origin, (DOOR_DX, 1, 0))
    return base._place_north_wall_door(client, x, y, z, door), f"door {door.split(':')[-1]} at {(x, y, z)}"


def _light(client: Any, origin: Position) -> Tuple[int, str]:
    """Torches on the aisle floor; ``place_torch`` crafts them from coal and sticks."""
    from ..common import base

    placed = 0
    for offset in TORCHES:
        cell = _at(origin, offset)
        if "torch" in _block(client, cell):
            continue
        if not base.place_torch(client, *cell):
            return placed, f"could not place a torch at {cell} (no torch, coal or sticks?)"
        placed += 1
    return placed, ""


def _ensure_chests(client: Any, state: Any, wanted: int) -> bool:
    """Carry ``wanted`` chests, crafting the shortfall from banked planks (8 each)."""
    from ..common.inventory import count_item, craft

    short = wanted - count_item(client, CHEST)
    if short <= 0:
        return True
    _withdraw_planks(client, state, 8 * short)
    craft(client, CHEST, short)
    return count_item(client, CHEST) >= wanted


def _place_chest(client: Any, cell: Position, stand: Position) -> bool:
    from ..common import harness_ops
    from ..common.navigation import goto

    if _block(client, cell) == CHEST:
        return True
    if not goto(client, *stand, timeout=30, tolerance=0.5):
        return False
    return (harness_ops.place_block_exact(client, *cell, CHEST, allow_break=True)
            and _block(client, cell) == CHEST)


def _register_pair(client: Any, state: Any, first: Position, second: Position) -> int:
    """Open the pair, record it in the catalog; return the slots it opened with."""
    from ..common import harness_ops
    from ..common.storage_catalog import catalog_for

    catalog = catalog_for(client, state)
    capacity = 0
    for position in (first, second):
        if not harness_ops.open_container(client, position, timeout=5.0, attempts=3):
            continue
        screen = client.transport.dispatch("get_screen", {})
        data = screen.get("data", screen) if isinstance(screen, Mapping) else {}
        slots = list(data.get("slots", []))
        size = int(data.get("total_slots") or len(slots)) - 36
        harness_ops.close_container(client)
        if size not in (27, 54):
            continue
        # A joined pair is one container: one catalog row, so its room counts once.
        catalog.register_container(position, dimension="minecraft:overworld", label="storehouse",
                                   purpose="general_storage",
                                   metadata={"storehouse": True, "paired_coordinates": [list(first), list(second)]})
        catalog.observe_inventory(position, [s for s in slots if int(s.get("slot", -1)) < size],
                                  dimension="minecraft:overworld", capacity_slots=size,
                                  label="storehouse", purpose="general_storage")
        capacity += size
        if size == 54:
            break  # one screen shows both halves
    if capacity == 27:
        print(f"STOREHOUSE: only one chest at {first}/{second} opened; it stays single")
    return capacity


def _place_pairs(client: Any, state: Any, origin: Position) -> Tuple[int, int, str]:
    """Place up to ``PAIRS_PER_PASS`` double chests: ``(pairs, slots, stop reason)``."""
    record = _record(state)
    # A recorded pair whose chest is gone (broken, burnt) is placed again.
    record["pairs"] = [list(p) for p in record.get("pairs", [])
                       if isinstance(p, (list, tuple)) and len(p) == 3 and _block(client, tuple(p)) == CHEST]
    done = {tuple(p) for p in record["pairs"]}
    todo = [pair for pair in CHEST_PAIRS if tuple(_at(origin, pair[0])) not in done]
    pairs = slots = 0
    for first_offset, second_offset, aisle in todo[:PAIRS_PER_PASS]:
        first, second = _at(origin, first_offset), _at(origin, second_offset)
        missing = sum(_block(client, cell) != CHEST for cell in (first, second))
        if missing and not _ensure_chests(client, state, missing):
            return pairs, slots, "no chests, and not enough planks at home to craft them"
        for cell in (first, second):
            stand = (origin[0] + aisle, cell[1], cell[2])
            if not _place_chest(client, cell, stand):
                return pairs, slots, f"could not place a chest at {cell}"
        opened = _register_pair(client, state, first, second)
        if not opened:
            return pairs, slots, f"the chests at {first} did not open"
        record.setdefault("pairs", []).append(list(first))
        pairs, slots = pairs + 1, slots + opened
        print(f"STOREHOUSE: chests at {first}/{second} opened with {opened} slots")
    return pairs, slots, ""


def _progress(record: Mapping[str, Any]) -> int:
    return (int(_number(record, "shell_done")) + int(_number(record, "door"))
            + int(_number(record, "lit")) + 10 * len(record.get("pairs", [])))


def run_storehouse(client: Any, state: Any, house: Position, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """One bounded storehouse pass; the scheduler's result contract.

    ``before``/``after`` count shell blocks in place, torches and ten per
    double chest. A pass that achieves nothing backs off for an hour; no site
    in view backs off for a day.
    """
    from ..common.navigation import goto

    record = _record(state)
    current = time.time() if now is None else float(now)
    before = _progress(record)
    hx, hy, hz = house

    def finish(ok: bool, detail: str, retry: float = FAIL_RETRY_SECONDS):
        after = _progress(record)
        if record.get("done"):
            retry = 0.0  # a finished storehouse waits on its own recheck clock
        if not ok and after <= before:
            record["next_attempt"] = current + retry
        print(f"STOREHOUSE: {detail}")
        return ok or after > before, detail, before, after

    if not goto(client, hx + 3, hy + 1, hz - 2, timeout=60, tolerance=4.0):
        return finish(False, "could not reach the house to work on the storehouse")
    origin = origin_of(state)
    if origin is None:
        origin = _choose_site(client, state, house)
        if origin is None:
            return finish(False, "no dry, level, clear 7x9 site near home", NO_SITE_RETRY_SECONDS)
        record.update(origin=list(origin), started_at=current, done=False)
        print(f"STOREHOUSE: site chosen at {origin}")
    plan = shell_plan(origin)
    missing = [(cell, role) for cell, role in plan if not _matches(_block(client, cell), role)]
    record["shell_done"] = len(plan) - len(missing)
    before = _progress(record)  # ground already level counts as found, not built
    if missing:
        record["done"] = False
        placed, reason = _build_shell(client, state, missing)
        record["shell_done"] = len(plan) - len(missing) + placed
        detail = f"shell {record['shell_done']}/{len(plan)} ({placed} placed this pass)"
        return finish(placed > 0, detail + (f"; {reason}" if reason else ""))
    door = _at(origin, (DOOR_DX, 1, 0))
    from ..common.base import _house_door_aligned

    if not _house_door_aligned(client, *door):
        record.update(door=0, done=False)
        before = _progress(record)
        ok, detail = _place_door(client, state, origin)
        record["door"] = int(ok)
        return finish(ok, ("placed " if ok else "could not place ") + detail)
    record["door"] = 1
    lit_before = sum("torch" in _block(client, _at(origin, t)) for t in TORCHES)
    if lit_before < len(TORCHES):
        record.update(lit=lit_before, done=False)
        before = _progress(record)
        placed, reason = _light(client, origin)
        record["lit"] = lit_before + placed
        return finish(placed > 0 and not reason, f"lit {record['lit']}/{len(TORCHES)}" + (f"; {reason}" if reason else ""))
    record["lit"] = len(TORCHES)
    before = _progress(record)
    pairs, slots, reason = _place_pairs(client, state, origin)
    if len(record.get("pairs", [])) >= len(CHEST_PAIRS):
        record.update(done=True, checked_at=current)
    detail = f"{len(record.get('pairs', []))}/{len(CHEST_PAIRS)} double chests ({slots} slots added this pass)"
    if record.get("done") and not pairs:
        detail = "storehouse complete: shell, door, light and every double chest verified"
    return finish(pairs > 0, detail + (f"; {reason}" if reason else ""))


__all__ = [
    "CHEST_PAIRS", "FREE_SLOT_FLOOR", "LENGTH", "START_STONE", "WIDTH", "find_site",
    "home_free_slots", "origin_of", "run_storehouse", "shell_plan", "storehouse_due",
    "storehouse_wanted",
]
