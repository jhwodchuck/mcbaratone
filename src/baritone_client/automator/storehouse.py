"""Build a stone storehouse beside the starter house, lined with double chests.

Layout, ``WIDTH`` along x by ``LENGTH`` along z by ``HEIGHT``: a floor at y,
stone walls at y+1..y+3 and a stone roof at y+4, with a door in the north
wall at x+3. Natural ground counts as floor.
Six double chests face the centre aisle after both torches are in place.

The site is a dry, clear footprint found in one ``get_view`` from the house.
It keeps clear of the house, its door approach and the farm plots, and stays
close enough that its chests count as home storage for every banking job.

A hillside site is levelled by cut and fill: the floor may
sit up to ``MAX_CUT`` blocks below the highest ground in the footprint (the
room is dug out of the slope) and up to ``MAX_FILL`` blocks above the lowest
(a stone foundation is laid under it). The cheapest earthwork wins, then the
site nearest the house. The north door stays level with the ground outside.

Work is resumable and bounded: each house-upkeep pass does one stage's batch:
site, earthwork and shell, door, light, then chests. When only the outer
roof trim stalls, an enclosed room can be furnished before trim repairs.

Before each block is laid or dug the bot walks to a stand chosen from one
small view: beside the cell, never in its column, and well inside reach.
"""

from __future__ import annotations

import math
import time
from typing import Any, Collection, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

Position = Tuple[int, int, int]
#: (x, z, ground y) of each footprint column that needs a stone foundation.
Footing = Tuple[Tuple[int, int, int], ...]
WIDTH, LENGTH, HEIGHT = 7, 9, 4
DOOR_DX = 3
#: (first half, second half, stand x offset) of each double chest, relative.
#: Chests are placed from the centre aisle, two blocks off: from the column
#: beside them the player's body can overlap the chest and the game refuses it.
CHEST_PAIRS = tuple(
    ((wall, 1, dz), (wall, 1, dz + 1), DOOR_DX)
    for dz in (2, 6, 4)  # fill the ends first so any unjoined singles are isolated
    for wall in (1, 5)
)
TORCHES = ((3, 1, 3), (3, 1, 6))
#: Start only when home chests have less free room than one double chest.
FREE_SLOT_FLOOR = 54
#: Spare stone (carried plus banked at home) needed to start the shell.
START_STONE = 250
#: Cut and fill: blocks dug below the highest ground, and filled above the lowest.
MAX_CUT = 2
MAX_FILL = 4
#: Blocks dug plus blocks filled, at most, to level one site.
MAX_EARTHWORK = 120
#: Bumped when the site rule changes: a no-site back-off from an older rule is retried.
SITE_RULE = 2
#: The server allows 4.5 from the eyes to the face placed against, and a face
#: is half a block from the cell's centre; stand within 3.5 of the centre.
EYE_HEIGHT = 1.62
REACH = 3.5
#: The placement helper walks off on its own past 4.5 from the feet; stay inside 4.
HELPER_RANGE = 4.0
#: Walk near a far cell before looking for a stand, then try this many stands.
NEAR = 8.0
STAND_TRIES = 3
MAX_STAND_MISSES = 2
#: A stand that also reaches the next cells in the batch saves walking.
LOOKAHEAD = 8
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

def shell_plan(origin: Position, footing: Iterable[Sequence[int]] = ()) -> List[Tuple[Position, str]]:
    """Foundation bottom up, floor, interior dug out top down, walls bottom up, roof.

    ``footing`` lists the low columns as ``(x, z, ground y)``: each gets stone
    from just above its ground up to the floor. The interior and the doorway
    are dug out of the slope; the door itself is hung later.
    """
    x, y, z = origin
    low = [(int(c[0]), int(c[1]), int(c[2])) for c in footing]
    cells = [((fx, fy, fz), "fill") for fy in range(y - MAX_FILL, y) for fx, fz, ground in low if ground < fy]
    cells += [((x + dx, y, z + dz), "floor") for dx in range(WIDTH) for dz in range(LENGTH)]
    for dy in range(HEIGHT - 1, 0, -1):
        cells += [((x + dx, y + dy, z + dz), "dig") for dx in range(1, WIDTH - 1) for dz in range(1, LENGTH - 1)]
        if dy <= 2:
            cells.append(((x + DOOR_DX, y + dy, z), "dig"))
    for dy in range(1, HEIGHT):
        cells += [((x + dx, y + dy, z + dz), "wall") for dx, dz in _ring()
                  if not (dz == 0 and dx == DOOR_DX and dy in (1, 2))]
    cells += [((x + dx, y + HEIGHT, z + dz), "roof") for dx in range(WIDTH) for dz in range(LENGTH)]
    return cells


