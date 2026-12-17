"""Verify or extend a low Enderman canopy. Only short grass may be cleared."""

from contextlib import contextmanager
from math import hypot
import time

from ..observability import emit_diagnostic
from . import home_surface, inventory, navigation
from .combat_action import exclusive_combat_action
from .defense import assess_threats, normalize_entity_type
from .path_lighting import INTERRUPTS, _read
from .path_traffic import walking_cell
from .tunnel_travel_defense import _snapshot_failure

MATERIALS = ("minecraft:cobblestone", "minecraft:cobbled_deepslate", "minecraft:stone",
             "minecraft:andesite", "minecraft:diorite", "minecraft:granite")
ROOF = set(MATERIALS) | {"minecraft:deepslate", "minecraft:dirt", "minecraft:grass_block",
                          "minecraft:sandstone", "minecraft:stone_bricks", "minecraft:oak_planks"}
GROUND = (ROOF - {"minecraft:stone_bricks", "minecraft:oak_planks"}) | {
    "minecraft:podzol", "minecraft:sand", "minecraft:red_sand"}
SOLID = GROUND | ROOF
AIR = {"minecraft:air", "minecraft:cave_air"}


def _point(p):
    if isinstance(p, (tuple, list)) and len(p) == 3 and all(type(n) is int for n in p):
        return tuple(p)
    return None


def saved_center(state):
    plan = state.custom_data.get("pearl_shelter")
    return _point(plan.get("center")) if isinstance(plan, dict) else None


def _view(client, radius):
    blocks = {}
    rows = _read(client, "get_view", radius=radius)["voxels"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty view")
    for row in rows:
        p = _point([row[k] for k in "xyz"])
        if not p or p in blocks or not isinstance(row["id"], str) or row.get("loaded") is False:
            raise ValueError("invalid view")
        blocks[p] = row["id"]
    return blocks


def _square(center):
    x, y, z = center
    for i in range(-2, 3):
        for j in range(-2, 3):
            yield x + i, y, z + j


def _clear(blocks, center, floors):
    # Positive floor evidence in every column proves the footprint is in view.
    # The bridge omits air from its dense scan.
    return all(blocks.get((x, y - 1, z)) in floors and (x, y, z) not in blocks
               and (x, y + 1, z) not in blocks for x, y, z in _square(center))


def _complete(blocks, center):
    return _clear(blocks, center, SOLID) and all(
        blocks.get((x, y + 2, z)) in ROOF for x, y, z in _square(center))


def _here(client):
    live = _read(client, "get_state")
    if live.get("is_pathing") is False:
        return walking_cell(live)
    return None


def covered(client, center):
    """Combat requires a fresh 5x5 roof and the bot standing in its center."""
    try:
        center = _point(center)
        return bool(center and _here(client) == center and _complete(_view(client, 3), center))
    except INTERRUPTS:
        raise
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError):
        return False


def _build_plan(center):
    x, y, z = center
    # Step outside the footprint raises eye level above the second pillar
    # block. The bridge must see the clicked face, including for the cap.
    yield (x - 3, y, z - 1), "up", (x - 2, y, z - 1)
    for h in range(3):
        stand = (x - 3, y + 1, z - 1) if h == 2 else (x - 2, y, z - 2)
        yield (x - 3, y + h, z - 2), "up", stand
    for row in range(5):
        for col in range(5):
            xx = x - 2 + col if row % 2 == 0 else x + 2 - col
            zz = z - 2 + row
            face = "east" if row == 0 else "south"
            yield (xx, y + 2, zz), face, (xx, y, zz)


def _grass(blocks, center):
    x, y, z = center
    footprint = [*_square(center), (x - 3, y, z - 1), (x - 3, y, z - 2)]
    if not all(blocks.get((i, y - 1, j)) == "minecraft:grass_block" for i, _, j in footprint):
        return []
    return [p for p in footprint if blocks.get(p) == "minecraft:short_grass"]


def _trim(client, center, target):
    x, y, z = target
    # The two support cells can be just beyond reach from the center.
    stand = center if x >= center[0] - 2 else (x + 1, y, z)
    if not _stand(client, stand):
        return False
    with exclusive_combat_action(client, blocking=False) as owned:
        if not owned or not _safe(client, stand):
            return False
        live = _read(client, "get_state")
        pos = live["position"]
        if (walking_cell(live) != stand or live.get("is_pathing") is not False
                or not hypot(pos["x"] - x - .5, pos["y"] + 1.62 - y - .5, pos["z"] - z - .5) <= 4.5
                or _block(client, (x, y - 1, z)) != "minecraft:grass_block"
                or _block(client, target) != "minecraft:short_grass"):
            return False
        # One swing, never a held dig. Verify air instead of trusting the ACK.
        client.transport.dispatch("attack_block", {"x": x, "y": y, "z": z})
        for _ in range(4):
            time.sleep(.07)
            actual = _block(client, target)
            if actual != "minecraft:short_grass":
                return actual in AIR
        return False


def _available(blocks, center, resume):
    x, y, z = center
    if not _clear(blocks, center, GROUND):
        return False
    if any(blocks.get((x - 3, y - 1, zz)) not in GROUND for zz in (z - 1, z - 2)):
        return False
    if any((x - 3, y + h, z - 1) in blocks for h in (1, 2)):
        return False
    return all(p not in blocks or (resume and blocks[p] in MATERIALS)
               for p, _, _ in _build_plan(center))


