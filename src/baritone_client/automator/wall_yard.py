"""Maintain walkable ground inside the wall without cutting or levelling terrain."""

from math import hypot

from ..common import inventory
from ..common.combat_action import exclusive_combat_action
from ..common.path_lighting import AIR, INTERRUPTS, _read, _view
from ..common.tunnel_travel_defense import _snapshot_failure
from . import base_wall, wall_debris
from .base_lighting import _xyz
from .wall_debris import _block

FILL = ("minecraft:cobblestone", "minecraft:cobbled_deepslate", "minecraft:dirt",
        "minecraft:stone", "minecraft:andesite", "minecraft:granite", "minecraft:diorite")
GROUND = set(FILL) | {"minecraft:grass_block", "minecraft:coarse_dirt", "minecraft:deepslate",
                      "minecraft:polished_andesite", "minecraft:gravel", "minecraft:tuff", "minecraft:podzol"}
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))
TILE = 9
BATCH = 4


def _survey(client, center):
    # This sparse survey only proposes work. Never infer air or safe access
    # from an absent hit: an intact floor or structure may have been omitted.
    point = dict(zip("xyz", center))
    data = _read(client, "find_blocks", center=point, radius=5, blocks=sorted(GROUND), limit=1500)
    rows = data["found"]
    if (data.get("complete") is not True or data.get("center") != point
            or data.get("dimension") != "minecraft:overworld"
            or not isinstance(rows, list) or data.get("count") != len(rows)):
        raise ValueError("incomplete ground survey")
    blocks = {}
    for row in rows:
        cell = tuple(row[k] for k in "xyz")
        if (row["block"] not in GROUND or cell in blocks
                or any(type(i) is not int or abs(i - j) > 5 for i, j in zip(cell, center))):
            raise ValueError("invalid ground survey")
        blocks[cell] = row["block"]
    return blocks


def _depth(blocks, x, y, z):
    for depth in range(3):
        block = blocks.get((x, y - depth, z))
        if block is not None:
            return depth if block in GROUND else None
    return None


def _pit(blocks, x, y, z):
    """Three intact edges establish the floor. Reject slopes and open shafts."""
    depth = _depth(blocks, x, y, z)
    if depth not in (1, 2):
        return None
    stands = []
    for dx, dz in SIDES:
        i, j = x + dx, z + dz
        side = _depth(blocks, i, y, j)
        if side is None:
            return None
        if not side:
            stands.append((i, y + 1, j))
    return (depth, stands) if len(stands) >= 3 else None


def _inside(state, bounds, cell):
    x, _, z = cell
    x0, z0, x1, z1 = bounds[:4]
    data = state.custom_data
    plots = data.get("food_worker", {}).get("farm_plots", [])
    if any((p := _xyz(plot)) and max(abs(x - p[0]), abs(z - p[2])) <= 5 for plot in plots):
        return False
    for key in (data.get("nether_portal"), data.get("locations", {}).get("nether_portal")):
        for entry in key if isinstance(key, list) and key and isinstance(key[0], dict) else [key]:
            p = wall_debris._point(entry)
            if p and max(abs(x - p[0]), abs(z - p[2])) <= 4:
                return False
    return (x0 + 1 < x < x1 - 1 and z0 + 1 < z < z1 - 1
            and all(hypot(x - a, z - b) > 3 for a, b in base_wall.gate_columns(state, bounds))
            and not wall_debris.protected(state, cell))


def _clear(client, stand, floor):
    x, y, z = floor
    blocks = _view(client, stand)
    pit = _pit(blocks, x, y, z)
    if not pit or stand not in pit[1]:
        return None
    # A dense scan includes all non-air blocks. Keep a margin around water,
    # crops, doors, fences, lights, containers and other non-ground blocks.
    for (i, h, j), block in blocks.items():
        if abs(i - x) <= 1 and abs(j - z) <= 1 and y - 2 <= h <= y + 3:
            if h > y or block not in GROUND:
                return None
    frame = _read(client, "get_combat_snapshot", radius=12)
    if (frame.get("radius") != 12 or _snapshot_failure(frame, stand, stand, None)
            or tuple(frame["player"]["block_position"][k] for k in "xyz") != stand):
        raise ValueError("unsafe floor approach")
    for entity in frame["entities"]:
        p = entity["position"]
        if entity["type"] == "minecraft:player" or hypot(p["x"] - x - .5, p["z"] - z - .5) < 2:
            return None
    return pit[0]


