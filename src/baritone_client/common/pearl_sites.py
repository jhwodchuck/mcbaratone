"""Bounded read-only scouting for the pearl hunt and its daytime shelter."""

from math import floor, hypot, isfinite

from ..core.exceptions import CommandError, TransportError
from .home_surface import HOME_RADIUS
from .path_lighting import _read, block_light
from .water_hazards import fenced_hazard

OVERWORLD = "minecraft:overworld"
NETHER = "minecraft:the_nether"
FLOORS = {
    OVERWORLD: ("minecraft:grass_block", "minecraft:podzol", "minecraft:sand", "minecraft:red_sand"),
    NETHER: ("minecraft:warped_nylium",),
}
# Spread the first probes across the compass, then fill in the diagonals.
BEARINGS = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1))
MAX_SCANS = 6
MAX_PROBES = 6
MAX_SITES = 3
LIMIT = 1600
RADIUS = 15
OBSTRUCTIONS = ("minecraft:short_grass", "minecraft:tall_grass", "minecraft:water", "minecraft:lava",
                "minecraft:fire", "minecraft:cactus", "minecraft:sweet_berry_bush", "minecraft:powder_snow")
PAD = [(i, j) for i in range(-2, 3) for j in range(-2, 3)] + [(-3, -1), (-3, -2)]


def _near(a, b, distance):
    return hypot(a[0] - b[0], a[2] - b[2]) <= distance


def _targets(anchor, home, nether):
    # Progress outwards from the original start, never from the last waypoint.
    x, y, z = anchor
    rings = (8, 21) if nether else (10, 34, 52)
    for distance in rings:
        for dx, dz in BEARINGS:
            step = round(distance / hypot(dx, dz))
            target = (x + dx * step, y - 1, z + dz * step)
            if home and _near(target, home, HOME_RADIUS + 3):
                continue
            yield target


def _flats(client, center, dim):
    """Find natural surface patches in loaded chunks, never treating omissions as air."""
    origin = dict(zip("xyz", center))
    scan = _read(client, "find_blocks", blocks=list(FLOORS[dim] + OBSTRUCTIONS), radius=RADIUS, center=origin, limit=LIMIT)
    if scan.get("center") != origin or scan.get("dimension") != dim or scan.get("complete") is not True:
        return []
    found = scan["found"]
    if not isinstance(found, list) or len(found) > LIMIT:
        raise ValueError("invalid surface scan")
    cells = {}
    obstacles = {}
    for row in found:
        if not isinstance(row, dict) or row.get("block") not in FLOORS[dim] + OBSTRUCTIONS:
            raise ValueError("unexpected surface")
        cell = tuple(row[k] for k in "xyz")
        if any(type(n) is not int or abs(n - c) > RADIUS for n, c in zip(cell, center)):
            raise ValueError("invalid coordinates")
        if row["block"] in OBSTRUCTIONS:
            obstacles[cell] = row["block"]
        else:
            cells[cell] = row["block"]

    def pad_cost(x, y, z):
        # The builder can trim short grass only, and rechecks the complete
        # footprint on arrival. Prioritize a pad over an ordinary waypoint.
        count = 0
        for i, j in PAD:
            if cells.get((x + i, y, z + j)) != "minecraft:grass_block":
                return None
            plant = obstacles.get((x + i, y + 1, z + j))
            if plant and plant != "minecraft:short_grass":
                return None
            count += bool(plant)
        return count

    options = []
    for x, y, z in cells:
        if max(abs(x - center[0]), abs(z - center[2])) > RADIUS - 3 or (x, y + 1, z) in obstacles:
            continue
        cost = pad_cost(x, y, z)
        if cost is None and not all((x + dx, y, z + dz) in cells and (x + dx, y + 1, z + dz) not in obstacles
                                    for dx, dz in BEARINGS):
            continue
        options.append(((x, y + 1, z), cost))
    return options


def _clear(client, feet, dim, pad):
    x, y, z = feet

    def block(dx, dy, dz):
        data = _read(client, "get_block", x=x + dx, y=y + dy, z=z + dz)
        return data if data.get("loaded") is True else {}

    spot = block(0, 0, 0)
    if spot.get("id") != "minecraft:air" or block_light(spot) != 0:
        return False
    if block(0, -1, 0).get("id") not in FLOORS[dim]:
        return False
    # Three blocks for the Enderman, plus clear steps away from the stand.
    steps = {"minecraft:air", "minecraft:short_grass"} if pad else {"minecraft:air"}
    return (all(block(0, dy, 0).get("id") == "minecraft:air" for dy in (1, 2))
            and all(block(dx, 0, dz).get("id") in steps for dx, dz in BEARINGS[:4]))


def _distance(a, b):
    return hypot(a[0] - b[0], a[2] - b[2])


def _rank(point, player, target):
    if target is None:
        return (False, _distance(point, player))
    gap = _distance(point, target)
    return (not 8 <= gap <= 25, _distance(point, player))


def _coords(values):
    if len(values) != 3 or any(type(v) not in (int, float) or not isfinite(v) for v in values):
        raise ValueError("invalid position")
    return tuple(map(floor, values))


def sites(client, anchor, visited, *, target=None):
    """Return up to three distinct feet goals. The caller controls weather and hunting time."""
    try:
        state = _read(client, "get_state")
        dim = state["dimension"]
        nether = dim == NETHER
        if dim not in FLOORS or (nether and state.get("biome") != "minecraft:warped_forest"):
            return []
        anchor = _coords(anchor)
        position = state.get("position")
        player = _coords(tuple(position[k] for k in "xyz")) if position is not None else anchor
        if target is not None:
            target = _coords(target)
        home = None if nether else getattr(client, "_protected_home_anchor", None)
        selected = []
        centers = sorted(_targets(anchor, home, nether), key=lambda p: _rank(p, player, target))
        # Empty regions (ocean, dense forest, lit roads) must not monopolize
        # every subsequent scouting pass. Advance only after a barren scan.
        key = (dim, anchor, target)
        previous, cursor = getattr(client, "_pearl_scout_cursor", (None, 0))
        if previous == key and centers:
            cursor %= len(centers)
            centers = centers[cursor:] + centers[:cursor]
        else:
            cursor = 0
        options = {}
        for center in centers[:MAX_SCANS]:
            for feet, cost in _flats(client, center, dim):
                if home and _near(feet, home, HOME_RADIUS + 3):
                    continue
                if not nether and fenced_hazard(client, feet[0], feet[2]):
                    continue
                if any(_near(feet, old, 0 if cost is not None else 9) for old in visited):
                    continue
                gap, distance = _rank(feet, player, target)
                rank = (cost is None, gap, cost or 0, distance, _distance(feet, center))
                if feet not in options or rank < options[feet]:
                    options[feet] = rank
        probes = 0
        for feet in sorted(options, key=options.get):
            if probes >= MAX_PROBES or len(selected) >= MAX_SITES:
                break
            if any(_near(feet, old, 9) for old in selected):
                continue
            probes += 1
            if _clear(client, feet, dim, not options[feet][0]):
                selected.append(feet)
        client._pearl_scout_cursor = (key, 0 if selected else cursor + MAX_SCANS)
        return selected
    except (CommandError, TransportError, OSError, ValueError, TypeError, KeyError, OverflowError):
        return []
