"""Bounded Overworld restocking for the shared Nether and End kit."""

from ..common.food_workstation import _fresh_safe_position
from ..common.inventory import count_item, select_item
from ..common.navigation import goto
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..common.tunnel_miner import IRON_TIER_PICKAXES, PICKAXE_RETURN_RESERVE
from ..common.water_bucket_actions import use_water_bucket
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


def _fill_bucket(client):
    """Use a replenishing pool, leaving isolated irrigation sources alone."""
    if count_item(client, "minecraft:water_bucket") or not count_item(client, "minecraft:bucket"):
        return False
    water = "minecraft:water"
    found = client.transport.dispatch("find_blocks", {"blocks": [water], "radius": 16, "limit": 128})
    cells = {(b["x"], b["y"], b["z"]): b.get("distance", 0)
             for b in found.get("found", []) if b.get("block") == water}

    def source(pos):
        block = client.transport.dispatch("get_block", dict(zip("xyz", pos)))
        return block.get("id") == water and str(block.get("state", {}).get("level")) == "0"

    def neighbors(x, y, z):
        return cells.keys() & {(x+1, y, z), (x-1, y, z), (x, y, z+1), (x, y, z-1)}

    pools = [pos for pos in cells if len(neighbors(*pos)) >= 2]
    for pos in sorted(pools, key=cells.get)[:4]:
        adjacent = neighbors(*pos)
        if not source(pos) or sum(map(source, adjacent)) < 2:
            continue
        if not goto(client, *pos, timeout=30, tolerance=3.5, radius=3):
            return False
        if not source(pos) or sum(map(source, adjacent)) < 2:
            return False
        if not select_item(client, "minecraft:bucket", allow_swap=True):
            return False
        return (use_water_bucket(client, *pos, "pickup", legacy_aim=tuple(n + 0.5 for n in pos))
                and count_item(client, "minecraft:water_bucket") >= 1)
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
        _fill_bucket(client)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"  Expedition restock incomplete: {exc}")
