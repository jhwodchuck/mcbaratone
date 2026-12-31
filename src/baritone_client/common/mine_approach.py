"""Keep shallow mine approaches above the home floor until the verified stairs."""

from collections import deque
import math
import time

from ..observability import emit_diagnostic
from . import navigation, pearl_shelter
from .food_workstation import _settled_safe_position
from .path_lighting import INTERRUPTS
from .tunnel_planner import STONE, TORCHES

FLOORS = STONE | {"minecraft:polished_andesite", "minecraft:stone_bricks"}
OPEN = TORCHES | {"minecraft:air", "minecraft:cave_air"}


def _staged(anchor, target):
    return (anchor is not None and 3 <= anchor[1] - target[1] <= 12
            and math.hypot(anchor[0] - target[0], anchor[2] - target[2]) <= 36)


def _clear(block, cell, height=2):
    x, y, z = cell
    return (block((x, y - 1, z)) in FLOORS
            and all(block((x, y + dy, z)) in OPEN for dy in range(height)))


def _plan(voxels, anchor, target):
    """Shortest reversible stairs from the first intact step to the open rim."""
    def block(p):
        return voxels.get(p, "minecraft:air")

    if not _clear(block, target):
        return []
    seen = {target}
    queue = deque([[target]])
    while queue:
        path = queue.popleft()
        x, y, z = path[-1]
        if y == anchor[1] and _clear(block, path[-1], 4):
            return path
        if len(path) >= 15:
            continue
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            for dy in (1, 0):
                cell = (x + dx, y + dy, z + dz)
                if (cell in seen or cell[1] > anchor[1] or not _clear(block, cell)
                        or dy and block((x, y + 2, z)) not in OPEN):
                    continue
                queue.append(path + [cell])
                seen.add(cell)
    return []


def _here(client):
    position = _settled_safe_position(client)
    return tuple(map(math.floor, position)) if position else None


def _surface(client, point, deadline):
    def floor_guard(live):
        return live["block_position"]["y"] >= point[1] - 2

    remaining = int(deadline - time.monotonic())
    return (remaining > 0 and _clear(lambda p: pearl_shelter._block(client, p), point, 4)
            and navigation.goto(client, *point, timeout=remaining, tolerance=0.8,
                                check_interval=0.3, route_guard=floor_guard)
            and not getattr(client, "_last_navigation_survival_abort", False)
            and _here(client) == point)


def _stairs(client, path, deadline):
    """Verify the whole staircase both ways before taking the first step."""
    allowed = set()
    for index, cell in enumerate(path):
        height = 3 if any(q[1] > cell[1] for q in path[max(0, index-1):index+2]) else 2
        if not _clear(lambda p: pearl_shelter._block(client, p), cell, height):
            return False
        x, y, z = cell
        allowed.update((x, y + dy, z) for dy in (0, 1))

    def inside(live):
        return tuple(math.floor(live["block_position"][k]) for k in "xyz") in allowed

    remaining = int(deadline - time.monotonic())
    return (remaining > 0 and _here(client) == path[0]
            and navigation.goto(client, *path[-1], timeout=min(45, remaining), tolerance=0.8,
                                check_interval=0.15, route_guard=inside)
            and not getattr(client, "_last_navigation_survival_abort", False)
            and _here(client) == path[-1])


def _stage(client, anchor, target, timeout, returning):
    deadline = time.monotonic() + timeout
    with pearl_shelter.movement_guard(client):
        here = _here(client)
        if not here:
            return "start_unverified"
        if not returning and here == target:
            return "arrived"
        voxels = pearl_shelter._view(client, 32)
        if not returning and max(abs(here[i] - target[i]) for i in (0, 2)) > 23:
            points = [(x, anchor[1], z) for x, y, z in voxels if y == anchor[1] - 1
                      and max(abs(x-target[0]), abs(z-target[2])) <= 20
                      and _clear(lambda p: voxels.get(p, "minecraft:air"), (x, y+1, z), 4)]
            if not points or not _surface(client, min(points, key=lambda p: math.dist(p, here)), deadline):
                return "surface_unreachable"
            voxels = pearl_shelter._view(client, 32)
        path = _plan(voxels, anchor, target)
        if not path:
            return "stairs_missing"
        if not returning:
            path.reverse()
        if here in path:
            path = path[path.index(here):]
            if len(path) == 1:
                return "arrived" if _clear(lambda p: pearl_shelter._block(client, p), here) else "unsafe"
        elif returning or here[1] < anchor[1] - 2:
            return "off_stairs"
        elif not _surface(client, path[0], deadline):
            return "rim_unreachable"
        if not _stairs(client, path, deadline):
            return "stairs_unverified"
        return "arrived"


def _walk(client, anchor, target, timeout, returning):
    try:
        reason = _stage(client, anchor, target, timeout, returning)
    except INTERRUPTS:
        raise
    except Exception as exc:
        reason = type(exc).__name__
    emit_diagnostic("mine_approach", target=target, returning=returning, reason=reason)
    return reason == "arrived"


def approach(client, anchor, target, timeout):
    if not _staged(anchor, target):
        return navigation.goto(client, *target, timeout=timeout, tolerance=0.8)
    return _walk(client, anchor, target, timeout, False)


def ascend_to_rim(client, anchor, target):
    from .defence_walks import walk_resuming

    return not _staged(anchor, target) or walk_resuming(
        client, lambda t: _walk(client, anchor, target, t, True), 80, label="mine stairs ascent"
    )