def _ring() -> List[Tuple[int, int]]:
    """The wall's (dx, dz) cells in order around the footprint, so each next
    cell is beside the last and one stand reaches a run of them."""
    w, l = WIDTH - 1, LENGTH - 1
    return ([(dx, 0) for dx in range(w)] + [(w, dz) for dz in range(l)]
            + [(dx, l) for dx in range(w, 0, -1)] + [(0, dz) for dz in range(l, 0, -1)])


def _soft(block: str) -> bool:
    """Air, a plant or a torch: nothing to dig out, and nothing a build must keep."""
    from ..common.house_clearing import HOUSE_AIR
    from ..common.site_selection import _NATURAL_GROUND

    return (block in HOUSE_AIR or "air" in block
            or (block not in _NATURAL_GROUND and any(token in block for token in _PLANTS + ("torch",))))


def _matches(block: str, role: str) -> bool:
    from ..common import harness_ops
    from ..common.house_clearing import STONE_SHELL_BLOCKS

    if any(token in block for token in _KEEP):
        return True
    if role == "dig":
        return _soft(block) or "water" in block  # water cannot be dug; the walls hold it out
    if role in ("floor", "fill"):
        return harness_ops._is_solid_support_block(block) and not any(
            token in block for token in ("leaves", "_log", "torch"))
    return block in STONE_SHELL_BLOCKS


def _rect_gap(rect, x0: int, z0: int, x1: int, z1: int) -> float:
    """Horizontal distance between two inclusive rectangles (0 when touching)."""
    ax0, az0, ax1, az1 = rect
    dx = max(ax0 - x1, x0 - ax1, 0)
    dz = max(az0 - z1, z0 - az1, 0)
    return math.hypot(dx, dz)


def _voxel_map(voxels: Iterable[Mapping[str, Any]]) -> Dict[Position, str]:
    blocks: Dict[Position, str] = {}
    for voxel in voxels:
        try:
            blocks[(int(voxel["x"]), int(voxel["y"]), int(voxel["z"]))] = str(voxel.get("id", ""))
        except (KeyError, TypeError, ValueError):
            continue
    return blocks


def _eye_reach(stand: Position, cell: Position) -> float:
    """From the eyes of a player standing at ``stand`` to the centre of ``cell``."""
    return math.dist((stand[0] + 0.5, stand[1] + EYE_HEIGHT, stand[2] + 0.5),
                     (cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5))


def works_from(stand: Position, cell: Position) -> bool:
    """Whether ``cell`` can be placed or dug from ``stand`` without moving.

    Never from the cell's own column: the bot cannot place where it stands,
    and the placement helper then walks off on its own, up to four blocks.
    Never right beside it at body height either, diagonals included: the
    player is 0.6 wide and need not stand centred, so its body can reach
    into the cell and the game refuses the block.
    """
    if (stand[0], stand[2]) == (cell[0], cell[2]):
        return False
    beside = max(abs(stand[0] - cell[0]), abs(stand[2] - cell[2])) == 1
    if beside and cell[1] in (stand[1], stand[1] + 1):
        return False
    feet = math.dist((stand[0] + 0.5, stand[1], stand[2] + 0.5), cell)
    return _eye_reach(stand, cell) <= REACH and feet <= HELPER_RANGE