def _safe(client, stand):
    frame = _read(client, "get_combat_snapshot", radius=12)
    if (frame.get("radius") != 12 or frame.get("serialization_errors")
            or _snapshot_failure(frame, stand, stand, None)):
        return False
    player, entities = frame["player"], frame["entities"]
    return (player["health"] >= 16 and player["is_on_ground"] and player["food_level"] >= 12
            and player.get("is_pathing") is False and player.get("path_calculating") is False
            and player.get("is_using_item") is False and player.get("has_gui") is False
            and player["screen"] == "none" and player["on_fire"] is False and player["eyes_in_water"] is False
            and tuple(player["block_position"][k] for k in "xyz") == stand
            and not any(normalize_entity_type(e["type"]) == "player" for e in entities)
            and not assess_threats(entities, player))


def _block(client, cell):
    x, y, z = cell
    data = _read(client, "get_block", x=x, y=y, z=z)
    if data.get("loaded") is not True:
        raise ValueError("unloaded block")
    return data["id"]


def _place(client, target, face, stand, item):
    x, y, z = target
    support = x - int(face == "east"), y - int(face == "up"), z - int(face == "south")
    with exclusive_combat_action(client, blocking=False) as owned:
        # Recheck on arrival before changing equipment, then again after selection.
        if not owned or _here(client) != stand or not _safe(client, stand):
            return False
        if not inventory.select_item(client, item, allow_swap=True):
            return False
        if (_here(client) != stand or not _safe(client, stand)
                or _block(client, support) not in GROUND or _block(client, target) not in AIR):
            return False
        _read(client, "place_block", x=x, y=y, z=z, block=item, expected_item=item, support_face=face)
        return _block(client, target) == item


@contextmanager
def movement_guard(client):
    """Keep Baritone from digging or scaffolding between placement stands."""
    if not home_surface.restore_owed_home_route_settings(client):
        raise ValueError("pending movement settings")
    restore = {}
    try:
        for key in ("allowBreak", "allowPlace"):
            value = home_surface._read_route_setting(client, key)
            if value not in ("true", "false"):
                raise ValueError("unverified movement settings")
            if value == "true":
                restore[key] = value
                home_surface._write_route_setting(client, key, "false")
        yield
    finally:
        if restore:
            home_surface._owe(client, restore)
            if not home_surface.restore_owed_home_route_settings(client):
                emit_diagnostic("pearl_shelter", reason="movement_restore_deferred")


def _stand(client, target):
    if _here(client) == target:
        return True
    if not navigation.goto(client, *target, timeout=12, check_interval=0.15, tolerance=0.1):
        return False
    # Exact block arrival can precede landing on the raised step.
    for attempt in range(5):
        if attempt:
            time.sleep(0.1)
        here = _here(client)
        if here is not None:
            return here == target
    return False


def _choose(blocks, center, saved, home):
    x, y, z = center
    options = sorted(((x + i, y, z + j) for i in range(-3, 4) for j in range(-3, 4)),
                     key=lambda p: (p != saved, abs(p[0] - x) + abs(p[2] - z)))
    for p in options:
        if _complete(blocks, p):
            return p, [], []
    best = None
    for p in options:
        if home and hypot(p[0] - home[0], p[2] - home[2]) <= home_surface.HOME_RADIUS + 4:
            continue
        grass = _grass(blocks, p)
        clear = blocks.copy() if grass else blocks
        for cell in grass:
            del clear[cell]
        if _available(clear, p, p == saved):
            if best is None or len(grass) < len(best[2]):
                best = p, [step for step in _build_plan(p) if step[0] not in clear], grass
            if p == saved or not grass:
                break
    return best or (None, [], [])


def prepare(client, state, center):
    """Return only a physically occupied, freshly verified refuge."""
    placed = trimmed = 0

    def stop(reason):
        emit_diagnostic("pearl_shelter", reason=reason, position=center, placed=placed, trimmed=trimmed)
        return None

    try:
        center = _point(center)
        here = _here(client)
        if not center or not here or max(abs(a - b) for a, b in zip(center, here)) > 3:
            return stop("outside_site")
        home = getattr(client, "_protected_home_anchor", None) or state.custom_data.get("base_location")
        center, plan, grass = _choose(_view(client, 9), center, saved_center(state), home)
        if not center:
            return stop("no_clear_site")
        if plan or grass:
            counts = inventory.get_inventory(client)
            if sum(counts.get(item, 0) for item in MATERIALS) < len(plan):
                return stop("insufficient_blocks")
            if not _safe(client, here):
                return stop("unsafe_site")
        state.custom_data["pearl_shelter"] = {"center": list(center), "complete": False}
        if plan or grass or here != center:
            with movement_guard(client):
                for cell in grass:
                    if not _trim(client, center, cell):
                        return stop("grass_unverified")
                    trimmed += 1
                for target, face, stand in plan:
                    item = next(i for i in MATERIALS if counts.get(i, 0) > 0)
                    if not _stand(client, stand):
                        return stop("stand_unreachable")
                    if not _place(client, target, face, stand, item):
                        return stop("placement_unverified")
                    counts[item] -= 1
                    placed += 1
                if not _stand(client, center):
                    return stop("center_unreachable")
        if not covered(client, center):
            return stop("cover_unverified")
        state.custom_data["pearl_shelter"] = {"center": list(center), "complete": True}
        emit_diagnostic("pearl_shelter", reason="built" if placed else "reused", position=center, placed=placed, trimmed=trimmed)
        return center
    except INTERRUPTS:
        raise
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError):
        return stop("observation_failed")
