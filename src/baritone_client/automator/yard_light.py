"""Sample actual block light inside the ring during daylight home stops.

Include a lowered animal pen and the void under its approaches in the audit.
Only walk to a verified stand on the house level, never beneath the deck.
"""

import math

from ..common import home_surface, inventory
from ..common.combat_action import exclusive_combat_action
from ..common.defense import assess_threats
from ..common.standoff import without_watched
from ..common.path_lighting import AIR, INTERRUPTS, TORCH, _read, block_light
from ..common.tunnel_travel_defense import _finite_vector, _snapshot_failure
from ..observability import emit_diagnostic
from . import animal_pen, base_wall, wall_debris, wall_yard
from .iron_stockpile import MIN_TORCHES

BATCH = 16


def _site(state):
    data = state.custom_data
    wall = data.get("base_wall")
    if not isinstance(wall, dict) or not wall.get("ring"):
        return None
    house = data.get("structures", {}).get("starter_house", {})
    bed = wall_debris._point(house.get("bed"))
    bounds = base_wall.wall_bounds(state)
    if not bounds or not bed or wall["ring"] != list(bounds[:4]):
        return None
    if wall_debris._inside(bounds, bed):
        return bounds, bed[1]


def due(state, signals):
    clock = getattr(signals, "world_time", None)
    try:
        site = _site(state)
        return bool(site and type(clock) is int and clock >= 0 and clock % 24000 < base_wall.DAY_END
                    and getattr(signals, "entities_observed", False) and signals.nearby_hostiles == 0
                    and signals.position[1] == site[1] and wall_debris._inside(site[0], signals.position))
    except (TypeError, KeyError, ValueError, IndexError, AttributeError):
        return False


def _inspect_deck(client, state, grade):
    from .yard_breach import inspect_deck

    inspect_deck(client, state, grade)


def _samples(state, bounds, grade, record):
    """Inspect the pen every pass. Vary the grid offset to sample every yard column."""
    x0, z0, x1, z1, _ = bounds
    cells = [(x, grade, z) for i in range(5) for j in range(5)
             for x in range(x0 + 1 + i, x1, 5) for z in range(z0 + 1 + j, z1, 5)]
    cursor = record.get("cursor") if record.get("ring") == list(bounds[:4]) else 0
    if type(cursor) is not int or not 0 <= cursor < len(cells):
        cursor = 0
    pen = {}
    origin = animal_pen.origin_of(state)
    if origin and abs(grade - origin[1] - 1) <= 8:
        x, y, z = origin
        middle = animal_pen.SIZE // 2
        gate = animal_pen.gate_cell(origin)
        pen[x + middle, y + 1, z + middle] = "pen"
        pen[gate[0], gate[1], gate[2] - 1] = "pen"
        for dx, dz in wall_yard.SIDES:
            a, b = x + middle + dx * (middle + 2), z + middle + dz * (middle + 2)
            pen[a, grade, b] = "rim"
            if y + 1 < grade:
                for distance in (0, 2):
                    pen[a + distance * dx, y + 1, b + distance * dz] = "lower"
    samples = {p: label for p, label in pen.items() if wall_debris._inside(bounds, p)}
    for offset in range(min(BATCH, len(cells))):
        samples.setdefault(cells[(cursor + offset) % len(cells)], "yard")
    record.update(ring=list(bounds[:4]), cursor=(cursor + BATCH) % len(cells), total=len(cells))
    return samples


def _measure(client, cell):
    row = _read(client, "get_block", **dict(zip("xyz", cell)))
    if (row.get("loaded") is not True or row.get("id") not in AIR | {TORCH}
            or str(row.get("state", {}).get("waterlogged")).lower() == "true"):
        return None
    return block_light(row)


def _clear(client, cell):
    x, y, z = cell
    return (wall_debris._block(client, (x, y - 1, z)) in wall_yard.GROUND
            and wall_debris._block(client, cell) in AIR
            and wall_debris._block(client, (x, y + 1, z)) in AIR)


