"""Build a fenced animal pen at home: a level 7x7 yard with a fence gate.

Breeding wild animals failed for months on A1 (2026-09-27..11-26): herds
wander, and the nearest pigs were often 50-60 m from home. A pen keeps a
breeding pair where the bot lives. This module builds it and inspects it
before each tending pass. Tending covers stocking and breeding
(``pen_herd``: lead animals in, breed them), and no hunt kills an animal
inside it (``common.pen_guard``).

Layout, ``SIZE`` by ``SIZE``: a floor at y (natural ground counts), a ring of
fence posts at y+1 and an oak (or other wood) fence gate in the north side at
x+``GATE_DX``, hung from outside so it opens north-south. Fences stand 1.5
blocks high, which no pig, cow, sheep or zombie can jump.

The site comes from one ``get_view`` at home. It keeps clear of the house,
its door, the storehouse, the bed, farm plots and the mine entrance, and
stays inside the base wall when one is recorded. It is levelled by cut and
fill. Ground just outside the ring is cut down to the floor as well: a mob
standing one block higher would step straight over a fence. Rock and old
cobblestone paving are dug like earth; trees and placed blocks are not.

Fill and floor are plain cobblestone (or dirt the cut dug up), fetched from
home: they lie under the pen where nothing needs protecting. Polished stone,
which only the base wall and buildings can use, is kept for them. Live A1
2026-12-13: the first pen pass stopped at 44/92 cells with no polished stone
at home and 772 cobblestone in its chests.

Work is bounded and resumable: one pass lays up to ``BATCH`` cells.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# Rock dug like earth, and fill blocks in using order: shared with every blueprint.
from .blueprint import DIGGABLE_ROCK, carried_fill as _carried_fill, fetch_fill

Position = Tuple[int, int, int]
Column = Tuple[int, int]
Rect = Tuple[int, int, int, int]

KEY = "animal_pen"
SIZE = 7
GATE_DX = 3
#: Cut and fill: blocks dug below the highest ground, and filled above the lowest.
MAX_CUT = 2
MAX_FILL = 2
MAX_EARTHWORK = 60
MAX_RISE = 4
#: The pen stays within this distance of home, and this far from base features.
MAX_FROM_HOME = 24.0
FEATURE_CLEARANCE = 3
HOUSE_CLEARANCE = 3
DOOR_APPROACH = 5
#: Keep this far inside the base wall's ring, so routes round the pen stay open.
WALL_CLEARANCE = 2
VIEW_RADIUS = 24
BATCH = 24
#: Below the storehouse (105) and house repair (110), above nothing urgent.
SCORE = 100
FENCES_NEEDED = 4 * (SIZE - 1) - 1
FAIL_RETRY_SECONDS = 3600.0
NO_SITE_RETRY_SECONDS = 86400.0
#: Bumped when the site search changes: a no-site back-off from an older search is retried.
SITE_RULE = 2
REPAIR_RETRY_SECONDS = 300.0
STICK = "minecraft:stick"


def _custom(state: Any) -> dict:
    custom = getattr(state, "custom_data", None)
    return custom if isinstance(custom, dict) else {}


def _record(state: Any) -> dict:
    custom = _custom(state)
    record = custom.get(KEY)
    if not isinstance(record, dict):
        record = {}
        custom[KEY] = record
    return record


def _xyz(value: Any) -> Optional[Position]:
    try:
        return (int(value[0]), int(value[1]), int(value[2])) if value is not None and len(value) == 3 else None
    except (TypeError, ValueError):
        return None


def origin_of(state: Any) -> Optional[Position]:
    record = _custom(state).get(KEY)
    return _xyz(record.get("origin")) if isinstance(record, Mapping) else None


def pen_bounds(state: Any) -> Optional[Rect]:
    """``(x0, z0, x1, z1)`` of the pen's ring, inclusive, once a site is chosen."""
    origin = origin_of(state)
    return None if origin is None else (origin[0], origin[2], origin[0] + SIZE - 1, origin[2] + SIZE - 1)


# --- geometry -------------------------------------------------------------------

