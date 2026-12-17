"""Pick a sealed bunker site beside a Nether blaze spawner, from one view.

Nether deaths cluster at the spawner the bot camps, where it heals in the
open. A small stone bunker on the portal side of the spawner would let it
heal behind a wall. This module only judges sites: one ``get_view``'s voxels
in, the best site and a histogram of why every other candidate failed out.
It makes no bridge calls.

The bunker is place-only: a 5x3 floor, walls two high and a roof, around a
1x3x2 interior with a two-high doorway on one short side. Wither skeletons
(2.4 tall), hoglins (1.4 wide), ghasts and large magma cubes cannot enter or
spawn in it. A site never needs a block dug, so no lava pocket is released.

Local axes: ``u`` runs from the door inward (0..4), ``v`` across (0..2) and
``dy`` up from the floor (0..3). ``get_view`` omits air blocks, so a missing
voxel inside the view cube is air; anything outside the cube is unknown and
no rule ever assumes it.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Tuple

Position = Tuple[int, int, int]
Column = Tuple[int, int]

VIEW_RADIUS = 12
#: Footprint centre (the inner stand) to the bot, horizontally.
CENTRE_REACH = 6
FLOOR_BAND = 3
#: Interior centre to the spawner, in 3D. Past 16 the spawner stays idle
#: while the bot is inside.
SPAWNER_MIN = 18.0
SPAWNER_MAX = 32.0
SPAWNER_IDEAL = 24.0
#: Same as ``surface_egress.NETHER_LOWEST_FEET_Y``: never build in the lava sea.
MIN_FLOOR_Y = 32
HAZARD_MARGIN = 3
FORTRESS_MARGIN = 3
PORTAL_MARGIN = 4
MAX_FILLS = 2
#: The outside stand must be walkable from where the survey looked.
STAND_REACH = 8.0
STAND_RISE = 2
#: The outward direction of the door.
FACINGS = ("north", "south", "west", "east")
OUTWARD = {"north": (0, -1), "south": (0, 1), "west": (-1, 0), "east": (1, 0)}

AIR = "minecraft:air"
#: Ids that say nothing about the cell: never treated as air.
UNKNOWN = frozenset({"", "minecraft:void_air"})
#: Nether plants ``storehouse._soft`` does not know; weeping and twisting
#: vines already match its ``vine`` token.
NETHER_PLANTS = frozenset({
    "minecraft:crimson_roots", "minecraft:warped_roots", "minecraft:nether_sprouts",
    "minecraft:crimson_fungus", "minecraft:warped_fungus",
})
_STONE = frozenset({
    "minecraft:cobblestone", "minecraft:stone", "minecraft:stone_bricks",
    "minecraft:cobbled_deepslate", "minecraft:deepslate", "minecraft:blackstone",
    "minecraft:polished_blackstone", "minecraft:polished_blackstone_bricks",
    "minecraft:basalt", "minecraft:polished_basalt", "minecraft:smooth_basalt",
})
_NETHER_GROUND = frozenset({"minecraft:netherrack", "minecraft:crimson_nylium", "minecraft:warped_nylium"})
BAD_FLOOR = frozenset({
    "minecraft:magma_block", "minecraft:soul_sand", "minecraft:soul_soil", "minecraft:gravel",
    "minecraft:glowstone", "minecraft:shroomlight",
})
_BAD_FLOOR_TOKENS = ("leaves", "wart_block", "fire", "lava", "water")
_HAZARD_TOKENS = ("lava", "fire", "magma_block")
FORTRESS = frozenset({
    "minecraft:nether_bricks", "minecraft:cracked_nether_bricks", "minecraft:chiseled_nether_bricks",
    "minecraft:red_nether_bricks", "minecraft:nether_brick_fence", "minecraft:nether_brick_stairs",
    "minecraft:nether_brick_slab", "minecraft:nether_brick_wall", "minecraft:spawner",
    "minecraft:chest", "minecraft:nether_wart",
})
PORTAL = frozenset({"minecraft:obsidian", "minecraft:crying_obsidian", "minecraft:nether_portal"})

_FLOOR = tuple((u, v, 0) for u in range(5) for v in range(3))
_WALL_UV = ((0, 0), (0, 2), (4, 0), (4, 1), (4, 2), (1, 0), (2, 0), (3, 0), (1, 2), (2, 2), (3, 2))
_WALLS = tuple((u, v, dy) for dy in (1, 2) for u, v in _WALL_UV)
_ROOF = tuple((u, v, 3) for u in range(5) for v in range(3))
_DOOR = ((0, 1, 1), (0, 1, 2))
_INTERIOR = ((1, 1, 1), (1, 1, 2), (2, 1, 1), (2, 1, 2), (3, 1, 1), (3, 1, 2))
_INNER = (2, 1, 1)
_OUTSIDE = (-1, 1, 1)
SHELL_TOTAL = len(_WALLS) + len(_ROOF)


@lru_cache(maxsize=1)
def blast_proof() -> FrozenSet[str]:
    """Shell blocks a ghast fireball cannot break. Obsidian and nether bricks
    are left out on purpose: they read as a portal or a fortress."""
    from ..automator.refined_stone import REFINED

    return _STONE | frozenset(REFINED)


@lru_cache(maxsize=1)
def floor_ok() -> FrozenSet[str]:
    return blast_proof() | _NETHER_GROUND


@lru_cache(maxsize=1)
def _soft_rule():
    from ..automator.storehouse import _soft

    return _soft


def clear(block: str) -> bool:
    """Air or a plant: nothing to dig before a block goes in, and room to stand."""
    if block in NETHER_PLANTS:
        return True
    # ``_soft`` matches "air" as a substring, which "stairs" also contains.
    return (block not in UNKNOWN and "fire" not in block and "stairs" not in block
            and _soft_rule()(block))


def _solid(block: str) -> bool:
    return block not in UNKNOWN and "lava" not in block and "water" not in block and not clear(block)


def bad_floor(block: str) -> bool:
    return block in BAD_FLOOR or any(token in block for token in _BAD_FLOOR_TOKENS)


def _offset(facing: str, u: int, v: int) -> Column:
    if facing == "north":
        return v, u
    if facing == "south":
        return -v, -u
    if facing == "west":
        return u, -v
    return -u, v


def _world(origin: Position, facing: str, local: Tuple[int, int, int]) -> Position:
    dx, dz = _offset(facing, local[0], local[1])
    return origin[0] + dx, origin[1] + local[2], origin[2] + dz


@dataclass(frozen=True)
class ShelterCells:
    floor: Tuple[Position, ...]
    walls: Tuple[Position, ...]
    roof: Tuple[Position, ...]
    door: Tuple[Position, ...]
    interior: Tuple[Position, ...]
    inner: Position
    outside: Position
    outside_support: Position

    @property
    def shell(self) -> Tuple[Position, ...]:
        return self.walls + self.roof

    @property
    def outside_head(self) -> Position:
        return self.outside[0], self.outside[1] + 1, self.outside[2]


def shelter_cells(origin: Position, facing: str) -> ShelterCells:
    """World cells of a bunker whose threshold floor cell is ``(0, 1, 0)``."""
    if facing not in OUTWARD:
        raise ValueError(f"unknown facing {facing!r}")

    def cells(locals_):
        return tuple(_world(origin, facing, local) for local in locals_)

    outside = _world(origin, facing, _OUTSIDE)
    return ShelterCells(
        floor=cells(_FLOOR), walls=cells(_WALLS), roof=cells(_ROOF), door=cells(_DOOR),
        interior=cells(_INTERIOR), inner=_world(origin, facing, _INNER), outside=outside,
        outside_support=(outside[0], outside[1] - 1, outside[2]),
    )


def voxel_map(voxels: Any) -> Dict[Position, str]:
    if isinstance(voxels, Mapping):
        return dict(voxels)
    from ..automator.storehouse import _voxel_map

    return _voxel_map(voxels)


def floor_map(blocks: Mapping[Position, str], feet_y: int, band: int = FLOOR_BAND) -> Dict[Column, int]:
    """Per column, the standable solid block nearest ``feet_y - 1`` within ``band``.

    Never the column's top block: a ceiling or an overhang above is ignored.
    A column with only lava or water in the band has no floor.
    """
    target = feet_y - 1
    floors: Dict[Column, int] = {}
    for (x, y, z), block in blocks.items():
        if abs(y - target) > band or not _solid(block):
            continue
        if not (clear(blocks.get((x, y + 1, z), AIR)) and clear(blocks.get((x, y + 2, z), AIR))):
            continue
        best = floors.get((x, z))
        if best is None or (abs(y - target), y) < (abs(best - target), best):
            floors[(x, z)] = y
    return floors


@dataclass(frozen=True)
class Site:
    origin: Position
    facing: str
    fills: Tuple[Position, ...]
    spawner_distance: float
    shell_present: int
    inner: Position
    outside: Position


def shell_need(site: Site) -> Dict[str, int]:
    return {"shell": SHELL_TOTAL - site.shell_present, "fill": len(site.fills)}


def _index(blocks: Mapping[Position, str]) -> Dict[str, Dict[Column, List[int]]]:
    """Columns holding each kind of block a site must keep away from."""
    kinds: Dict[str, Dict[Column, List[int]]] = {"hazard": {}, "lava": {}, "fortress": {}, "portal": {}}
    for (x, y, z), block in blocks.items():
        found = []
        if any(token in block for token in _HAZARD_TOKENS):
            found.append("hazard")
        if "lava" in block:
            found.append("lava")
        if block in FORTRESS:
            found.append("fortress")
        if block in PORTAL:
            found.append("portal")
        for kind in found:
            kinds[kind].setdefault((x, z), []).append(y)
    return kinds


def _near(columns: Mapping[Column, List[int]], box: Tuple[int, int, int, int], low: int, high: int) -> bool:
    x0, z0, x1, z1 = box
    return any(x0 <= x <= x1 and z0 <= z <= z1 and any(low <= y <= high for y in ys)
               for (x, z), ys in columns.items())


def _grow(box: Tuple[int, int, int, int], margin: int) -> Tuple[int, int, int, int]:
    return box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin


class _View:
    """One view: its blocks, its cube and the indexes every candidate shares."""

    def __init__(self, blocks: Mapping[Position, str], here: Position, radius: int):
        self.blocks = blocks
        self.here = here
        self.radius = radius
        self.floors = floor_map(blocks, here[1])
        self.kinds = _index(blocks)

    def block(self, cell: Position) -> str:
        return self.blocks.get(cell, AIR)

    def holds_columns(self, box: Tuple[int, int, int, int]) -> bool:
        hx, _hy, hz = self.here
        return (box[0] >= hx - self.radius and box[2] <= hx + self.radius
                and box[1] >= hz - self.radius and box[3] <= hz + self.radius)

    def holds_rows(self, low: int, high: int) -> bool:
        return low >= self.here[1] - self.radius and high <= self.here[1] + self.radius


def _box(cells: Iterable[Position]) -> Tuple[int, int, int, int]:
    cells = list(cells)
    return (min(c[0] for c in cells), min(c[2] for c in cells),
            max(c[0] for c in cells), max(c[2] for c in cells))


def _judge(view: _View, column: Column, facing: str, spawner: Position) -> Tuple[Optional[str], Optional[Site]]:
    """The first rule ``column`` (the origin's x, z) fails facing ``facing``, or its site."""
    probe = shelter_cells((column[0], 0, column[1]), facing)
    footprint = _box(probe.floor)
    margin = max(HAZARD_MARGIN, FORTRESS_MARGIN, PORTAL_MARGIN)
    if not view.holds_columns(_grow(footprint, margin)) or not view.holds_columns(_box([probe.outside])):
        return "outside_view", None
    threshold = _world((column[0], 0, column[1]), facing, (0, 1, 0))
    y0 = view.floors.get((threshold[0], threshold[2]))
    if y0 is None:
        return "no_floor", None
    # FLOOR_BAND keeps these rows inside the default view; the check only
    # bites at a smaller ``view_radius``.
    if not view.holds_rows(y0 - 2, y0 + 5):
        return "outside_view", None
    cells = shelter_cells((column[0], y0, column[1]), facing)
    fills = []
    for cell in cells.floor:
        # Solid at the floor, or a fill: solid one below and room at the floor.
        # What stands above the floor is ``not_clear``'s to judge.
        if _solid(view.block(cell)):
            continue
        below = (cell[0], y0 - 1, cell[2])
        if not (_solid(view.block(below)) and clear(view.block(cell))):
            return "no_floor", None
        fills.append(cell)
    if len(fills) > MAX_FILLS:
        return "no_floor", None
    footing = [cell for cell in cells.floor if cell not in fills] + [cells.outside_support]
    if any(bad_floor(view.block(cell)) or view.block(cell) not in floor_ok() for cell in footing):
        return "bad_floor", None
    if y0 < MIN_FLOOR_Y:
        return "too_low", None
    room = cells.interior + cells.door + (cells.outside, cells.outside_head)
    if not all(clear(view.block(cell)) for cell in room):
        return "not_clear", None
    present = sum(view.block(cell) in blast_proof() for cell in cells.shell)
    if present + sum(clear(view.block(cell)) for cell in cells.shell) < SHELL_TOTAL:
        return "not_clear", None
    if _near(view.kinds["hazard"], _grow(footprint, HAZARD_MARGIN), y0 - 2, y0 + 4):
        return "lava_near", None
    if _near(view.kinds["lava"], _grow(footprint, 1), y0 + 4, view.here[1] + view.radius):
        return "lavafall", None
    if _near(view.kinds["fortress"], _grow(footprint, FORTRESS_MARGIN), y0 - 1, y0 + 4):
        return "fortress_near", None
    if _near(view.kinds["portal"], _grow(footprint, PORTAL_MARGIN), y0 - 2, y0 + 5):
        return "portal_near", None
    distance = math.dist(cells.inner, spawner)
    if not SPAWNER_MIN <= distance <= SPAWNER_MAX:
        return "spawner_band", None
    out = OUTWARD[facing]
    if out[0] * (spawner[0] - cells.inner[0]) + out[1] * (spawner[2] - cells.inner[2]) > 0:
        return "door_faces_spawner", None
    hx, hy, hz = view.here
    if (math.hypot(cells.outside[0] - hx, cells.outside[2] - hz) > STAND_REACH
            or abs(cells.outside[1] - hy) > STAND_RISE):
        return "stand", None
    origin = (column[0], y0, column[1])
    return None, Site(origin, facing, tuple(fills), distance, present, cells.inner, cells.outside)


def _int3(value: Any) -> Position:
    return int(value[0]), int(value[1]), int(value[2])


def site_at(voxels: Any, here: Position, spawner: Position, column: Column, facing: str,
            *, view_radius: int = VIEW_RADIUS) -> Tuple[Optional[str], Optional[Site]]:
    """Judge one candidate: the origin's ``(x, z)`` and the door's facing."""
    view = _View(voxel_map(voxels), _int3(here), view_radius)
    return _judge(view, (int(column[0]), int(column[1])), facing, _int3(spawner))


def choose_shelter_site(voxels: Any, here: Position, spawner: Position, *,
                        view_radius: int = VIEW_RADIUS) -> Tuple[Optional[Site], Counter]:
    """The best bunker site in one view, and each failed candidate's first broken rule.

    Candidates are every facing and every origin whose inner stand lies within
    ``CENTRE_REACH`` of ``here`` horizontally. Survivors rank by fewest fills,
    spawner distance nearest ``SPAWNER_IDEAL``, the shortest walk to the
    outside stand, then facing and origin, so the choice is deterministic.
    """
    here, spawner = _int3(here), _int3(spawner)
    view = _View(voxel_map(voxels), here, view_radius)
    rejects: Counter = Counter()
    best: Optional[Tuple[Any, Site]] = None
    for rank, facing in enumerate(FACINGS):
        ix, iz = _offset(facing, _INNER[0], _INNER[1])
        for dx in range(-CENTRE_REACH, CENTRE_REACH + 1):
            for dz in range(-CENTRE_REACH, CENTRE_REACH + 1):
                if math.hypot(dx, dz) > CENTRE_REACH:
                    continue
                column = (here[0] + dx - ix, here[2] + dz - iz)
                rule, site = _judge(view, column, facing, spawner)
                if site is None:
                    rejects[rule] += 1
                    continue
                walk = math.hypot(site.outside[0] - here[0], site.outside[2] - here[2])
                key = (len(site.fills), abs(site.spawner_distance - SPAWNER_IDEAL), walk, rank, site.origin)
                if best is None or key < best[0]:
                    best = (key, site)
    return (best[1] if best else None), rejects
