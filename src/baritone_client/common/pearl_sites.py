"""Bounded read-only scouting for the pearl hunt and its daytime shelter."""

from math import floor, hypot, isfinite

from ..core.exceptions import CommandError, TransportError
from .home_surface import HOME_RADIUS
from .path_lighting import _read, block_light
from .water_hazards import fenced_hazard

OVERWORLD = "minecraft:overworld"
NETHER = "minecraft:the_nether"
FLOORS = {
    OVERWORLD: ("minecraft:grass_block", "minecraft:podzol", "minecraft:sand", "minecraft:red_sand",
                "minecraft:polished_andesite"),
    NETHER: ("minecraft:warped_nylium",),
}
# Spread the first probes across the compass, then fill in the diagonals.
BEARINGS = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1))
MAX_SCANS = 6
MAX_PROBES = 6
MAX_SITES = 3
LIMIT = 4096  # Bridge maximum. Smaller limits can silently truncate a complete scan.
RADIUS = 15
OBSTRUCTIONS = ("minecraft:short_grass", "minecraft:leaf_litter", "minecraft:tall_grass", "minecraft:water", "minecraft:lava",
                "minecraft:fire", "minecraft:cactus", "minecraft:sweet_berry_bush", "minecraft:powder_snow")
TREES = tuple(f"minecraft:{wood}_{part}" for wood in (
    "oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry", "pale_oak"
) for part in ("leaves", "log")) + (
    "minecraft:azalea_leaves", "minecraft:flowering_azalea_leaves", "minecraft:mangrove_roots",
    "minecraft:vine", "minecraft:azalea", "minecraft:flowering_azalea",
)
PAD = [(i, j) for i in range(-2, 3) for j in range(-2, 3)] + [(-3, -1), (-3, -2)]


def _near(a, b, distance):
    return hypot(a[0] - b[0], a[2] - b[2]) <= distance


def _targets(anchor, home, nether):
    # Progress outwards from the original start, never from the last waypoint.
    x, y, z = anchor
    rings = (8, 21) if nether else (10, 34, 52, 66)
    for distance in rings:
        for dx, dz in BEARINGS:
            step = round(distance / hypot(dx, dz))
            target = (x + dx * step, y - 1, z + dz * step)
            if home and _near(target, home, HOME_RADIUS + 4):
                continue
            yield target


def _base_area(client):
    # The lit yard and its wall can extend beyond the circular home guard.
    # Allow for the builder shifting three cells and extending a scaffold.
    from ..automator.base_lighting import MARGIN, base_points

    points = base_points(getattr(client, "_automation_state", None))
    if not points:
        return None
    margin = MARGIN + 1 + 3 + 3
    xs, _, zs = zip(*points)
    return min(xs) - margin, min(zs) - margin, max(xs) + margin, max(zs) + margin