def ring() -> List[Column]:
    """The fence ring's (dx, dz) cells in order around the yard."""
    w = SIZE - 1
    return ([(dx, 0) for dx in range(w)] + [(w, dz) for dz in range(w)]
            + [(dx, w) for dx in range(w, 0, -1)] + [(0, dz) for dz in range(w, 0, -1)])


def gate_cell(origin: Position) -> Position:
    return (origin[0] + GATE_DX, origin[1] + 1, origin[2])


def pen_plan(origin: Position, low: Iterable[Sequence[int]] = (),
             high: Iterable[Sequence[int]] = ()) -> List[Tuple[Position, str]]:
    """Cut top down, fill bottom up, floor, then the fence ring; the gate is hung last.

    ``high`` and ``low`` list ``(x, z, ground y)`` for columns above and
    below the floor.
    """
    x, y, z = origin
    cells = [((hx, cy, hz), "dig") for hx, hz, ground in (tuple(map(int, c)) for c in high)
             for cy in range(ground, y, -1)]
    cells += [((lx, cy, lz), "fill") for lx, lz, ground in (tuple(map(int, c)) for c in low)
              for cy in range(ground + 1, y + 1)]
    filled = {cell for cell, _role in cells}
    cells += [((x + dx, y, z + dz), "floor") for dx in range(SIZE) for dz in range(SIZE)
              if (x + dx, y, z + dz) not in filled]  # a filled column's top is its floor
    gate = gate_cell(origin)
    cells += [((x + dx, y + 1, z + dz), "fence") for dx, dz in ring() if (x + dx, y + 1, z + dz) != gate]
    return cells


def fence_tops(origin: Position) -> set:
    """Fence cells: a player cannot stand on them."""
    x, y, z = origin
    return {(x + dx, y + 1, z + dz) for dx, dz in ring()}


def _rect_gap(rect: Rect, x0: int, z0: int, x1: int, z1: int) -> float:
    from .storehouse import _rect_gap as gap

    return gap(rect, x0, z0, x1, z1)


def _level(columns, margin, approach, ground, hard, anchor_y) -> Optional[Tuple[int, int]]:
    """The cheapest floor level: ``(earthwork, y)``, or None.

    Earthwork counts the yard's cut and fill plus the margin cut down to it.
    """
    heights = [ground[c] for c in columns]
    best = None
    for y0 in range(max(heights) - MAX_CUT, min(heights) + MAX_FILL + 1):
        if abs(y0 + 1 - anchor_y) > MAX_RISE:
            continue
        if any(ground[c] > y0 + MAX_CUT for c in margin):
            continue
        outside, beyond = approach
        if ground[outside] < y0 - 1 or not y0 - 1 <= ground[beyond] <= y0 + 1:
            continue  # the walk up to the gate is at most one step
        if any(y0 < y <= y0 + 3 for c in columns for y in hard.get(c, ())) or any(
                y0 < y <= y0 + 1 for c in margin for y in hard.get(c, ())):
            continue  # trees and placed blocks are not dug; a mob could step off one
        earthwork = sum(abs(h - y0) for h in heights) + sum(max(0, ground[c] - y0) for c in margin)
        if earthwork <= MAX_EARTHWORK and (best is None or earthwork < best[0]):
            best = (earthwork, y0)
    return best


