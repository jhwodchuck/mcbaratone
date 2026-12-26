"""Verify a short, reversible level path from a live portal to a warped shelter."""

from collections import deque
from math import dist

from . import navigation, nether_site, pearl_combat, pearl_shelter, warped_shelter
from .path_lighting import _read
from .tunnel_travel_defense import _finite_vector

NETHER = "minecraft:the_nether"
PORTAL = "minecraft:nether_portal"
RADIUS = 14
MAX_STEPS = 22
DANGER = {"minecraft:lava", "minecraft:fire", "minecraft:soul_fire", "minecraft:magma_block"}


def stationary(client):
    live = _read(client, "get_state")
    xyz = _finite_vector(live.get("block_position"))
    if (live.get("dimension") != NETHER or live.get("game_mode") != "survival"
            or live.get("is_on_ground") is not True or not xyz or tuple(map(int, xyz)) != xyz
            or any(live.get(k) is not False for k in (
                "is_dead", "on_fire", "eyes_in_water", "is_pathing", "path_calculating", "has_gui"))):
        return None
    return tuple(map(int, xyz))


def path(blocks, origin, goal, portal):
    """Grid search over positively supported cells. The path must work in both directions."""
    if origin[1] != goal[1] or dist(origin, goal) > RADIUS or dist(origin, portal) > 3:
        return []
    y = origin[1]
    support = nether_site.floor_ok() | {"minecraft:obsidian"}

    def safe(cell):
        x, _, z = cell
        if dist(origin, cell) > RADIUS or dist(portal, cell) > RADIUS:
            return False
        for i, k in ((0, 0), (0, -1), (0, 1), (-1, 0), (1, 0)):
            if blocks.get((x + i, y - 1, z + k)) not in support:
                return False
            for h in (y, y + 1):
                block = blocks.get((x + i, h, z + k))
                if block in DANGER:
                    return False
                if not i and not k and block and not (block == PORTAL and dist(portal, cell) <= 2):
                    return False
        return True

    if not safe(origin):
        return []
    queue = deque([[origin]])
    visited = {origin}
    while queue:
        route = queue.popleft()
        if route[-1] == goal:
            return route
        if len(route) > MAX_STEPS:
            continue
        x, _, z = route[-1]
        for i, k in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            cell = (x + i, y, z + k)
            if cell not in visited and safe(cell):
                queue.append(route + [cell])
            visited.add(cell)
    return []


def walk(client, route):
    """No digging, placing, water buckets or shortcuts over unobserved cells."""
    if not route or stationary(client) != route[0]:
        return False
    cells = set()

    def permitted(live):
        point = _finite_vector(live.get("block_position"))
        return (live.get("dimension") == NETHER and point in cells
                and live.get("on_fire") is False and live.get("eyes_in_water") is False
                and 16 <= live["health"] <= 20 and live["food_level"] >= 14)

    with pearl_combat._loot_guard(client, True):
        for start, goal in zip(route, route[1:]):
            cells = {start, goal}
            if (dist(start, goal) != 1 or not navigation.goto(
                    client, *goal, timeout=4, check_interval=.1, tolerance=.1,
                    on_defense=lambda: False, route_guard=permitted) or stationary(client) != goal):
                return False
    return stationary(client) == route[-1]


def choose(client, here, portal, candidates, *, saved=None):
    blocks = pearl_shelter._view(client, RADIUS + 3)
    for point in candidates:
        # Leave room for a dropped item, scaffold and every work stand.
        if (dist(point, portal) > RADIUS - 3.6 or warped_shelter._near(point, portal, 6)
                or not warped_shelter._layout(blocks, point, point == saved)):
            continue
        route = path(blocks, here, point, portal)
        finished = dict(blocks)
        for cell, _, _ in pearl_shelter._build_plan(point):
            finished[cell] = "minecraft:cobblestone"
        if route and all(path(finished, portal, stand, portal)
                         for stand in pearl_shelter._square(point)):
            return route
    return []


def descend(client, here, center):
    """An interrupted pillar cap can leave the player one step above the pad."""
    from .warped_shelter import _move

    if not center:
        return False
    x, y, z = center
    if here != (x - 3, y + 1, z - 1):
        return False
    with pearl_shelter.movement_guard(client):
        return _move(client, center, (x - 2, y, z - 1))


def exit_steps(blocks, here, base):
    x, y, z = here
    for length in (2, 1):
        for i, k in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            goal = x + i * length, y, z + k * length
            if goal in blocks or dist(goal, base) > 3:
                continue
            steps = path(blocks, here, goal, base)
            if len(steps) == length + 1 and path(blocks, base, goal, base):
                return steps
    return []


def verified_exits(blocks, base):
    cells = [cell for cell, block in blocks.items() if block == PORTAL and cell[1] == base[1]
             and dist(cell, base) <= 3]
    return (len(cells) == 2 and base in cells and dist(*cells) == 1
            and all(exit_steps(blocks, cell, base) for cell in cells))


def step_out(client, here, base):
    """Clear the portal cooldown on a dry stand from which we can walk back."""
    steps = exit_steps(pearl_shelter._view(client, 6), here, base)
    return bool(steps) and walk(client, steps)