def stand_spots(blocks: Mapping[Position, str], seen: Tuple[Position, int], cell: Position,
                keep_off: Collection[Position] = ()) -> List[Position]:
    """Stands from which ``cell`` can be worked, in one view.

    ``blocks`` holds the view's non-air blocks; ``seen`` is its centre and
    radius, outside which nothing is known. A stand has room for feet and
    head (air, a plant or a torch) and solid support below, not leaves, and
    not one of ``keep_off``: the storehouse's own walls and roof, which a
    player cannot climb onto. The roof is reached from the floor inside,
    three blocks below it.
    """
    from ..common.harness_ops import _is_solid_support_block

    (vx, vy, vz), radius = seen
    x, y, z = cell
    spots = []
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            for fy in range(y - 4, y + 3):
                spot = (x + dx, fy, z + dz)
                below, head = (spot[0], fy - 1, spot[2]), (spot[0], fy + 1, spot[2])
                if below in keep_off or not works_from(spot, cell) or any(
                        max(abs(p[0] - vx), abs(p[1] - vy), abs(p[2] - vz)) > radius for p in (below, head)):
                    continue
                support = blocks.get(below, "minecraft:air")
                if (_soft(blocks.get(spot, "minecraft:air")) and _soft(blocks.get(head, "minecraft:air"))
                        and _is_solid_support_block(support)):  # never leaves, snow or plants
                    spots.append(spot)
    return spots


def _best_level(columns, approach, ground, hard, anchor) -> Optional[Tuple[int, int]]:
    """The cheapest floor level for one footprint: ``(earthwork, y)``, or None.

    Earthwork counts blocks dug out above the floor and blocks filled under
    it. Above the floor the hill's own ground may be dug, but a tree or a
    placed block rules the level out.
    """
    heights = [ground[column] for column in columns]
    best = None
    for y0 in range(max(heights) - MAX_CUT, min(heights) + MAX_FILL + 1):
        if abs(y0 + 1 - anchor[1]) > MAX_RISE or any(abs(ground[column] - y0) > 1 for column in approach):
            continue
        if any(y0 < y <= y0 + HEIGHT for column in columns for y in hard.get(column, ())):
            continue
        earthwork = sum(abs(height - y0) for height in heights)
        if earthwork <= MAX_EARTHWORK and (best is None or earthwork < best[0]):
            best = (earthwork, y0)
    return best


def find_site(voxels: Iterable[Mapping[str, Any]], center: Position, *, anchor: Position,
              house: Position, keep_clear: Sequence[Position] = ()) -> Optional[Tuple[Position, Footing]]:
    """The best storehouse site in one view: ``(origin, footing)``, or None.

    Ground is natural ground only, so paths and placed blocks never pass as
    earth. The site is levelled by cut and fill (see the module docstring):
    the least earthwork wins, then the site nearest the house. Plants and
    lighting torches never rule a site out; trees, placed blocks and surface
    water do. The door's approach must be walkable ground with head room.
    """
    from ..common.site_selection import _NATURAL_GROUND

    blocks = _voxel_map(voxels)
    ground: Dict[Tuple[int, int], int] = {}
    wet: Dict[Tuple[int, int], int] = {}
    hard: Dict[Tuple[int, int], List[int]] = {}
    for (x, y, z), block in blocks.items():
        if block in _NATURAL_GROUND:
            ground[(x, z)] = max(y, ground.get((x, z), -64))
        elif "water" in block or "lava" in block:
            wet[(x, z)] = max(y, wet.get((x, z), -64))
        elif not _soft(block):
            hard.setdefault((x, z), []).append(y)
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
            approach = [(ox + DOOR_DX, oz - 1), (ox + DOOR_DX, oz - 2)]
            if any(column not in ground or wet.get(column, -64) >= ground[column]
                   for column in columns + approach):
                continue
            # Head room over the approach: a player walks in on its ground.
            if any(y in (ground[column] + 1, ground[column] + 2)
                   for column in approach for y in hard.get(column, ())):
                continue
            level = _best_level(columns, approach, ground, hard, anchor)
            if level is None:
                continue
            distance = math.hypot(mid[0] - (hx + 3), mid[1] - (hz + 3))
            candidates.append((level[0], distance, ox, level[1], oz))
    if not candidates:
        return None
    _earthwork, _distance, ox, y0, oz = min(candidates)
    footing = tuple((ox + dx, oz + dz, ground[(ox + dx, oz + dz)])
                    for dx in range(WIDTH) for dz in range(LENGTH) if ground[(ox + dx, oz + dz)] < y0 - 1)
    return (ox, y0, oz), footing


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
    from .refined_stone import usable_stone
    from .stone_house import home_stone

    record = _record(state)
    current = time.time() if now is None else float(now)
    if origin_of(state) is None and record.get("site_rule") != SITE_RULE:
        record.pop("next_attempt", None)  # that back-off was set under an older site rule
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
    carried = usable_stone(counts or {})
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