def find_pen_site(voxels: Iterable[Mapping[str, Any]], center: Position, *, anchor: Position,
                  keep_out: Sequence[Rect] = (), keep_clear: Sequence[Position] = (),
                  inside: Optional[Rect] = None):
    """The best pen site in one view: ``(origin, low, high)``, or None.

    ``keep_out`` rectangles (house with its door approach, storehouse) and
    ``keep_clear`` points stay at least ``FEATURE_CLEARANCE`` away; with
    ``inside`` (the base wall's ring) the pen keeps ``WALL_CLEARANCE`` inside it.
    """
    from ..common.site_selection import _NATURAL_GROUND
    from .storehouse import _soft, _voxel_map

    ground: Dict[Column, int] = {}
    wet: Dict[Column, int] = {}
    hard: Dict[Column, List[int]] = {}
    for (x, y, z), block in _voxel_map(voxels).items():
        if block in _NATURAL_GROUND or block in DIGGABLE_ROCK:
            ground[(x, z)] = max(y, ground.get((x, z), -64))
        elif "water" in block or "lava" in block:
            wet[(x, z)] = max(y, wet.get((x, z), -64))
        elif not _soft(block):
            hard.setdefault((x, z), []).append(y)
    cx, _cy, cz = center
    candidates = []
    for ox in range(cx - VIEW_RADIUS + 1, cx + VIEW_RADIUS - SIZE):
        for oz in range(cz - VIEW_RADIUS + 3, cz + VIEW_RADIUS - SIZE):
            rect = (ox, oz, ox + SIZE - 1, oz + SIZE - 1)
            mid = (ox + (SIZE - 1) / 2, oz + (SIZE - 1) / 2)
            if math.hypot(mid[0] - anchor[0], mid[1] - anchor[2]) > MAX_FROM_HOME:
                continue
            if inside is not None and not (inside[0] + WALL_CLEARANCE < rect[0] and rect[2] < inside[2] - WALL_CLEARANCE
                                           and inside[1] + WALL_CLEARANCE < rect[1] and rect[3] < inside[3] - WALL_CLEARANCE):
                continue
            if any(_rect_gap(other, *rect) < FEATURE_CLEARANCE for other in keep_out) or any(
                    _rect_gap(rect, p[0], p[2], p[0], p[2]) < FEATURE_CLEARANCE for p in keep_clear):
                continue
            columns = [(ox + dx, oz + dz) for dx in range(SIZE) for dz in range(SIZE)]
            margin = _margin(ox, oz)
            approach = [(ox + GATE_DX, oz - 1), (ox + GATE_DX, oz - 2)]
            if any(c not in ground or wet.get(c, -64) >= ground[c] for c in columns + margin + approach):
                continue
            if any(y in (ground[c] + 1, ground[c] + 2) for c in approach for y in hard.get(c, ())):
                continue  # head room to walk up to the gate
            level = _level(columns, margin, approach, ground, hard, anchor[1])
            if level is None:
                continue
            candidates.append((level[0], math.hypot(mid[0] - anchor[0], mid[1] - anchor[2]), ox, level[1], oz))
    if not candidates:
        return None
    _work, _distance, ox, y0, oz = min(candidates)
    yard = [(ox + dx, oz + dz) for dx in range(SIZE) for dz in range(SIZE)]
    low = tuple((x, z, ground[(x, z)]) for x, z in yard if ground[(x, z)] < y0)
    high = tuple((x, z, ground[(x, z)]) for x, z in yard + _margin(ox, oz) if ground[(x, z)] > y0)
    return (ox, y0, oz), low, high


def _margin(ox: int, oz: int) -> List[Column]:
    """The columns just outside the fence ring, corners included."""
    return ([(x, oz - 1) for x in range(ox - 1, ox + SIZE + 1)]
            + [(x, oz + SIZE) for x in range(ox - 1, ox + SIZE + 1)]
            + [(ox - 1, z) for z in range(oz, oz + SIZE)] + [(ox + SIZE, z) for z in range(oz, oz + SIZE)])


def _matches(block: str, role: str) -> bool:
    from ..common import harness_ops
    from .storehouse import _soft

    if role == "dig":
        return _soft(block)
    if role in ("floor", "fill"):
        return harness_ops._is_solid_support_block(block) and not any(
            token in block for token in ("leaves", "_log", "torch"))
    # A full block is only one high, which a pig jumps; fences and walls are 1.5.
    return block.endswith("_fence") or block.endswith("_fence_gate") or block.endswith("_wall")


# --- choosing a pass ------------------------------------------------------------