def _place(client, state, bounds, stand, floor, item, depth):
    x, y, z = floor
    low = y + 1 - depth
    dx, dz = stand[0] - x, stand[2] - z
    face = "up"
    if depth == 2:
        # The near rim occludes the bottom. Click the opposite inside wall
        # above the verified bottom instead of stepping down into the pit.
        face = {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}[dx, dz]
        if _block(client, (x - dx, low, z - dz)) not in GROUND:
            return False
    with exclusive_combat_action(client, blocking=False) as owned:
        if not owned or wall_debris.safe_stand(client, bounds) != stand:
            return False
        if not inventory.select_item(client, item, allow_swap=True):
            return False
        if (not _inside(state, bounds, floor) or _clear(client, stand, floor) != depth
                or _block(client, (x, low - 1, z)) not in GROUND
                or any(_block(client, (x, h, z)) not in AIR for h in range(y + 2, low, -1))
                or wall_debris.safe_stand(client, bounds) != stand
                or _block(client, (x, low, z)) not in AIR):
            return False
        # Minecraft checks the ray to the requested support. Do not
        # descend into a gap or synthesize a successful placement on refusal.
        _read(client, "place_block", x=x, y=low, z=z, block=item, expected_item=item, support_face=face)
        return _block(client, (x, low, z)) == item


def _tile(bounds, record):
    x0, z0, x1, z1, level = bounds
    tiles = [(x, z) for x in range(x0 + 2, x1 - 1, TILE) for z in range(z0 + 2, z1 - 1, TILE)]
    cursor = record.get("cursor", 0) if record.get("bounds") == list(bounds) else 0
    cursor = cursor if type(cursor) is int and 0 <= cursor < len(tiles) else 0
    x, z = tiles[cursor]
    record.update(bounds=list(bounds), cursor=(cursor + 1) % len(tiles))
    return (x + TILE // 2, level - 1, z + TILE // 2), [
        (i, j) for i in range(x, min(x + TILE, x1 - 1)) for j in range(z, min(z + TILE, z1 - 1))]


def maintain(client, state):
    """Survey one interior tile and fill at most BATCH supported cells per turn."""
    record = state.custom_data.setdefault("wall_yard", {})
    if not isinstance(record, dict):
        return 0, "yard history unavailable"
    record.update(scanned=0, skipped=0, filled=0)
    cleared, detail = 0, "yard"

    def done(reason):
        return (cleared + record["filled"],
                f"{detail}, floor {reason}, {record['scanned']} surveyed, {record['filled']} filled")

    try:
        bounds = base_wall.wall_bounds(state)
        ring = state.custom_data.get("base_wall", {}).get("ring")
        if not bounds or ring != list(bounds[:4]):
            return done("ring unverified")
        wall_debris.safe_stand(client, bounds)
        cleared, detail = wall_debris.clear(client, state)
        if detail == wall_debris.STOP:
            return done("interrupted")
        here = wall_debris.safe_stand(client, bounds)
        center, columns = _tile(bounds, record)
        blocks = _survey(client, center)
        candidates = []
        for x, z in columns:
            record["scanned"] += 1
            for y in range(center[1] + 3, center[1] - 4, -1):
                if (x, y, z) in blocks:
                    break  # Never consider a floor below the uppermost ground.
                pit = _pit(blocks, x, y, z)
                if pit and _inside(state, bounds, (x, y, z)):
                    depth, stands = pit
                    stands = [s for s in stands if _inside(state, bounds, s)]
                    if stands:
                        candidates.append(((x, y, z), depth, stands))
                    break
        if not candidates:
            return done("no eligible holes")
        counts = inventory.get_inventory(client)
        candidates.sort(key=lambda p: hypot(p[0][0] - here[0], p[0][2] - here[2]))
        for floor, depth, stands in candidates[:BATCH]:
            if record["filled"] + depth > BATCH:
                break
            item = next((i for i in FILL if counts.get(i, 0) >= depth), None)
            if not item:
                return done("needs carried fill")
            here = wall_debris.safe_stand(client, bounds)
            stand = min(stands, key=lambda s: hypot(s[0] - here[0], s[2] - here[2]))
            sx, sy, sz = stand
            if (_block(client, (sx, sy - 1, sz)) not in GROUND or _block(client, stand) not in AIR
                    or _block(client, (sx, sy + 1, sz)) not in AIR or _block(client, floor) not in AIR):
                record["skipped"] += 1
                continue
            if wall_debris.safe_stand(client, bounds) != here:
                return done("position changed")
            if stand != here and not wall_debris.walk(client, stand):
                return done("approach stopped")
            if wall_debris.safe_stand(client, bounds) != stand:
                return done("arrival unverified")
            if _clear(client, stand, floor) != depth:
                record["skipped"] += 1
                continue
            for remaining in range(depth, 0, -1):
                if not _place(client, state, bounds, stand, floor, item, remaining):
                    return done("placement unverified")
                record["filled"] += 1
                counts[item] -= 1
        return done("pass finished")
    except INTERRUPTS:
        raise
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, IndexError, AttributeError):
        return done("unsafe or unverified")