def _choose_site(client: Any, state: Any, house: Position) -> Optional[Tuple[Position, Footing]]:
    """Pick a site from one view; farm plots, the bed and the food source stay clear."""
    from ..common.food_supply import _base_anchor
    from .base_lighting import base_points

    anchor = _base_anchor(state) or house
    center = _standing(client)
    if center is None:
        return None
    return find_site(_view(client, VIEW_RADIUS), center, anchor=anchor, house=house,
                     keep_clear=base_points(state))


def _standing(client: Any) -> Optional[Position]:
    here = client.transport.dispatch("get_state", {})
    here = here.get("data", here) if isinstance(here, Mapping) else {}
    position = here.get("block_position", here.get("position", {}))
    try:
        return (math.floor(float(position["x"])), math.floor(float(position["y"])), math.floor(float(position["z"])))
    except (KeyError, TypeError, ValueError):
        return None


def _view(client: Any, radius: int) -> List[Mapping[str, Any]]:
    view = client.transport.dispatch("get_view", {"radius": radius})
    view = view.get("data", view) if isinstance(view, Mapping) else {}
    return view.get("voxels", []) or []


def _get_in_reach(client: Any, cell: Position, upcoming: Sequence[Position] = (),
                  keep_off: Collection[Position] = (), *, retry: int = 0) -> bool:
    """Stand where ``cell`` can be placed or dug, walking there if need be.

    A far cell is approached first; then one small view picks the stands.
    Stands that also reach more of the ``upcoming`` cells come first, then
    the nearest; up to ``STAND_TRIES`` are walked to.
    """
    from ..common.navigation import goto

    here = _standing(client)
    if here is None:
        return False
    standing_on = (here[0], here[1] - 1, here[2])
    if works_from(here, cell) and standing_on not in keep_off:
        return True
    if math.dist(here, cell) > NEAR:
        client._last_navigation_outcome = None  # a refusal may leave an earlier outcome in place
        if not goto(client, *cell, timeout=60, tolerance=4.0, radius=3) and _unsafe_stop(client):
            return False
        here = _standing(client)
        if here is None:
            return False
        if works_from(here, cell) and (here[0], here[1] - 1, here[2]) not in keep_off:
            return True
    radius = min(12, max(abs(a - b) for a, b in zip(here, cell)) + 4)
    spots = stand_spots(_voxel_map(_view(client, radius)), (here, radius), cell, keep_off)
    ahead = list(upcoming)[:LOOKAHEAD]
    spots.sort(key=lambda spot: (-sum(works_from(spot, c) for c in ahead), math.dist(spot, here), spot))
    if spots and retry:
        start = (retry * STAND_TRIES) % len(spots)
        spots = spots[start:] + spots[:start]
    for spot in spots[:STAND_TRIES]:
        client._last_navigation_outcome = None
        if goto(client, *spot, timeout=30, tolerance=0.5):
            here = _standing(client)
            if here is not None and works_from(here, cell) and (here[0], here[1] - 1, here[2]) not in keep_off:
                return True
        elif _unsafe_stop(client):
            return False
    return False


def _unsafe_stop(client: Any) -> bool:
    """A defensive or unverified navigation stop must end the batch."""
    return getattr(client, "_last_navigation_outcome", None) not in ("arrived", "stalled", "timeout")


def shell_tops(origin: Position) -> set:
    """The walls and roof: never stood on while building."""
    return {cell for cell, role in shell_plan(origin) if role in ("wall", "roof")}