def _number(record: Mapping[str, Any], key: str) -> float:
    try:
        return float(record.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def pen_due(state: Any, *, now: Optional[float] = None) -> bool:
    """A pass is due once any back-off or re-check is up."""
    record = _custom(state).get(KEY, {})
    record = record if isinstance(record, Mapping) else {}
    if record.get("origin") is None and record.get("site_rule") != SITE_RULE:
        return True  # no site yet, and the last search used an older rule
    return (time.time() if now is None else float(now)) >= _number(record, "next_check")


def select_pen_opportunity(state: Any, signals: Any, cooldown_ready: bool):
    """Offered in the overworld with no hostiles near and a margin of health and food."""
    from .house_upkeep import _house_origin
    from .local_opportunity import LocalOpportunity, OpportunityKind

    origin = _house_origin(state)
    if (not cooldown_ready or origin is None or not getattr(signals, "safe_for_local_work", False)
            or not pen_due(state)):
        return None
    record = _custom(state).get(KEY, {})
    reason = ("tend the animal pen" if isinstance(record, Mapping) and record.get("finished")
              else "build a fenced animal pen at home")
    return LocalOpportunity(OpportunityKind.ANIMAL_PEN, SCORE, reason, location=origin)


# --- building -------------------------------------------------------------------

def _keep_out(state: Any, house: Position) -> List[Rect]:
    from .storehouse import LENGTH, WIDTH, origin_of as storehouse_origin

    hx, _hy, hz = house
    rects = [(hx - HOUSE_CLEARANCE, hz - DOOR_APPROACH, hx + 6 + HOUSE_CLEARANCE, hz + 6 + HOUSE_CLEARANCE)]
    store = storehouse_origin(state)
    if store is not None:
        sx, _sy, sz = store
        rects.append((sx - 1, sz - DOOR_APPROACH, sx + WIDTH, sz + LENGTH))
    return rects


def _choose_site(client: Any, state: Any, house: Position):
    from ..common.food_supply import _base_anchor
    from . import base_wall
    from .base_lighting import base_points
    from .storehouse import _standing, _view

    anchor = _base_anchor(state) or house
    center = _standing(client)
    if center is None:
        return None
    wall = _custom(state).get(base_wall.KEY, {})
    ring = wall.get("ring") if isinstance(wall, Mapping) else None
    try:  # only a wall that is being built: the pen must not sit on its line
        inside = tuple(int(v) for v in ring) if ring is not None and len(ring) == 4 else None
    except (TypeError, ValueError):
        inside = None
    return find_pen_site(_view(client, VIEW_RADIUS), center, anchor=anchor, keep_out=_keep_out(state, house),
                         keep_clear=base_points(state), inside=inside)


def _carried(client: Any, item: str) -> int:
    from ..common.inventory import count_item

    try:
        return max(0, int(count_item(client, item) or 0))
    except Exception:
        return 0


def _carried_fences(client: Any) -> List[Tuple[int, str]]:
    from ..common.inventory import get_inventory

    try:
        counts = get_inventory(client)
    except Exception:
        return []
    return sorted(((int(n), item) for item, n in counts.items()
                   if item.endswith("_fence") and "nether" not in item and int(n) > 0), reverse=True)


def _plenty_planks(client: Any) -> Tuple[int, str]:
    from ..common.base import _ALL_PLANKS

    return max((_carried(client, item), item) for item in _ALL_PLANKS)


def _ensure_sticks(client: Any, wanted: int) -> None:
    from ..common.inventory import craft

    if _carried(client, STICK) < wanted:
        craft(client, STICK, wanted - _carried(client, STICK))


def _ensure_fences(client: Any, state: Any, wanted: int) -> int:
    """Carry ``wanted`` wooden fences, crafting them from planks at home."""
    from ..common.inventory import craft
    from .storehouse import _withdraw_planks

    have = sum(n for n, _item in _carried_fences(client))
    if have >= wanted:
        return have
    crafts = math.ceil((wanted - have) / 3)
    _withdraw_planks(client, state, 4 * crafts + crafts + 2)  # fence planks, sticks, a spare
    plenty, planks = _plenty_planks(client)
    if plenty < 4 * crafts:
        return have
    _ensure_sticks(client, 2 * crafts)
    wood = planks.split(":")[-1].replace("_planks", "")
    craft(client, f"minecraft:{wood}_fence", wanted - have)
    return sum(n for n, _item in _carried_fences(client))


def _gate_item(client: Any, state: Any) -> Optional[str]:
    from ..common.inventory import craft, get_inventory
    from .storehouse import _withdraw_planks

    def carried_gate():
        try:
            return next((item for item, n in get_inventory(client).items()
                         if item.endswith("_fence_gate") and "nether" not in item and int(n) > 0), None)
        except Exception:
            return None

    if (gate := carried_gate()) is None:
        _withdraw_planks(client, state, 6)
        plenty, planks = _plenty_planks(client)
        if plenty >= 4:
            _ensure_sticks(client, 4)
            craft(client, f"minecraft:{planks.split(':')[-1].replace('_planks', '')}_fence_gate", 1)
        gate = carried_gate()
    return gate


def _gate_hung(client: Any, cell: Position) -> bool:
    try:
        block = client.transport.dispatch("get_block", {"x": cell[0], "y": cell[1], "z": cell[2]})
    except Exception:
        return False
    block = block.get("data", block) if isinstance(block, Mapping) else {}
    if not str(block.get("id", "")).endswith("_fence_gate"):
        return False
    facing = str((block.get("state") or {}).get("facing", "")).lower()
    return not facing or facing in ("north", "south")


def _hang_gate(client: Any, state: Any, origin: Position) -> Tuple[bool, str]:
    """Hang the gate from the north, facing south so it opens north-south."""
    from ..common import harness_ops
    from ..common.house_clearing import break_house_block
    from ..common.inventory import select_item
    from .storehouse import _block, _soft

    cell = gate_cell(origin)
    if _gate_hung(client, cell):
        return True, "gate already hung"
    gate = _gate_item(client, state)
    if gate is None:
        return False, "no fence gate, and no planks at home to craft one"
    if not harness_ops.move_near(client, cell[0], cell[1], cell[2] - 2, timeout=20.0):
        return False, f"could not reach the north side of the gate at {cell}"
    client.transport.dispatch("cancel", {})
    current = _block(client, cell)
    if not _soft(current):  # a gate facing east-west, a fence post, or rubble
        break_house_block(client, *cell, current)
    if not select_item(client, gate, allow_swap=True):
        return False, f"could not hold {gate}"
    client.transport.dispatch("look", {"yaw": 0.0, "pitch": 35.0})  # yaw 0 faces south
    client.transport.dispatch("place_block", {"x": cell[0], "y": cell[1], "z": cell[2], "block": gate})
    for _ in range(30):
        if _gate_hung(client, cell):
            return True, f"gate hung at {cell}"
        time.sleep(0.1)
    return False, f"the gate at {cell} did not hang facing north-south"


def _survey(client: Any, plan: List[Tuple[Position, str]]) -> Tuple[List[Tuple[Position, str]], int, str]:
    """``(missing cells, cells already right, unreadable reason)``."""
    from .storehouse import _block

    missing, done = [], 0
    for cell, role in plan:
        block = _block(client, cell)
        if not block or block == "minecraft:void_air":
            return missing, done, f"unverified pen cell at {cell}"
        if _matches(block, role):
            done += 1
        else:
            missing.append((cell, role))
    return missing, done, ""


def _fetch_fill(client: Any, state: Any, wanted: int) -> None:
    fetch_fill(client, state, wanted, "ANIMAL PEN")


def _lay(client: Any, state: Any, batch: List[Tuple[Position, str]], keep_off, *, repair=False) -> Tuple[int, str]:
    """Dig, fill and fence up to one batch; ``(done, stop reason)``."""
    from ..common import base
    from ..common.build_safety import has_build_survival_margin
    from ..common.house_clearing import break_house_block
    from .storehouse import _block, _get_in_reach, _soft, _unsafe_stop

    fill_cells = sum(role in ("fill", "floor") for _cell, role in batch)
    if fill_cells:
        _fetch_fill(client, state, fill_cells)
    fences = sum(role == "fence" for _cell, role in batch)
    wall = "minecraft:cobbled_deepslate_wall"
    use_wall = False
    if fences and _ensure_fences(client, state, fences) <= 0:
        # Walls do not reliably join wooden fence panels. Use one only
        # between two existing walls, never as a gap in a wooden run.
        if repair:
            for (x, y, z), role in batch:
                if role == "fence" and sum(_block(client, (x + dx, y, z + dz)).endswith("_wall")
                                           for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))) < 2:
                    return 0, "no matching wooden fence available"
        if repair and not _carried(client, wall) and _carried(client, "minecraft:cobbled_deepslate") >= 6:
            from ..common.inventory import craft
            craft(client, wall, fences)
        use_wall = repair and _carried(client, wall) > 0
        if not use_wall:
            return 0, "no fences, and too few planks at home to craft them"
    done = 0
    client.transport.dispatch("chat", {"message": "#set allowBreak false"})
    try:
        for index, (cell, role) in enumerate(batch):
            if not has_build_survival_margin(client):
                return done, "health or hunger fell below the construction margin"
            if role == "fence":
                carried = _carried_fences(client)
                material = carried[0][1] if carried else (wall if use_wall and _carried(client, wall) else None)
            elif role != "dig":
                material = next(iter(_carried_fill(client)), None)
            else:
                material = ""
            if material is None:
                return done, "out of fences" if role == "fence" else "out of cobblestone"
            if not _get_in_reach(client, cell, [c for c, _r in batch[index + 1:]], keep_off):
                stop = "a defensive stop" if _unsafe_stop(client) else "no stand within reach"
                return done, f"{stop} at {cell}"
            current = _block(client, cell)
            if not current or current == "minecraft:void_air":
                return done, f"unverified pen cell at {cell}"
            if _matches(current, role):
                continue
            if repair and current not in {"minecraft:air", "minecraft:cave_air"}:
                return done, f"pen boundary changed at {cell}"
            if role == "dig" or not (_soft(current) or "water" in current):
                break_house_block(client, *cell, current)
                cleared = _block(client, cell)
                if role == "dig":
                    if not cleared or not _matches(cleared, "dig"):
                        return done, f"could not dig out {current.split(':')[-1]} at {cell}"
                    done += 1
                    continue
            if not base.robust_place(client, *cell, material) or not _matches(_block(client, cell), role):
                return done, f"could not place {material.split(':')[-1]} at {cell}"
            done += 1
    finally:
        client.transport.dispatch("cancel", {})
        client.transport.dispatch("chat", {"message": "#set allowBreak true"})
    return done, ""