def _approach(client, state, bounds, here, target):
    x, y, z = target
    stands = [(x + i, y, z + j) for i, j in wall_yard.SIDES]
    for stand in sorted(stands, key=lambda p: math.dist(p, here)):
        if not wall_yard._inside(state, bounds, stand) or not _clear(client, stand):
            continue
        if stand == here:
            return stand
        if home_surface.home_route_floor(client, *stand) is None or math.dist(stand, here) > 24:
            continue

        def guard(live):
            pos = _finite_vector(live.get("block_position"))
            return bool(pos and all(v.is_integer() for v in pos) and pos[1] == y
                        and wall_debris._inside(bounds, pos)
                        and wall_debris._day(live) and live.get("eyes_in_water") is False)

        if (wall_debris.safe_stand(client, bounds) != here
                or not wall_debris.walk(client, stand, route_guard=guard)
                or wall_debris.safe_stand(client, bounds) != stand):
            raise ValueError("approach stopped")
        return stand


def _place(client, state, bounds, stand, target):
    with exclusive_combat_action(client, blocking=False) as owned:
        if (not owned or wall_debris.safe_stand(client, bounds) != stand
                or inventory.count_item(client, TORCH) <= MIN_TORCHES
                or not inventory.select_item(client, TORCH, allow_swap=True)):
            return False
        if (not wall_yard._inside(state, bounds, target) or not _clear(client, stand)
                or not _clear(client, target) or wall_debris.safe_stand(client, bounds) != stand):
            return False
        frame = _read(client, "get_combat_snapshot", radius=12)
        x, y, z = target
        if (frame.get("radius") != 12 or _snapshot_failure(frame, stand, stand, None)
                or wall_debris._point(frame["player"]["block_position"]) != stand
                or without_watched(client, assess_threats(frame["entities"], frame["player"]), frame["player"])
                or any(e["type"] == "minecraft:player" or e["distance"] < 5
                       or math.hypot(e["position"]["x"] - x - .5, e["position"]["z"] - z - .5) < 2
                       for e in frame["entities"])
                or _measure(client, target) != 0 or wall_debris.safe_stand(client, bounds) != stand):
            return False
        _read(client, "place_block", x=x, y=y, z=z, block=TORCH, expected_item=TORCH, support_face="up")
        after = _read(client, "get_block", x=x, y=y, z=z)
        return after.get("loaded") is True and after.get("id") == TORCH and bool(block_light(after))


def maintain(client, state):
    """One verified torch at most. Do not enter an incomplete floor to light it."""
    record = state.custom_data.setdefault("yard_light", {})
    if not isinstance(record, dict):
        return False, "invalid light history", 0, 0
    audit = dict(checked=0, dark=0, unknown=0, pen_dark=0, lower_dark=0, first_dark=None, target=None)

    def done(reason, placed=False):
        audit.update(reason=reason, placed=int(placed), cursor=record.get("cursor"), total=record.get("total"))
        emit_diagnostic("yard_light", **audit)
        record.update(audit)
        detail = f"yard lighting {reason}, {audit['dark']} dark, {audit['unknown']} unverified"
        return placed, detail, 0, int(placed)

    try:
        site = _site(state)
        if not site:
            return done("ring unverified")
        bounds, grade = site
        here = wall_debris.safe_stand(client, bounds)
        if here[1] != grade:
            return done("off grade")
        _inspect_deck(client, state, grade)
        targets = []
        for cell, label in _samples(state, bounds, grade, record).items():
            level = _measure(client, cell)
            if level is None:
                audit["unknown"] += 1
                continue
            audit["checked"] += 1
            if level or not _clear(client, cell):
                continue
            audit["dark"] += 1
            audit["first_dark"] = audit["first_dark"] or cell
            audit["pen_dark"] += int(label in ("pen", "rim"))
            audit["lower_dark"] += int(label == "lower")
            if label in ("rim", "yard") and cell != here and wall_yard._inside(state, bounds, cell):
                targets.append((label != "rim", math.dist(cell, here), cell))
        if not targets:
            return done("no eligible spot")
        if inventory.count_item(client, TORCH) <= MIN_TORCHES:
            state.custom_data["path_torch_refill"] = True
            return done("torch reserve")
        for _, _, target in sorted(targets)[:3]:
            audit["target"] = target
            stand = _approach(client, state, bounds, here, target)
            if stand:
                if _place(client, state, bounds, stand, target):
                    return done("verified", True)
                return done("placement unverified")
        return done("no safe stand")
    except INTERRUPTS:
        raise
    except (ValueError, RuntimeError, OSError, TypeError, AttributeError, KeyError, IndexError):
        return done("unsafe or unverified")