def _build_shell(client: Any, state: Any, missing: List[Tuple[Position, str]],
                 keep_off: Collection[Position] = ()) -> Tuple[int, str]:
    """Lay or dig up to ``SHELL_BATCH`` missing shell cells; ``(done, stop reason)``."""
    from ..common import base
    from ..common.build_safety import has_build_survival_margin
    from ..common.house_clearing import break_house_block
    from ..common.inventory import get_inventory
    from .stone_house import fetch_stone, spare_stone

    record = _record(state)
    retry = int(_number(record, "roof_retries")) if all(role == "roof" for _, role in missing) else 0
    if retry and missing:
        offset = retry % len(missing)
        missing = missing[offset:] + missing[:offset]
    batch = missing[:SHELL_BATCH]
    fetch_stone(client, state, sum(role != "dig" for _cell, role in batch))
    placed = misses = 0
    deferred = ""
    client.transport.dispatch("chat", {"message": "#set allowBreak false"})
    try:
        for index, (cell, role) in enumerate(batch):
            if not has_build_survival_margin(client):
                return placed, "health or hunger fell below the construction margin"
            material = None
            if role != "dig":
                material = next(iter(spare_stone(get_inventory(client))), None)
                if material is None:
                    return placed, "out of spare stone"
            if not _get_in_reach(client, cell, [c for c, _role in batch[index + 1:]], keep_off, retry=retry):
                deferred = f"no stand within reach of {cell}"
                misses += 1
                if role != "roof" or misses >= MAX_STAND_MISSES or _unsafe_stop(client):
                    return placed, deferred
                continue
            if not has_build_survival_margin(client):
                return placed, "health or hunger fell below the construction margin"
            current = _block(client, cell)
            if not current or current == "minecraft:void_air":
                return placed, f"unverified shell cell at {cell}"
            if _matches(current, role):
                continue
            if role == "dig":
                # One block at a time, top down: the slope is dug out of the room.
                break_house_block(client, *cell, current)
                cleared = _block(client, cell)
                if not cleared or cleared == "minecraft:void_air" or not _matches(cleared, "dig"):
                    return placed, f"could not dig out {current.split(':')[-1]} at {cell}"
                placed += 1
                continue
            if not _soft(current) and "water" not in current:
                break_house_block(client, *cell, current)
            if not base.robust_place(client, *cell, material) or _block(client, cell) != material:
                return placed, f"could not place {material.split(':')[-1]} at {cell}"
            placed += 1
    finally:
        client.transport.dispatch("cancel", {})
        client.transport.dispatch("chat", {"message": "#set allowBreak true"})
    return placed, deferred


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
        if not _get_in_reach(client, cell, [_at(origin, t) for t in TORCHES], shell_tops(origin)):
            return placed, f"no stand within reach of {cell}"
        if not base.place_torch(client, *cell) or _block(client, cell) != "minecraft:torch":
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
    if not goto(client, *stand, timeout=30, tolerance=0.5) or _standing(client) != stand:
        return False
    return (_block(client, cell) in ("minecraft:air", "minecraft:cave_air")
            and harness_ops.place_block_exact(client, *cell, CHEST, allow_break=False)
            and _block(client, cell) == CHEST)


def _register_pair(client: Any, state: Any, first: Position, second: Position) -> int:
    """Open the pair, record it in the catalog; return the slots it opened with."""
    from ..common import harness_ops
    from ..common.chest_pairs import chest_partner
    from ..common.storage_catalog import catalog_for, observe_open_container

    catalog = catalog_for(client, state)
    single = False
    for position, other in ((first, second), (second, first)):
        if not harness_ops.open_container(client, position, timeout=5.0, attempts=3):
            continue
        try:
            screen = client.transport.dispatch("get_screen", {})
            data = screen.get("data", screen) if isinstance(screen, Mapping) else {}
            size = int(data.get("total_slots") or len(data.get("slots", []))) - 36
            if size == 54 and (single or chest_partner(client, position) != other):
                continue
            observe_open_container(client, position, screen, state=state, label="storehouse",
                                   purpose="general_storage")
        except (AttributeError, TypeError, ValueError):
            continue
        finally:
            harness_ops.close_container(client)
        # A joined pair is one container: one catalog row, so its room counts once.
        metadata = {"storehouse": True}
        if size == 54:
            metadata["paired_coordinates"] = [list(first), list(second)]
        catalog.register_container(position, dimension="minecraft:overworld", label="storehouse",
                                   purpose="general_storage", metadata=metadata)
        if size == 54:
            return size
        single = True
    return 27 if single else 0


