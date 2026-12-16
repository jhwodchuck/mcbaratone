"""Bounded Overworld restocking for the shared Nether and End kit."""

from ..common.food_workstation import _fresh_safe_position
from ..common.inventory import count_item, select_item
from ..common.navigation import goto
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..common.tunnel_miner import IRON_TIER_PICKAXES, PICKAXE_RETURN_RESERVE
from ..common.tunnel_planner import STONE
from ..inventory_evidence import inventory_counts, observed_free_slots
from . import bow_kit, iron_stockpile, weapon_upkeep
from .armor_recovery import _home
from .pack_upkeep import _at_home


def _restock_tools(client, state, anchor):
    for family, item, cost, sticks, floor in (
        (weapon_upkeep.STRONG_SWORDS, weapon_upkeep.IRON_SWORD, 2, 1, weapon_upkeep.WORN_OUT_USES),
        (IRON_TIER_PICKAXES, iron_stockpile.IRON_PICKAXE, 3, 2, PICKAXE_RETURN_RESERVE),
    ):
        entries = weapon_upkeep.observed_entries(client)
        if entries is None:
            return
        if any(i["id"] in family and weapon_upkeep._durable(i, floor) for i in entries):
            continue
        iron = iron_stockpile.IRON_INGOT
        bow_kit._withdraw(client, state, anchor, iron, cost)
        if count_item(client, iron) < cost:
            continue
        bow_kit._ensure_sticks(client, state, anchor, sticks)
        if count_item(client, bow_kit.STICK) < sticks:
            continue
        bow_kit._craft(client, item, 1)
        after = weapon_upkeep.observed_entries(client)
        if not after or not any(i["id"] == item and weapon_upkeep._durable(i, floor) for i in after):
            return  # Do not repeat an uncertain craft.


def _read(client, route, **params):
    reply = client.transport.dispatch(route, params)
    if not isinstance(reply, dict):
        return {}
    data = reply.get("data", reply)
    for layer in (reply, data):
        if (not isinstance(layer, dict) or layer.get("success") is False
                or layer.get("error") or layer.get("status") == "error"):
            return {}
    return data


def _block(client, pos):
    return _read(client, "get_block", **dict(zip("xyz", pos)))


def _dry(client, pos):
    x, y, z = pos
    return (_block(client, (x, y - 1, z)).get("id") in STONE
            and all(_block(client, (x, h, z)).get("id") == "minecraft:air" for h in (y, y+1)))


def _footing(state):
    pos = state.get("block_position")
    if (state.get("dimension") not in ("minecraft:overworld", "overworld")
            or state.get("game_mode") != "survival" or state.get("is_dead") is not False
            or state.get("on_fire") is not False or state.get("eyes_in_water") is not False
            or state.get("is_on_ground") is not True or not isinstance(pos, dict)
            or type(state.get("health")) not in (int, float) or not 12 <= state["health"] <= 20
            or not all(type(pos.get(a)) is int or (type(pos.get(a)) is float and pos[a].is_integer())
                        for a in "xyz")):
        return None
    return tuple(int(pos[a]) for a in "xyz")


def _stand(client):
    state = _read(client, "get_state")
    if state.get("is_pathing") is not False or state.get("path_calculating") is not False:
        return None
    pos = _footing(state)
    return pos if pos and _dry(client, pos) else None


def _bank_path(client, start, pool):
    """Only short, level approaches with every step verified up to the dry bank."""
    x, y, z = pool
    sx, sy, sz = start
    if sy != y + 1:
        return None
    banks = [(x+1, sy, z), (x-1, sy, z), (x, sy, z+1), (x, sy, z-1)]
    for bx, _, bz in sorted(banks, key=lambda b: abs(b[0]-sx) + abs(b[2]-sz)):
        if abs(bx-sx) + abs(bz-sz) > 8:
            continue
        for order in ((0, 2), (2, 0)):
            path = [start]
            end = (bx, sy, bz)
            for axis in order:
                while path[-1][axis] != end[axis]:
                    step = list(path[-1])
                    step[axis] += 1 if end[axis] > step[axis] else -1
                    path.append(tuple(step))
            if all(_dry(client, step) for step in reversed(path)):
                return path
    return None


def _buckets(client):
    snapshot = client.transport.dispatch("get_inventory", {})
    free = observed_free_slots(snapshot)
    if free is None:
        return None
    counts = inventory_counts(snapshot)
    empty = counts.get("minecraft:bucket", 0)
    return empty, counts.get("minecraft:water_bucket", 0), free


def _fill_bucket(client, anchor=None):
    """Take one verified source from a replenishing pool without entering water."""
    before = _buckets(client)
    if not before or before[1] or not before[0] or (before[0] > 1 and not before[2]):
        return False
    caps = _read(client, "get_version").get("capabilities")
    if not isinstance(caps, dict) or caps.get("water_bucket_postconditions") is not True:
        return False
    start = _stand(client)
    if not start or (anchor is not None and not _at_home(start, anchor)):
        return False
    water = "minecraft:water"
    found = _read(client, "find_blocks", blocks=[water], radius=10, limit=128)
    if not isinstance(found.get('found'), list):
        return False
    cells = {(b["x"], b["y"], b["z"]) for b in found.get("found", [])
             if isinstance(b, dict) and b.get("block") == water and all(type(b.get(a)) is int for a in "xyz")}

    def source(pos):
        block = _block(client, pos)
        state = block.get("state")
        return block.get("id") == water and isinstance(state, dict) and str(state.get("level")) == "0"

    def pool(pos):
        x, y, z = pos
        adjacent = cells & {(x+1, y, z), (x-1, y, z), (x, y, z+1), (x, y, z-1)}
        return (len(adjacent) >= 2 and source(pos) and sum(map(source, adjacent)) >= 2
                and _block(client, (x, y-1, z)).get("id") in STONE)

    nearby = sorted((p for p in cells if p[1] == start[1]-1),
                    key=lambda p: (abs(p[0]-start[0]) + abs(p[2]-start[2]), p))
    for pos in nearby[:6]:
        if not pool(pos):
            continue
        path = _bank_path(client, start, pos)
        if not path:
            continue
        bank = path[-1]
        if anchor is not None and not all(_at_home(step, anchor) for step in path):
            continue
        if bank != start and not goto(client, *bank, timeout=15, tolerance=0.1, radius=0,
                                      route_guard=lambda live: _footing(live) in path):
            return False
        if _stand(client) != bank or not select_item(client, "minecraft:bucket", allow_swap=True):
            return False
        if _buckets(client) != before or not pool(pos) or _stand(client) != bank:
            return False
        # Never fall back to an unverified key pulse. The bridge checks ray,
        # reach, main hand and the exact fluid transition.
        reply = _read(client, "use_bucket", operation="pickup", **dict(zip("xyz", pos)))
        after = _buckets(client)
        return bool(reply.get("postcondition_verified") is True
                    and reply.get("bucket_effect_verified") is True and reply.get("water_source_observed") is False
                    and after and after[:2] == (before[0]-1, 1) and _stand(client) == bank)
    return False


def restock_expedition(client, state):
    """Improve the End kit locally without making it a portal prerequisite."""
    try:
        anchor = _home(state)
        if anchor is None or not _at_home(_fresh_safe_position(client, require_grounded=True), anchor):
            return
        _restock_tools(client, state, anchor)
        if any(bow_kit.kit_needs(client, state, arrow_min=32)):
            bow_kit.run_bow_kit(client, state, expedition=True)
        _fill_bucket(client, anchor)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"  Expedition restock incomplete: {exc}")