def guard_pen(client: Any, state: Any) -> None:
    """Tell the hunts where the pen is, so they leave its animals alone."""
    from ..common import pen_guard

    pen_guard.remember(client, origin_of(state), SIZE)


def _repair_stock(client, state, wanted):
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    from .pack_upkeep import WOODS

    anchor = _base_anchor(state)
    if _carried_fences(client) or anchor is None:
        return
    # A pack tidy banks every wood's fences; a wood with none at home costs only a catalog lookup.
    for wood in WOODS:
        have = sum(n for n, _item in _carried_fences(client))
        if have >= wanted:
            break
        withdraw_from_home_containers(client, state, f"minecraft:{wood}_fence", wanted - have,
                                      origin=anchor, radius=HOME_RADIUS, max_vertical=HOME_VERTICAL,
                                      recovery=True)


def _tend(client: Any, state: Any, record: dict, origin: Position, current: float) -> Tuple[bool, str, int, int]:
    from . import pen_herd

    progress, detail, before, after = pen_herd.tend_pen(client, state, origin, SIZE, gate_cell(origin), record, current)
    delay = pen_herd.TEND_SOON if progress else pen_herd.TEND_IDLE
    if progress and record.get("herd", {}).get("last_action") == "breed":
        delay = pen_herd.BREED_COOLDOWN
    record["next_check"] = current + delay
    print(f"ANIMAL PEN: {detail}")
    return progress, detail, before, after