def _place_pairs(client: Any, state: Any, origin: Position) -> Tuple[int, int, str]:
    """Place up to ``PAIRS_PER_PASS`` double chests: ``(pairs, slots, stop reason)``."""
    from ..common.chest_pairs import chest_partner

    record = _record(state)
    # A recorded pair whose chest is gone (broken, burnt) is placed again.
    record["pairs"] = [list(_at(origin, first)) for first, second, _ in CHEST_PAIRS
                       if list(_at(origin, first)) in record.get("pairs", [])
                       and chest_partner(client, _at(origin, first)) == _at(origin, second)]
    done = {tuple(p) for p in record["pairs"]}
    # A blocked or unjoined pair must not starve the remaining wall.
    start = int(_number(record, "pair_cursor")) % len(CHEST_PAIRS)
    order = CHEST_PAIRS[start:] + CHEST_PAIRS[:start]
    todo = [pair for pair in order if _at(origin, pair[0]) not in done]
    pairs = slots = 0
    for first_offset, second_offset, aisle in todo[:PAIRS_PER_PASS]:
        record["pair_cursor"] = (CHEST_PAIRS.index((first_offset, second_offset, aisle)) + 1) % len(CHEST_PAIRS)
        first, second = _at(origin, first_offset), _at(origin, second_offset)
        missing = sum(_block(client, cell) != CHEST for cell in (first, second))
        if missing and not _ensure_chests(client, state, missing):
            return pairs, slots, "no chests, and not enough planks at home to craft them"
        for cell in (first, second):
            stand = (origin[0] + aisle, cell[1], cell[2])
            if not _place_chest(client, cell, stand):
                return pairs, slots, f"could not place a chest at {cell}"
        opened = _register_pair(client, state, first, second)
        if opened != 54:
            return pairs, slots, f"could not verify 54 slots at {first}"
        record.setdefault("pairs", []).append(list(first))
        pairs, slots = pairs + 1, slots + opened
        print(f"STOREHOUSE: chests at {first}/{second} opened with {opened} slots")
    return pairs, slots, ""


def _progress(record: Mapping[str, Any]) -> int:
    return (int(_number(record, "shell_done")) + int(_number(record, "door"))
            + int(_number(record, "lit")) + 10 * len(record.get("pairs", [])))