def _flats(client, center, dim):
    """Find supported surface patches in loaded chunks, never treating omissions as air."""
    origin = dict(zip("xyz", center))
    requested = FLOORS[dim] + OBSTRUCTIONS + (TREES if dim == OVERWORLD else ())
    scan = _read(client, "find_blocks", blocks=list(requested), radius=RADIUS, center=origin, limit=LIMIT)
    if scan.get("center") != origin or scan.get("dimension") != dim or scan.get("complete") is not True:
        return [], set(), set()
    found = scan["found"]
    if not isinstance(found, list) or len(found) >= LIMIT:
        raise ValueError("invalid surface scan")
    cells = {}
    obstacles = {}
    for row in found:
        if not isinstance(row, dict) or row.get("block") not in requested:
            raise ValueError("unexpected surface")
        cell = tuple(row[k] for k in "xyz")
        if any(type(n) is not int or abs(n - c) > RADIUS for n, c in zip(cell, center)):
            raise ValueError("invalid coordinates")
        if row["block"] not in FLOORS[dim]:
            obstacles[cell] = row["block"]
        else:
            cells[cell] = row["block"]

    def pad_cost(x, y, z):
        # A waypoint may lack a complete floor, but never downgrade a known
        # blocked pad to a waypoint. Include both scaffold columns, the
        # builder's raised stand and the entire roof in the same scan.
        complete = True
        count = 0
        for i, j in PAD:
            ground = cells.get((x + i, y, z + j))
            if ground not in FLOORS[OVERWORLD]:
                complete = False
            for height in (2, 3):
                cell = (x + i, y + height, z + j)
                if cell in obstacles or cell in cells:
                    return False, None
            feet = x + i, y + 1, z + j
            if feet in cells:
                return False, None
            plant = obstacles.get(feet)
            if plant and (plant not in ("minecraft:short_grass", "minecraft:leaf_litter") or ground != "minecraft:grass_block"):
                return False, None
            count += bool(plant)
        return True, count if complete else None

    options = []
    for x, y, z in cells:
        if max(abs(x - center[0]), abs(z - center[2])) > RADIUS - 3 or (x, y + 1, z) in obstacles:
            continue
        cost = None
        if dim == OVERWORLD:
            if y + 3 > center[1] + RADIUS:
                continue
            possible, cost = pad_cost(x, y, z)
            if not possible:
                continue
        if cost is None and not all((x + dx, y, z + dz) in cells and (x + dx, y + 1, z + dz) not in obstacles
                                    for dx, dz in BEARINGS):
            continue
        options.append(((x, y + 1, z), cost))
    return options, {cell for cell, block in obstacles.items() if block in TREES}, set(cells)


def _screening(feet, screens, surface, centers):
    """Rank sightlines, never infer air or mob visibility from a filtered scan."""
    x, y, z = feet
    score = lanes = 0
    for dx, dz in BEARINGS:
        if any((x + dx * step, h, z + dz * step) in screens
               for step in range(3, 13) for h in (y + 1, y + 2)):
            score += 2
        elif not any(abs(x + dx * 12 - cx) <= RADIUS and abs(z + dz * 12 - cz) <= RADIUS
                     and abs(x - cx) <= RADIUS and abs(z - cz) <= RADIUS
                     and cy - RADIUS <= y + 1 <= y + 2 <= cy + RADIUS for cx, cy, cz in centers):
            # The edge of the survey is unknown, not a clear line of sight.
            score += 1
        elif all((x + dx * step - dz * side, y - 1, z + dz * step + dx * side) in surface
                 for step in range(3, 10) for side in (-1, 0, 1)):
            # Reward broad level approaches with observed ground. A bare
            # ledge or treetop can have an unobstructed view over a drop.
            lanes += 1
    canopy = any((x + i, y + h, z + j) in screens for i, j in PAD for h in range(3, 8))
    inspected = any(abs(x - cx) <= RADIUS - 3 and abs(z - cz) <= RADIUS - 3
                    and cy - RADIUS <= y + 3 <= y + 7 <= cy + RADIUS for cx, cy, cz in centers)
    return score, canopy, not inspected, -lanes


def _rotated_roof(client, visited):
    from .pearl_shelter import _point

    data = getattr(getattr(client, "_automation_state", None), "custom_data", None)
    scout = data.get("pearl_scout") if isinstance(data, dict) else None
    if isinstance(scout, dict) and scout.get("alternate_complete") is True:
        roof = _point(scout.get("alternate"))
        if roof and roof in visited:
            return roof
    return None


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
    steps = {"minecraft:air", "minecraft:short_grass", "minecraft:leaf_litter"} if pad else {"minecraft:air"}
    return (all(block(0, dy, 0).get("id") == "minecraft:air" for dy in (1, 2))
            and all(block(dx, 0, dz).get("id") in steps for dx, dz in BEARINGS[:4]))


def _distance(a, b):
    return hypot(a[0] - b[0], a[2] - b[2])


def _rank(point, player, target):
    if target is None:
        return (False, _distance(point, player))
    gap = _distance(point, target)
    return (not 8 <= gap <= 25, _distance(point, player))


def _spread(options):
    """Sample separate patches first, then reconsider adjacent alternatives."""
    priority, deferred = [], []
    for feet in sorted(options, key=options.get):
        if any(_near(feet, old, 6) for old in priority):
            deferred.append(feet)
        else:
            priority.append(feet)
            yield feet
    yield from deferred