def _register(state: Any, origin: Position) -> None:
    structures = _custom(state).setdefault("structures", {})
    if isinstance(structures, dict):
        structures["animal_pen"] = {"origin": list(origin), "gate": list(gate_cell(origin)), "size": SIZE}


def run_animal_pen(client: Any, state: Any, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """One bounded pass: choose a site, then earthwork and fences, then the gate."""
    from ..common.navigation import goto
    from .house_upkeep import _house_origin

    current = time.time() if now is None else float(now)
    record = _record(state)
    house = _house_origin(state)
    if house is None:
        return False, "no persisted house origin", 0, 0
    origin = origin_of(state)
    if origin is None:
        from ..common.food_supply import _base_anchor

        # Look from the anchor: the view is a cube around the player, and every
        # site must lie within MAX_FROM_HOME of the anchor. Live A1 2026-12-13:
        # looking from north of the house missed the only site, south of it.
        anchor = _base_anchor(state) or house
        goto(client, *anchor, timeout=60, tolerance=2.0)
        site = _choose_site(client, state, house)
        record["site_rule"] = SITE_RULE
        if site is None:
            record["next_check"] = current + NO_SITE_RETRY_SECONDS
            detail = f"no level {SIZE}x{SIZE} site within {MAX_FROM_HOME:.0f} m of home"
            print(f"ANIMAL PEN: {detail}")
            return False, detail, 0, 0
        origin, low, high = site
        record.update(origin=list(origin), low=[list(c) for c in low], high=[list(c) for c in high],
                      finished=False, started_at=current)
        print(f"ANIMAL PEN: site chosen at {origin} ({len(high)} column(s) to cut, {len(low)} to fill)")
    structures = _custom(state).get("structures")
    registered = structures.get(KEY) if isinstance(structures, dict) else None
    if record.get("finished") or (isinstance(registered, dict) and _xyz(registered.get("origin")) == origin):
        from .pen_herd import set_gate

        # Persist a short retry even if an interrupted repair never gets
        # as far as the tending step. Do not replay the initial earthwork.
        record["next_check"] = current + REPAIR_RETRY_SECONDS

        gate = gate_cell(origin)
        # Approach before surveying: bridge block reads need loaded terrain.
        goto(client, gate[0], gate[1], gate[2] - 1, timeout=60, tolerance=1.0)
        if not _gate_hung(client, gate) or not set_gate(client, gate, False):
            return False, "could not close the gate before surveying", 0, 0
        # A cached finished flag does not prove the fence still holds stock.
        # Repair only missing panels. Never dig through a later structure.
        panels = [(cell, role) for cell, role in pen_plan(origin) if role == "fence"]
        missing, intact, error = _survey(client, panels)
        if error:
            return False, error, intact, intact
        if missing:
            from .storehouse import _block
            if any(_block(client, cell) not in {"minecraft:air", "minecraft:cave_air"} for cell, _ in missing):
                return False, "unexpected block on the pen boundary", intact, intact
            _repair_stock(client, state, min(BATCH, len(missing)))
            placed, stop = _lay(client, state, missing[:BATCH], fence_tops(origin), repair=True)
            if stop or placed != len(missing):
                return placed > 0, f"pen repairs: {placed} panels; {stop}", intact, intact + placed
        if not set_gate(client, gate, False):
            return False, "gate unverified after inspection", intact, intact
        record.update(finished=True, inspected_at=current)
        _register(state, origin)
        return _tend(client, state, record, origin, current)
    plan = pen_plan(origin, record.get("low", ()), record.get("high", ()))
    goto(client, origin[0] + GATE_DX, origin[1] + 1, origin[2] - 2, timeout=60, tolerance=4.0)
    missing, before, unreadable = _survey(client, plan)
    if unreadable:
        record["next_check"] = current + FAIL_RETRY_SECONDS
        return False, unreadable, before, before
    total = len(plan) + 1
    gate = gate_cell(origin)
    before += int(_gate_hung(client, gate))
    placed, stop = (_lay(client, state, missing[:BATCH], fence_tops(origin)) if missing else (0, ""))
    laid = not stop and len(missing) <= BATCH  # every earthwork and fence cell is in place
    gate_ok, gate_detail = _hang_gate(client, state, origin) if laid else (False, "")
    hung = int(gate_ok and gate_detail != "gate already hung")
    after = before + placed + hung
    finished = laid and gate_ok
    record.update(finished=finished, last_run=current, built=after,
                  next_check=current + (0.0 if finished or placed else FAIL_RETRY_SECONDS))
    if finished:
        record["inspected_at"] = current  # tended from the next pass on
        _register(state, origin)
    detail = (f"animal pen at {origin}: {after}/{total} cells"
              + (f"; {gate_detail}" if gate_detail else "") + (f"; stopped: {stop}" if stop else ""))
    print(f"ANIMAL PEN: {detail}")
    return after > before, detail, before, after

__all__ = ["find_pen_site", "guard_pen", "pen_plan", "run_animal_pen", "select_pen_opportunity"]
