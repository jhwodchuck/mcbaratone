"""Small daylight charcoal batches without native unrestricted tree mining.

Live A1 2026-12-10: no trunk stood within 43 m of home, the five at 43-48 m
were all on a hill or in a hollow outside the height band, and the search
stopped at its 100-log limit. 112 trees stood 48-64 m away, 12 of them in
band. Every iron trip waited on torches. The reach is now 64 m, and
``home_grove`` plants saplings so wood regrows near home.
"""

import math
import time

from ..common.home_surface import protect_home_route


GROUND = {"minecraft:dirt", "minecraft:grass_block", "minecraft:podzol", "minecraft:coarse_dirt"}
AIR = {"minecraft:air", "minecraft:cave_air"}
FOOT_SPACE = AIR | {"minecraft:leaf_litter", "minecraft:short_grass", "minecraft:fern"}
#: How far from home a trunk may stand, and how many logs one search reads.
REACH = 64
LOG_LIMIT = 1000
#: A trunk's base must sit this close to home's height: a hillside or a
#: hollow is a climb or a drop the harvest trip should not take.
BAND_BELOW, BAND_ABOVE = 2, 4
# Harvest existing trees farther uphill without expanding the planting zone.
HARVEST_ABOVE = 6


def _safe(client, anchor):
    from ..common.combat import scan_for_threats

    live = client.transport.dispatch("get_state", {})
    position = live.get("block_position", live.get("position", {}))
    xyz = tuple(float(position[a]) for a in ("x", "y", "z"))
    health = float(live.get("health", 0))
    return (
        live.get("is_dead") is False and live.get("success") is not False
        and str(live.get("status", "")).lower() != "error"
        and "overworld" in str(live.get("dimension", ""))
        and math.isfinite(health) and health >= 18
        and int(live.get("food_level", live.get("food", 0))) >= 14
        and int(live.get("world_time", 11000)) % 24000 < 11000
        and all(math.isfinite(v) for v in xyz)
        and math.dist(xyz, anchor) <= REACH
        and not scan_for_threats(client, radius=16, raise_on_error=True, player_state=live)
    )


def _block(client, cell):
    return client.transport.dispatch("get_block", dict(zip(("x", "y", "z"), cell))).get("id", "")


def _replant_kinds(log):
    """Saplings that regrow ``log``'s trunk alone: its own kind first, then any.

    Dark oak and pale oak need four saplings in a square, and mangroves grow
    from propagules, so those trunks take any single-tree kind instead.
    """
    from .home_grove import SAPLINGS

    own = log.replace("_log", "_sapling")
    return ((own,) if own in SAPLINGS else ()) + tuple(kind for kind in SAPLINGS if kind != own)


@protect_home_route(surface_work=True, safe_movement=True)
def _travel(client, x, y, z):
    from ..common.navigation import goto

    return goto(client, x, y, z, timeout=45, tolerance=1.25)


def _break_log(client, cell, log, anchor):
    """A dig acknowledgement starts progressive mining; it is not removal."""
    client.transport.dispatch("dig_block", dict(zip(("x", "y", "z"), cell), max_ticks=200))
    deadline = time.monotonic() + 11.0
    removed = False
    try:
        for _ in range(44):
            time.sleep(0.25)
            observed = _block(client, cell)
            if observed in AIR:
                removed = True
                return True
            if observed != log or time.monotonic() >= deadline or not _safe(client, anchor):
                break
    finally:
        if not removed:
            client.transport.dispatch("stop", {})
    return False


