"""Short, daylight soil collection on a natural bank outside the base."""

import math
import time

from ..common.combat_action import exclusive_combat_action
from ..common.path_lighting import INTERRUPTS, _read
from ..inventory_evidence import observed_free_slots
from ..observability import emit_diagnostic
from . import wall_debris as yard

GRASS = "minecraft:grass_block"
DIRT = "minecraft:dirt"
AIR = "minecraft:air"


def _outside(state, cell):
    ring = state.custom_data.get("base_wall", {}).get("ring")
    bounds = yard.wall_bounds(state)
    if (not bounds or not isinstance(ring, list) or len(ring) != 4
            or any(type(n) is not int for n in ring)):
        return False
    x, _, z = cell
    # Respect both the checkpointed wall and a newly expanded lit zone.
    for left, front, right, back in (ring, bounds[:4]):
        if left >= right or front >= back or (left-2 <= x <= right+2 and front-2 <= z <= back+2):
            return False
    return not yard.protected(state, cell)


def _spots(client, state, here):
    rows = _read(client, "get_view", radius=24)["voxels"]
    blocks = {(b["x"], b["y"], b["z"]): b["id"] for b in rows}
    for cell in sorted((p for p, b in blocks.items() if b == GRASS), key=lambda p: math.dist(p, here)):
        x, y, z = cell
        if (math.dist(cell, here) > 22 or abs(y - here[1]) > 10 or (x, y+1, z) in blocks
                or blocks.get((x, y-1, z)) != DIRT or not _outside(state, cell)):
            continue
        for dx, dz in yard.SIDES:
            stand = x+dx, y, z+dz
            if (stand not in blocks and (x+dx, y+1, z+dz) not in blocks
                    and blocks.get((x+dx, y-1, z+dz)) == GRASS and _outside(state, stand)):
                yield cell, stand


def _safe_cut(client, state, cell, stand):
    x, y, z = cell
    sx, sy, sz = stand
    block = yard._block
    return (sy == y and abs(sx-x) + abs(sz-z) == 1 and _outside(state, cell)
            and _outside(state, stand) and block(client, (sx, y-1, sz)) == GRASS
            and block(client, stand) == AIR and block(client, (sx, y+1, sz)) == AIR
            and block(client, (x, y-1, z)) == DIRT and block(client, (x, y+1, z)) == AIR
            and all(block(client, (x+dx, y, z+dz)) in (AIR, DIRT, GRASS) for dx, dz in yard.SIDES)
            and block(client, cell) == GRASS)


def ready(client):
    try:
        live = _read(client, "get_state")
    except INTERRUPTS:
        raise
    except Exception:
        return False
    return (yard._day(live) and live.get("game_mode") == "survival"
            and type(live.get("armor_points")) is int and live["armor_points"] >= 10
            and live["world_time"] % 24000 < 9500)


def _soil(client):
    raw = _read(client, "get_inventory")
    if (observed_free_slots(raw) or 0) < 1:
        raise ValueError("no verified pickup room")
    return sum(s["count"] for s in raw["inventory"] if s["id"] == DIRT)


def gather(client, state, wanted):
    """Trim at most four grass lips, never a floor. Count only observed pickups."""
    gained = 0
    reason = "no safe soil"
    try:
        deadline = time.monotonic() + 45
        start = None
        for _ in range(min(4, wanted)):
            if not ready(client) or time.monotonic() >= deadline:
                reason = "armor, daylight or time limit"
                break
            here = yard.safe_stand(client, None)
            start = start or here
            before = _soil(client)
            spots = _spots(client, state, here)
            pair = next((p for _, p in zip(range(4), spots)
                         if math.dist(p[1], start) <= 23 and _safe_cut(client, state, *p)), None)
            if pair is None:
                break
            cell, stand = pair
            if stand != here and not yard.walk(client, stand):
                reason = "soil approach failed"
                break
            with exclusive_combat_action(client, blocking=False) as owned:
                if (not owned or time.monotonic() >= deadline or not ready(client)
                        or _soil(client) != before or not _safe_cut(client, state, cell, stand)
                        or yard.safe_stand(client, None) != stand
                        or not yard._dig(client, cell, GRASS, stand, None)):
                    reason = "soil dig unsafe or unverified"
                    break
            for _ in range(6):
                time.sleep(0.2)
                if _soil(client) == before + 1:
                    break
            else:
                reason = "soil pickup unverified"
                break
            gained += 1
            reason = "soil collected"
            if not ready(client) or yard.safe_stand(client, None) != stand:
                reason = "unsafe after pickup"
                break
    except INTERRUPTS:
        raise
    except Exception:
        reason = "soil observation unavailable"
    emit_diagnostic("farm_soil", gathered=gained, requested=wanted, reason=reason)
    return gained if reason == "soil collected" else 0


def return_home(client, state):
    """Avoid waiting at a damaged plot. Keep navigation defense enabled."""
    from ..common.food_supply import _base_anchor
    from ..common.path_traffic import walking_cell
    from ..common.food_workstation import _near_home

    try:
        anchor = _base_anchor(state)
        live = _read(client, "get_state")
        here = walking_cell(live)
        if not anchor or not here or _near_home(here, anchor) or not yard._idle(live):
            return
        reached = yard.walk(client, anchor, radius=3, timeout=40, route_guard=lambda s: (
            s.get("dimension") == "minecraft:overworld" and s.get("is_dead") is False
            and s.get("on_fire") is False and s.get("eyes_in_water") is False))
        after = walking_cell(_read(client, "get_state"))
        emit_diagnostic("farm_return", arrived=bool(reached and after and _near_home(after, anchor)))
    except INTERRUPTS:
        raise
    except Exception:
        emit_diagnostic("farm_return", arrived=False)