def run_storehouse(client: Any, state: Any, house: Position, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """One bounded storehouse pass; the scheduler's result contract.

    ``before``/``after`` count shell cells done (laid, or dug out), the door,
    torches and ten per double chest. A pass that achieves nothing backs off
    for an hour; no site in view backs off for a day.
    """
    from ..common.navigation import goto

    record = _record(state)
    current = time.time() if now is None else float(now)
    before = _progress(record)
    hx, hy, hz = house

    def finish(ok: bool, detail: str, retry: float = FAIL_RETRY_SECONDS):
        after = _progress(record)
        record["site_rule"] = SITE_RULE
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
        site = _choose_site(client, state, house)
        if site is None:
            return finish(False, f"no dry, clear 7x9 site near home within {MAX_CUT} dug or "
                                 f"{MAX_FILL} filled of level", NO_SITE_RETRY_SECONDS)
        origin, footing = site
        record.update(origin=list(origin), footing=[list(c) for c in footing], started_at=current, done=False)
        fill = sum(origin[1] - c[2] for c in footing)
        print(f"STOREHOUSE: site chosen at {origin} ({len(footing)} column(s) to found, {fill} block(s) of fill)")
    plan = shell_plan(origin, record.get("footing") or ())
    blocks = {cell: _block(client, cell) for cell, _ in plan}
    if any(not block or block == "minecraft:void_air" for block in blocks.values()):
        return finish(False, "could not verify all storehouse cells")
    missing = [(cell, role) for cell, role in plan if not _matches(blocks[cell], role)]
    record["shell_done"] = len(plan) - len(missing)
    before = _progress(record)  # ground already level counts as found, not built
    record["done"] = False
    from ..common.build_safety import has_build_survival_margin
    from ..common.house_clearing import STONE_SHELL_BLOCKS

    if not has_build_survival_margin(client):
        return finish(False, "health or hunger below the construction margin")
    # A missing cap directly above a solid perimeter wall leaves no hole
    # into the room. Recheck the entire enclosure before each furnishing pass.
    trim = {_at(origin, (dx, HEIGHT, dz)) for dx, dz in _ring()}
    trim_only = (missing and all(cell in trim for cell, _ in missing)
                 and all(blocks[cell] in STONE_SHELL_BLOCKS for cell, role in plan
                         if role == "wall" or role == "roof" and cell not in trim)
                 and all("water" not in block for block in blocks.values()))
    if missing and not (trim_only and record.get("furnish_first")):
        placed, reason = _build_shell(client, state, missing, shell_tops(origin))
        if not placed and all(role == "roof" for _, role in missing):
            record["roof_retries"] = int(_number(record, "roof_retries")) + 1
            record["furnish_first"] = bool(trim_only and len(record.get("pairs", [])) < len(CHEST_PAIRS))
        else:
            record["roof_retries"] = 0
            record["furnish_first"] = False
        record["shell_done"] = len(plan) - len(missing) + placed
        detail = f"shell {record['shell_done']}/{len(plan)} ({placed} laid or dug this pass)"
        return finish(placed > 0, detail + (f"; {reason}" if reason else ""))
    # Each successful stage earns another furnishing pass. If supplies or
    # access run out, let the roof job try a different approach next time.
    record["furnish_first"] = False
    door = _at(origin, (DOOR_DX, 1, 0))
    from ..common.base import _ALL_DOORS, _house_door_aligned

    if not _house_door_aligned(client, *door):
        record.update(door=0, done=False)
        before = _progress(record)
        for cell in (door, _at(origin, (DOOR_DX, 2, 0))):
            if blocks[cell] not in _ALL_DOORS and blocks[cell] not in ("minecraft:air", "minecraft:cave_air"):
                return finish(False, f"occupied doorway at {cell}")
        ok, detail = _place_door(client, state, origin)
        ok = ok and _house_door_aligned(client, *door)
        record["furnish_first"] = bool(ok and missing)
        record["door"] = int(ok)
        return finish(ok, ("placed " if ok else "could not place ") + detail)
    record["door"] = 1
    lit_before = sum("torch" in _block(client, _at(origin, t)) for t in TORCHES)
    if lit_before < len(TORCHES):
        record.update(lit=lit_before, done=False)
        before = _progress(record)
        placed, reason = _light(client, origin)
        record["furnish_first"] = bool(placed and missing)
        record["lit"] = lit_before + placed
        return finish(placed > 0 and not reason, f"lit {record['lit']}/{len(TORCHES)}" + (f"; {reason}" if reason else ""))
    record["lit"] = len(TORCHES)
    before = _progress(record)
    pairs, slots, reason = _place_pairs(client, state, origin)
    record["furnish_first"] = bool(pairs and missing)
    if len(record.get("pairs", [])) >= len(CHEST_PAIRS):
        record.update(done=not missing, checked_at=current, furnish_first=False)
    detail = f"{len(record.get('pairs', []))}/{len(CHEST_PAIRS)} double chests ({slots} slots added this pass)"
    if missing:
        detail += f"; {len(missing)} roof caps pending"
    if record.get("done") and not pairs:
        detail = "storehouse complete: shell, door, light and every double chest verified"
    return finish(pairs > 0, detail + (f"; {reason}" if reason else ""))


__all__ = [
    "CHEST_PAIRS", "FREE_SLOT_FLOOR", "LENGTH", "MAX_CUT", "MAX_FILL", "START_STONE", "WIDTH", "find_site",
    "home_free_slots", "origin_of", "run_storehouse", "shell_plan", "storehouse_due",
    "storehouse_wanted",
]