def gather_charcoal_logs(client, state, wanted, anchor):
    """Harvest at most one observed trunk and return toward the saved home.

    Natural ground, a vertical trunk, and matching leaves identify a tree.
    Every dig retains real ray validation; failures cool down that candidate.
    Temporary travel settings are restored only after a verified stop.
    """
    from ..common.inventory import count_item, select_item
    from ..common.resources import LOG_TO_PLANKS
    from ..common.harness_ops import place_block_exact
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    if anchor is None or getattr(client, "_protected_home_anchor", None) is None:
        return 0
    anchor = tuple(client._protected_home_anchor)  # a lighting-zone centre is not home
    rec = state.custom_data.setdefault("charcoal_wood", {})
    blocked = rec.setdefault("rejected_until", {})
    now = time.time()
    blocked_keys = list(blocked)
    for key in blocked_keys:
        if blocked[key] <= now:
            blocked.pop(key)
    moved = False
    gained = 0
    try:
        if not _safe(client, anchor):
            return 0
        found = client.transport.dispatch("find_blocks", {
            "blocks": list(LOG_TO_PLANKS), "radius": REACH, "limit": LOG_LIMIT,
        }).get("found", [])
        candidates = sorted(found, key=lambda row: (row.get("distance", float("inf")), row["y"]))
        for row in candidates:
            x, y, z = (int(row[a]) for a in ("x", "y", "z"))
            key = f"{x},{y},{z}"
            if (key in blocked or math.hypot(x - anchor[0], z - anchor[2]) <= 10
                    or math.dist((x, y, z), anchor) > REACH
                    or not anchor[1] - BAND_BELOW <= y <= anchor[1] + HARVEST_ABOVE):
                continue
            log = _block(client, (x, y, z))
            if log not in LOG_TO_PLANKS or _block(client, (x, y - 1, z)) not in GROUND:
                continue
            trunk = [(x, y + dy, z) for dy in range(6) if _block(client, (x, y + dy, z)) == log]
            leaves = log.replace("_log", "_leaves")
            if len(trunk) < 3 or not any(_block(client, (x + dx, y + 4, z + dz)) == leaves
                                        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))):
                continue
            stands = [(x + dx, y, z + dz) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))
                      if _block(client, (x + dx, y - 1, z + dz)) in GROUND
                      and _block(client, (x + dx, y, z + dz)) in FOOT_SPACE
                      and _block(client, (x + dx, y + 1, z + dz)) in AIR]
            stands = [p for p in stands if math.dist(p, anchor) <= REACH]
            if not stands:
                continue
            blocked[key] = now + 1200
            moved = True
            kinds = _replant_kinds(log)
            if not any(count_item(client, kind) > 0 for kind in kinds):
                # Iron prep banks saplings as clutter, so a harvest starts
                # without one. Live A1 2026-12-10: seven were banked a minute
                # before the first 63 m trunk fell, and it was not replanted.
                from .home_grove import fetch_saplings

                fetch_saplings(client, state, anchor, 1, kinds)
            if not _safe(client, anchor) or not _travel(client, *stands[0]):
                return 0
            before = count_item(client, log)
            for cell in trunk[:min(6, max(1, int(wanted)))]:
                if not _safe(client, anchor) or _block(client, cell) != log:
                    break
                for axe in ("minecraft:iron_axe", "minecraft:stone_axe", "minecraft:wooden_axe"):
                    if count_item(client, axe) > 0:
                        select_item(client, axe, allow_swap=True)
                        break
                if not _break_log(client, cell, log, anchor):
                    break
            if _block(client, (x, y, z)) in AIR and _safe(client, anchor):
                _travel(client, x, y, z)  # collect drops on the verified former trunk floor
                time.sleep(0.75)
                sapling = next((kind for kind in kinds if count_item(client, kind) > 0), None)
                if sapling is None:
                    print(f"CHARCOAL WOOD: no sapling to replant the felled trunk at {(x, y, z)}")
                elif (place_block_exact(client, x, y, z, sapling, allow_break=False)
                      and _block(client, (x, y, z)) == sapling):
                    rec["replanted"] = int(rec.get("replanted", 0)) + 1
                    print(f"CHARCOAL WOOD: replanted {sapling} at {(x, y, z)}")
            gained = max(0, count_item(client, log) - before)
            rec["logs_harvested"] = int(rec.get("logs_harvested", 0)) + gained
            return gained
        print(f"CHARCOAL WOOD: no natural trunk 10-{REACH} blocks from home near its height ({len(candidates)} log(s) seen)")
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"CHARCOAL WOOD: bounded harvest stopped ({exc})")
    finally:
        if moved:
            try:
                if not client.transport.dispatch("get_state", {}).get("is_dead", True):
                    _travel(client, *anchor)
            except Exception as exc:
                print(f"CHARCOAL WOOD: return could not be verified ({exc})")
    return gained