def _coords(values):
    if len(values) != 3 or any(type(v) not in (int, float) or not isfinite(v) for v in values):
        raise ValueError("invalid position")
    return tuple(map(floor, values))


def sites(client, anchor, visited, *, target=None, warped=False, state=None):
    """Return up to three distinct feet goals. The caller controls weather and hunting time."""
    try:
        if warped is True:
            from .warped_shelter import survey

            return survey(client, _coords(anchor), visited, state, _coords(target) if target is not None else None)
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
        area = None if nether else _base_area(client)
        if home and _near(anchor, home, 64):
            # A pillar or mine can put the player outside the surface scan's Y range.
            anchor = (anchor[0], floor(home[1]), anchor[2])
        selected = []
        centers = sorted(_targets(anchor, home, nether), key=lambda p: _rank(p, player, target))
        from .pearl_rotation import clearings, rested_sites

        custom = getattr(getattr(client, "_automation_state", None), "custom_data", {})
        rested = [] if nether else rested_sites(custom.get("pearl_scout", {}))
        preferred = clearings(client, home, player, rested)
        centers = preferred + centers
        # Empty regions (ocean, dense forest, lit roads) must not monopolize
        # every subsequent pass, even when a plausible waypoint fails on arrival.
        key = (dim, anchor, target)
        previous, cursor = getattr(client, "_pearl_scout_cursor", (None, 0))
        if previous == key and centers:
            cursor %= len(centers)
            centers = centers[cursor:] + centers[:cursor]
        else:
            cursor = 0
        options = {}
        trees, surface, surveyed = set(), set(), []
        roof = None if nether else _rotated_roof(client, visited)
        for center in centers[:MAX_SCANS]:
            try:
                flats, canopy, floor_cells = _flats(client, center, dim)
            except ValueError:
                # _read rejects incomplete snapshots, including unloaded edge chunks.
                continue
            trees.update(canopy)
            surface.update(floor_cells)
            if flats or canopy:
                surveyed.append(center)
            for feet, cost in flats:
                if rested and (any(_near(feet, old, 14) for old in rested)
                               or _distance(feet, player) > 96
                               or (home and _distance(feet, home) > 92)):
                    continue
                # Two 5x5 roofs overlap within four blocks. The builder can
                # shift up to three more in either axis to find a clear pad.
                if roof and max(abs(feet[0] - roof[0]), abs(feet[2] - roof[2])) <= 7:
                    continue
                if area and area[0] <= feet[0] <= area[2] and area[1] <= feet[2] <= area[3]:
                    continue
                if home and _near(feet, home, HOME_RADIUS + 4):
                    continue
                if not nether and fenced_hazard(client, feet[0], feet[2]):
                    continue
                if any(_near(feet, old, 0 if cost is not None else 9) for old in visited):
                    continue
                gap, distance = _rank(feet, player, target)
                rank = (cost is None, gap, bool(preferred) and center not in preferred,
                        cost or 0, distance, _distance(feet, center))
                if feet not in options or rank < options[feet]:
                    options[feet] = rank
        if not nether:
            # Merge overlapping surveys before scoring, so an edge view cannot
            # hide trees or raised terrain visible from a neighbouring scan.
            screens = trees | surface
            for feet, rank in options.items():
                if not rank[0]:
                    steep = abs(feet[1] - anchor[1]) > 4
                    view = _screening(feet, screens, surface, surveyed)
                    options[feet] = (*rank[:2], steep, view, *rank[2:])
        probes = 0
        for feet in _spread(options):
            if probes >= MAX_PROBES or len(selected) >= MAX_SITES:
                break
            if selected and not options[selected[0]][0] and options[feet][0]:
                # A real pad passed the light and clearance probes. If it
                # fails on arrival, resurvey before walking to a bare waypoint.
                break
            if any(_near(feet, old, 9) for old in selected):
                continue
            probes += 1
            if _clear(client, feet, dim, not options[feet][0]):
                selected.append(feet)
        client._pearl_scout_cursor = (key, cursor + MAX_SCANS)
        return selected
    except (CommandError, TransportError, OSError, ValueError, TypeError, KeyError, OverflowError):
        return []
