"""Return the first failed departure check from the same observations used for scheduling."""

from __future__ import annotations

import time


def departure_stock(client, state, signals) -> tuple[int | None, str]:
    """Return validated iron stock or a stable explanation for both trips."""
    from ..common.tunnel_miner import TunnelMiner, IRON_TIER_PICKAXES
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..inventory_evidence import _carried_slots
    from . import iron_stockpile as trips
    from .weapon_upkeep import has_usable

    if signals is not None:
        if not getattr(signals, "observed", True):
            return None, "signals_unavailable"
        if not getattr(signals, "entities_observed", True):
            return None, "entities_unavailable"
        if float(getattr(signals, "health", 0.0) or 0.0) < trips.HEALTH_MIN:
            return None, "low_health"
        if int(getattr(signals, "nearby_hostiles", 0) or 0) > 0:
            return None, "nearby_hostiles"
    failed = "state_unverified"
    try:
        guard = TunnelMiner(client, surface_y=0, deadline=time.monotonic())
        live = guard.state()
        if live["is_dead"]:
            return None, "dead"
        if live.get("dimension") not in ("minecraft:overworld", "overworld"):
            return None, "outside_overworld"
        if live["health"] < trips.HEALTH_MIN:
            return None, "low_health"
        if int(live.get("food_level", live.get("food", 0)) or 0) < trips.FOOD_MIN:
            return None, "low_food"
        if trips._night(live):
            return None, "night"
        failed = "entities_unavailable"
        if signals is None and guard.hostiles(live):
            return None, "nearby_hostiles"
        failed = "inventory_unverified"
        slots = _carried_slots(client.transport.dispatch("get_inventory", {}))
        if slots is None:
            return None, failed
        tools = [i for i in slots if i["count"] and type(i.get("max_damage")) is int
                 and type(i.get("damage")) is int and 0 <= i["damage"] < i["max_damage"]]
        picks = [i for i in tools if i["id"] in IRON_TIER_PICKAXES or i["id"] == "minecraft:stone_pickaxe"]
        if not has_usable(tools, "weapon"):
            return None, "missing_usable_weapon"
        if not has_usable(picks, "pickaxe"):
            return None, "missing_usable_pickaxe"
        failed = "stock_unverified"
        carried = sum(i["count"] for i in slots if i["id"] in (trips.IRON_INGOT, trips.RAW_IRON))
        return carried + trips.banked_iron(client, state), ""
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None, failed
