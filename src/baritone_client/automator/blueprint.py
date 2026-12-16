"""Build a small structure at home from a blueprint.

The house, wall, storehouse and pen were each a hand-written builder, and
each took several live repair rounds. A ``Blueprint`` lists what goes where
on a level footprint; this module does everything else the same way every
time:

* **site** -- one ``get_view`` from the home anchor finds a footprint within
  ``MAX_FROM_HOME`` that keeps clear of the house, storehouse, pen and base
  features, stays inside the base wall, has a walkable approach on its north
  side and can be levelled by cut and fill;
* **plan** -- dig the ground above the floor top down, fill below it bottom
  up, lay the floor, then place the blueprint's blocks;
* **build** -- bounded, resumable passes of ``BATCH`` cells, each cell read
  back after it is placed, with block breaking off so Baritone never digs
  into the work.

Fill and floor are cobblestone from home storage, then dirt the cut dug up.
A blueprint supplies its own blocks through ``supply``. Orientation is not
controlled: blueprints use only blocks that work facing any way.
"""

from __future__ import annotations

from collections import Counter
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

Position = Tuple[int, int, int]
Column = Tuple[int, int]
Rect = Tuple[int, int, int, int]
Cell = Tuple[Position, str, str]

MAX_CUT = 2
MAX_FILL = 2
MAX_EARTHWORK = 40
MAX_RISE = 4
MAX_FROM_HOME = 24.0
VIEW_RADIUS = 24
FEATURE_CLEARANCE = 3
#: Keep this far from the pen's fence, so its gate stays easy to walk to.
PEN_CLEARANCE = 3
WALL_CLEARANCE = 2
BATCH = 24
FAIL_RETRY_SECONDS = 3600.0
NO_SITE_RETRY_SECONDS = 86400.0

#: Rock the earthwork digs like earth (old cobblestone paths and pillars included).
DIGGABLE_ROCK = frozenset({
    "minecraft:andesite", "minecraft:granite", "minecraft:diorite", "minecraft:tuff",
    "minecraft:calcite", "minecraft:cobblestone", "minecraft:mossy_cobblestone",
    "minecraft:cobbled_deepslate",
})
#: Growing crops count as dug: nothing to clear above a planted bed.
CROPS = frozenset({"minecraft:wheat", "minecraft:carrots", "minecraft:potatoes", "minecraft:beetroots"})
#: Fill and floor blocks, in using order: cobblestone from home, then dug dirt.
FILL_BLOCKS = ("minecraft:cobblestone", "minecraft:dirt")


@dataclass(frozen=True)
class Blueprint:
    """A structure on a ``width`` (x) by ``depth`` (z) floor.

    ``blocks`` are ``(dx, dy, dz, block)`` from the floor's north-west
    corner, ``dy`` 1 standing on the floor. Every footprint column needs
    ``height`` blocks of head room above the floor. The approach is the
    column ``approach_dx`` just north of the footprint, and the one beyond.
    ``supply(client, state, block, wanted)`` makes the blocks carried and
    returns how many are. A block at ``dy`` 0 replaces the floor there.
    ``accepts`` lists, per block, what already standing counts as built
    (grass for a soil cell, say). ``max_earthwork`` caps the cut and fill,
    ``max_cut`` how deep a column may be dug, and
    ``max_rise`` how far the floor may sit above or below home.
    ``view_radius`` is how far round home the ground is read (32 at most),
    and ``max_from_home`` how far the footprint's middle may be from home.
    ``clear`` empties every cell above the floor, plants included, up to
    ``height``. ``owner`` names the job a site is prepared for: that job
    does not keep out of it. ``avoid(state)`` lists more rectangles to keep
    clear of.
    """

    key: str
    name: str
    width: int
    depth: int
    height: int
    approach_dx: int
    blocks: Tuple[Tuple[int, int, int, str], ...]
    supply: Callable[[Any, Any, str, int], int]
    accepts: Mapping[str, frozenset] = field(default_factory=dict)
    max_earthwork: int = MAX_EARTHWORK
    max_cut: int = MAX_CUT
    max_rise: int = MAX_RISE
    view_radius: int = VIEW_RADIUS
    max_from_home: float = MAX_FROM_HOME
    clear: bool = False
    owner: str = ""
    avoid: Optional[Callable[[Any], Iterable[Rect]]] = None


# --- record ---------------------------------------------------------------------

def _custom(state: Any) -> dict:
    custom = getattr(state, "custom_data", None)
    return custom if isinstance(custom, dict) else {}


def record_of(state: Any, key: str) -> dict:
    custom = _custom(state)
    record = custom.get(key)
    if not isinstance(record, dict):
        record = {}
        custom[key] = record
    return record


def _xyz(value: Any) -> Optional[Position]:
    try:
        return (int(value[0]), int(value[1]), int(value[2])) if value is not None and len(value) == 3 else None
    except (TypeError, ValueError):
        return None


def origin_of(state: Any, key: str) -> Optional[Position]:
    record = _custom(state).get(key)
    return _xyz(record.get("origin")) if isinstance(record, Mapping) else None


def _number(record: Mapping[str, Any], key: str) -> float:
    try:
        return float(record.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def due(state: Any, key: str, *, now: Optional[float] = None) -> bool:
    record = _custom(state).get(key, {})
    record = record if isinstance(record, Mapping) else {}
    return (time.time() if now is None else float(now)) >= _number(record, "next_check")


def cells_of(blueprint: Blueprint, origin: Position, block: Optional[str] = None) -> List[Position]:
    """Where ``blueprint``'s blocks (or only ``block``) stand for this origin."""
    x, y, z = origin
    return [(x + dx, y + dy, z + dz) for dx, dy, dz, item in blueprint.blocks if block in (None, item)]


# --- site -------------------------------------------------------------------------

def _level(blueprint: Blueprint, columns, approach, ground, hard, anchor_y) -> Optional[Tuple[int, int]]:
    """The cheapest floor level: ``(earthwork, y)``, or None."""
    heights = [ground[c] for c in columns]
    outside, beyond = approach
    best = None
    for y0 in range(max(heights) - blueprint.max_cut, min(heights) + MAX_FILL + 1):
        if abs(y0 + 1 - anchor_y) > blueprint.max_rise:
            continue
        if abs(ground[outside] - y0) > 1 or abs(ground[beyond] - ground[outside]) > 1:
            continue  # the walk up to the footprint is at most one step at a time
        if any(y0 < y <= y0 + blueprint.height for c in columns for y in hard.get(c, ())):
            continue  # trees and placed blocks are not dug
        earthwork = sum(abs(h - y0) for h in heights)
        if earthwork <= blueprint.max_earthwork and (best is None or earthwork < best[0]):
            best = (earthwork, y0)
    return best


def _within(rect: Rect, wall: Rect) -> bool:
    """Whether ``rect`` stands inside the base wall with room to walk round it."""
    return (wall[0] + WALL_CLEARANCE < rect[0] and rect[2] < wall[2] - WALL_CLEARANCE
            and wall[1] + WALL_CLEARANCE < rect[1] and rect[3] < wall[3] - WALL_CLEARANCE)


def find_site(blueprint: Blueprint, voxels: Iterable[Mapping[str, Any]], center: Position, *,
              anchor: Position, keep_out: Sequence[Rect] = (), keep_clear: Sequence[Position] = (),
              inside: Optional[Rect] = None, rejected=None):
    """The best site in one view: ``(origin, low, high)``, or None.

    ``low`` and ``high`` list ``(x, z, ground y)`` for footprint columns
    below and above the chosen floor.
    """
    from ..common.site_selection import _NATURAL_GROUND
    from .storehouse import _rect_gap, _soft, _voxel_map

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
    w, d = blueprint.width, blueprint.depth
    cx, _cy, cz = center
    candidates = []
    if rejected is None:
        rejected = Counter()
    reach = blueprint.view_radius
    for ox in range(cx - reach + 1, cx + reach - w):
        for oz in range(cz - reach + 3, cz + reach - d):
            rect = (ox, oz, ox + w - 1, oz + d - 1)
            mid = (ox + (w - 1) / 2, oz + (d - 1) / 2)
            if math.hypot(mid[0] - anchor[0], mid[1] - anchor[2]) > blueprint.max_from_home:
                rejected["distance"] += 1
                continue
            if inside is not None and not _within(rect, inside):
                rejected["wall"] += 1
                continue
            if any(_rect_gap(other, *rect) < FEATURE_CLEARANCE for other in keep_out) or any(
                    _rect_gap(rect, p[0], p[2], p[0], p[2]) < FEATURE_CLEARANCE for p in keep_clear):
                rejected["protected"] += 1
                continue
            columns = [(ox + dx, oz + dz) for dx in range(w) for dz in range(d)]
            approach = [(ox + blueprint.approach_dx, oz - 1), (ox + blueprint.approach_dx, oz - 2)]
            if any(c not in ground or wet.get(c, -64) >= ground[c] for c in columns + approach):
                rejected["wet_or_unread"] += 1
                continue
            if any(y in (ground[c] + 1, ground[c] + 2) for c in approach for y in hard.get(c, ())):
                rejected["approach_blocked"] += 1
                continue  # head room to walk up
            level = _level(blueprint, columns, approach, ground, hard, anchor[1])
            if level is not None:
                candidates.append((level[0], math.hypot(mid[0] - anchor[0], mid[1] - anchor[2]), ox, level[1], oz))
            else:
                rejected["level_or_clearance"] += 1
    if not candidates:
        return None
    _work, _distance, ox, y0, oz = min(candidates)
    yard = [(ox + dx, oz + dz) for dx in range(w) for dz in range(d)]
    low = tuple((x, z, ground[(x, z)]) for x, z in yard if ground[(x, z)] < y0)
    high = tuple((x, z, ground[(x, z)]) for x, z in yard if ground[(x, z)] > y0)
    return (ox, y0, oz), low, high


def keep_out_of(state: Any, house: Position, own_key: str) -> List[Rect]:
    """House, storehouse, pen and every other recorded blueprint's footprint."""
    from . import animal_pen

    from .machine_config import reserved_sites

    rects = animal_pen._keep_out(state, house)
    rects.extend(reserved_sites(state, own_key))
    pen = animal_pen.pen_bounds(state)
    if pen is not None:
        rects.append((pen[0] - PEN_CLEARANCE, pen[1] - PEN_CLEARANCE, pen[2] + PEN_CLEARANCE, pen[3] + PEN_CLEARANCE))
    for blueprint in REGISTRY.values():
        origin = origin_of(state, blueprint.key)
        if own_key not in (blueprint.key, blueprint.owner) and origin is not None:
            width, depth = blueprint.width, blueprint.depth
            size = _custom(state)[blueprint.key].get("footprint")
            if size in ([9, 9], [7, 7]) and blueprint.key == "farm_plot":
                width, depth = size
            rects.append((origin[0], origin[2], origin[0] + width - 1, origin[2] + depth - 1))
    return rects


#: Every blueprint, so each keeps clear of the others' footprints.
REGISTRY: Dict[str, Blueprint] = {}


def register(blueprint: Blueprint) -> Blueprint:
    REGISTRY[blueprint.key] = blueprint
    return blueprint


def _choose_site(client: Any, state: Any, blueprint: Blueprint, house: Position, anchor: Position,
                 alternatives=()):
    from ..observability import emit_diagnostic
    from . import base_wall
    from .base_lighting import base_points
    from .storehouse import _standing, _view

    center = _standing(client)
    if center is None:
        return None
    wall = _custom(state).get(base_wall.KEY, {})
    ring = wall.get("ring") if isinstance(wall, Mapping) else None
    try:
        inside = tuple(int(v) for v in ring) if ring is not None and len(ring) == 4 else None
    except (TypeError, ValueError):
        inside = None
    keep_out = keep_out_of(state, house, blueprint.key) + list(blueprint.avoid(state) if blueprint.avoid else ())
    voxels = _view(client, blueprint.view_radius)
    points = base_points(state)
    for design in (blueprint, *alternatives):
        rejected = Counter()
        site = find_site(design, voxels, center, anchor=anchor, keep_out=keep_out,
                         keep_clear=points, inside=inside, rejected=rejected)
        emit_diagnostic("blueprint_site_search", key=design.key, width=design.width,
                        depth=design.depth, rejected=dict(rejected), selected=site is not None)
        if site is not None:
            return design, site
    return None


# --- plan and build ---------------------------------------------------------------

def plan(blueprint: Blueprint, origin: Position, low: Iterable[Sequence[int]] = (),
         high: Iterable[Sequence[int]] = ()) -> List[Cell]:
    """``(cell, role, block)``: cut top down, fill bottom up, floor, then the blocks."""
    x, y, z = origin
    cells: List[Cell] = [((hx, cy, hz), "dig", "") for hx, hz, ground in (tuple(map(int, c)) for c in high)
                         for cy in range(ground, y, -1)]
    if blueprint.clear:
        dug = {cell for cell, _role, _block in cells}
        cells += [((x + dx, y + dy, z + dz), "clear", "") for dy in range(blueprint.height, 0, -1)
                  for dx in range(blueprint.width) for dz in range(blueprint.depth)
                  if (x + dx, y + dy, z + dz) not in dug]
    own_floor = {(x + dx, y, z + dz) for dx, dy, dz, _block in blueprint.blocks if dy == 0}
    cells += [((lx, cy, lz), "fill", "") for lx, lz, ground in (tuple(map(int, c)) for c in low)
              for cy in range(ground + 1, y + 1) if (lx, cy, lz) not in own_floor]
    filled = {cell for cell, _role, _block in cells} | own_floor
    cells += [((x + dx, y, z + dz), "floor", "") for dx in range(blueprint.width) for dz in range(blueprint.depth)
              if (x + dx, y, z + dz) not in filled]
    cells += [((x + dx, y + dy, z + dz), "block", block) for dx, dy, dz, block in blueprint.blocks]
    return cells


def matches(block: str, role: str, want: str, accepts: Mapping[str, frozenset] = {}) -> bool:
    from ..common import harness_ops
    from .storehouse import _soft

    if role == "dig":
        return _soft(block) or block in CROPS
    if role == "clear":
        return block in ("minecraft:air", "minecraft:cave_air")
    if role in ("floor", "fill"):
        return harness_ops._is_solid_support_block(block) and not any(
            token in block for token in ("leaves", "_log", "torch"))
    return block == want or block in accepts.get(want, ())


def survey(client: Any, cells: List[Cell], accepts: Mapping[str, frozenset] = {}) -> Tuple[List[Cell], int, str]:
    """``(missing cells, cells already right, unreadable reason)``."""
    from .storehouse import _block

    missing, done = [], 0
    placed = {cell: want for cell, role, want in cells if role == "block"}
    for cell, role, want in cells:
        block = _block(client, cell)
        if not block or block == "minecraft:void_air":
            return missing, done, f"unverified cell at {cell}"
        # A corner post can overlap a cut column. Preserve it on the next pass.
        if (role == "dig" and placed.get(cell) == block) or matches(block, role, want, accepts):
            done += 1
        else:
            missing.append((cell, role, want))
    return missing, done, ""


def carried_fill(client: Any) -> List[str]:
    from ..common.inventory import get_inventory

    counts = get_inventory(client)
    return [item for item in FILL_BLOCKS if isinstance(counts, Mapping)
            and type(counts.get(item)) is int and counts[item] > 0]


def stock(client: Any, state: Any, item: str, wanted: int, label: str = "BUILD") -> int:
    """Top ``item`` up from home storage to ``wanted`` carried; return how many are carried."""
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.inventory import count_item
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    carried = count_item(client, item)
    anchor = _base_anchor(state)
    if carried < wanted and anchor is not None:
        try:
            withdraw_from_home_containers(client, state, item, wanted, origin=anchor, radius=HOME_RADIUS,
                                          max_vertical=HOME_VERTICAL, recovery=True)
        except Exception as exc:
            print(f"{label}: could not fetch {item.split(':')[-1]} ({exc})")
        carried = count_item(client, item)
    return carried


def fetch_fill(client: Any, state: Any, wanted: int, label: str = "BUILD") -> None:
    """Carry ``wanted`` fill blocks, topping cobblestone up from home storage."""
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.inventory import count_item
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    carried = {item: count_item(client, item) for item in FILL_BLOCKS}
    short = wanted - sum(carried.values())
    anchor = _base_anchor(state)
    if short <= 0 or anchor is None:
        return
    cobble = FILL_BLOCKS[0]
    try:
        withdraw_from_home_containers(client, state, cobble, carried[cobble] + short, origin=anchor,
                                      radius=HOME_RADIUS, max_vertical=HOME_VERTICAL, recovery=True)
    except Exception as exc:
        print(f"{label}: could not fetch cobblestone ({exc})")


def lay(client: Any, state: Any, blueprint: Blueprint, batch: List[Cell], keep_off) -> Tuple[int, str]:
    """Dig, fill and place up to one batch; ``(done, stop reason)``."""
    from ..common import base
    from ..common.build_safety import has_build_survival_margin
    from ..common.house_clearing import break_house_block
    from ..common.inventory import count_item
    from .storehouse import _block, _get_in_reach, _soft, _unsafe_stop
    from . import farm_dig

    fill_cells = sum(role in ("fill", "floor") for _cell, role, _want in batch)
    if fill_cells:
        fetch_fill(client, state, fill_cells, blueprint.name.upper())
    wanted: Dict[str, int] = {}
    for _cell, role, want in batch:
        if role == "block":
            wanted[want] = wanted.get(want, 0) + 1
    for block, count in wanted.items():
        if blueprint.supply(client, state, block, count) <= 0:
            return 0, f"no {block.split(':')[-1]} to place"
    done = 0
    client.transport.dispatch("chat", {"message": "#set allowBreak false"})
    try:
        for index, (cell, role, want) in enumerate(batch):
            if not has_build_survival_margin(client):
                return done, "health or hunger fell below the construction margin"
            if role == "block":
                material = want if count_item(client, want) > 0 else None
            elif role not in ("dig", "clear"):
                material = next(iter(carried_fill(client)), None)
            else:
                material = ""
            if material is None:
                return done, f"out of {want.split(':')[-1]}" if role == "block" else "out of cobblestone"
            if not _get_in_reach(client, cell, [c for c, _r, _w in batch[index + 1:]], keep_off):
                stop = "a defensive stop" if _unsafe_stop(client) else "no stand within reach"
                return done, f"{stop} at {cell}"
            current = _block(client, cell)
            if not current or current == "minecraft:void_air":
                return done, f"unverified cell at {cell}"
            if matches(current, role, want, blueprint.accepts):
                continue
            if role in ("dig", "clear") or not (_soft(current) or "water" in current):
                if blueprint.key == "farm_plot" and current in farm_dig.ROCK:
                    reason = farm_dig.dig_rock(client, cell, current, keep_off)
                    if reason:
                        return done, f"{reason} at {cell}"
                else:
                    break_house_block(client, *cell, current)
                cleared = _block(client, cell)
                if role in ("dig", "clear"):
                    if not cleared or not matches(cleared, role, ""):
                        return done, f"could not dig out {current.split(':')[-1]} at {cell}"
                    done += 1
                    continue
            if not base.robust_place(client, *cell, material) or not matches(_block(client, cell), role, want,
                                                                             blueprint.accepts):
                return done, f"could not place {material.split(':')[-1]} at {cell}"
            done += 1
    finally:
        client.transport.dispatch("cancel", {})
        client.transport.dispatch("chat", {"message": "#set allowBreak true"})
    return done, ""


def run(client: Any, state: Any, blueprint: Blueprint, *, now: Optional[float] = None,
        alternatives: Sequence[Blueprint] = ()) -> Tuple[bool, str, int, int]:
    """One bounded build pass: choose a site, then earthwork and blocks."""
    from ..common.food_supply import _base_anchor
    from ..common.navigation import goto
    from .house_upkeep import _house_origin

    current = time.time() if now is None else float(now)
    label = blueprint.name.upper()
    record = record_of(state, blueprint.key)
    house = _house_origin(state)
    if house is None:
        return False, "no persisted house origin", 0, 0
    origin = origin_of(state, blueprint.key)
    if origin is None:
        anchor = _base_anchor(state) or house
        goto(client, *anchor, timeout=60, tolerance=2.0)  # the view is a cube round the player
        choice = _choose_site(client, state, blueprint, house, anchor, alternatives)
        if choice is None:
            record["next_check"] = current + (FAIL_RETRY_SECONDS if alternatives else NO_SITE_RETRY_SECONDS)
            sizes = "/".join(f"{b.width}x{b.depth}" for b in (blueprint, *alternatives))
            detail = (f"no level {sizes} site for the {blueprint.name}"
                      f" within {blueprint.max_from_home:.0f} m of home")
            print(f"{label}: {detail}")
            return False, detail, 0, 0
        blueprint, (origin, low, high) = choice
        if alternatives:
            record["footprint"] = [blueprint.width, blueprint.depth]
        record.update(origin=list(origin), low=[list(c) for c in low], high=[list(c) for c in high],
                      finished=False, started_at=current)
        print(f"{label}: site chosen at {origin} ({len(high)} column(s) to cut, {len(low)} to fill)")
    cells = plan(blueprint, origin, record.get("low", ()), record.get("high", ()))
    goto(client, origin[0] + blueprint.approach_dx, origin[1] + 1, origin[2] - 2, timeout=60, tolerance=4.0)
    missing, before, unreadable = survey(client, cells, blueprint.accepts)
    if unreadable:
        record["next_check"] = current + FAIL_RETRY_SECONDS
        return False, unreadable, before, before
    keep_off = {(origin[0] + dx, origin[1] + dy, origin[2] + dz) for dx, dy, dz, _b in blueprint.blocks if dy > 0}
    placed, stop = lay(client, state, blueprint, missing[:BATCH], keep_off) if missing else (0, "")
    after = before + placed
    finished = not stop and len(missing) <= BATCH
    record.update(finished=finished, last_run=current, built=after,
                  next_check=current + (0.0 if finished or placed else FAIL_RETRY_SECONDS))
    if finished:
        structures = _custom(state).setdefault("structures", {})
        if isinstance(structures, dict):
            structures[blueprint.key] = {"origin": list(origin), "size": [blueprint.width, blueprint.depth]}
    detail = f"{blueprint.name} at {origin}: {after}/{len(cells)} cells" + (f"; stopped: {stop}" if stop else "")
    print(f"{label}: {detail}")
    return after > before, detail, before, after


__all__ = ["Blueprint", "REGISTRY", "cells_of", "due", "find_site", "origin_of", "plan", "record_of",
           "register", "run", "stock"]
