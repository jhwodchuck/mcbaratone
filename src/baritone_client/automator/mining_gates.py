"""Return the first failed departure check from the same observations used for scheduling."""

from __future__ import annotations

import time


def departure_stock(client, state, signals, *, require_pickaxe=True) -> tuple[int | None, str]:
    """Return validated iron stock or a stable explanation for both trips.

    Mining prep is what makes the iron pickaxe, so it must not wait for one.
    """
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
        if require_pickaxe and not has_usable(picks, "pickaxe"):
            return None, "missing_usable_pickaxe"
        failed = "stock_unverified"
        carried = sum(i["count"] for i in slots if i["id"] in (trips.IRON_INGOT, trips.RAW_IRON))
        return carried + trips.banked_iron(client, state), ""
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None, failed


def repair_quota(client, state, raw, normal):
    """Return with enough iron for an outstanding expedition repair first."""
    if not _repairing(state):
        return normal
    from .pearl_armor_kit import gaps
    from .iron_stockpile import _count, IRON_INGOT

    missing = gaps(client)
    if missing:
        short = sum(missing.values()) - _count(client, IRON_INGOT) - raw
        if short > 0:
            return min(normal, short)
    return normal


def refill_target(state):
    """Reserve iron for active machine builds, without moving the gold threshold."""
    from ..common.material_needs import iron_goal
    from .iron_stockpile import LOW_STOCK, TARGET_STOCK

    from .armor_upkeep import FULL_SET_IRON
    floor = 2 * FULL_SET_IRON if _repairing(state) else LOW_STOCK
    return max(floor, min(iron_goal(state), TARGET_STOCK))


def _repairing(state):
    from .pearl_armor import needs_resupply
    from .blaze_resupply import pending

    return needs_resupply(state) and not pending(state)


def pending_iron(state, now):
    """Only defer a refill for a recent, bounded batch. Never spend predicted ingots."""
    from . import blueprint, furnace_bank
    from .iron_stockpile import RAW_IRON

    if not furnace_bank.built(state):
        return 0
    bank = state.custom_data[furnace_bank.KEY]
    seen = bank.get("last_tended")
    slots = bank.get("furnaces")
    if not isinstance(slots, dict) or type(seen) not in (int, float) or not 0 <= now - seen <= 900:
        return 0
    origin = blueprint.origin_of(state, furnace_bank.KEY)
    pending = 0
    for pos in furnace_bank.furnaces(origin):
        row = slots.get(",".join(map(str, pos)))
        if not isinstance(row, dict) or row.get("item") != RAW_IRON:
            continue
        n, ready = row.get("count"), row.get("ready_at")
        # One stack takes at most 640 seconds. Exclude unfuelled backoff
        # and let collection run for a minute before resuming mining.
        if (type(n) is int and 0 < n <= 64 and type(ready) in (float, int)
                and seen <= ready <= seen + 640 and now <= ready + 60):
            pending += n
    return pending


def mining_offer(client, state, current, cooldown_ready, stock, reasons):
    """Choose once from the same policy at selection and dispatch."""
    from . import iron_stockpile as trips
    from .local_opportunity import LocalOpportunity, OpportunityKind

    rec = trips._record(state)
    iron = OpportunityKind.IRON_REFILL
    gold = OpportunityKind.GOLD_TRIP
    iron_ready = current >= float(rec.get("next_trip", 0) or 0) and (
        cooldown_ready is None or cooldown_ready(iron, current))
    gold_ready = current >= trips._gold_not_before(rec) and (
        cooldown_ready is None or cooldown_ready(gold, current))
    if not iron_ready:
        reasons[iron.value] = "cooldown"
    if not gold_ready:
        reasons[gold.value] = "cooldown"
    if stock is None:
        return None
    target = refill_target(state)
    if iron_ready and stock >= target:
        reasons[iron.value] = "stock_met"
    if gold_ready and _repairing(state):
        reasons[gold.value] = "armor_resupply"
        gold_ready = False
    if gold_ready:
        blocker = ("iron_refill_required" if stock < trips.IRON_PICKAXE_MIN_INGOTS else
                   trips._gold_blocker(client, state, reserve=stock < trips.LOW_STOCK))
        if not blocker:
            if iron_ready and stock < target:
                reasons[iron.value] = "gold_kit_ready"
            return LocalOpportunity(gold, trips.GOLD_TRIP_SCORE, trips.GOLD_TRIP_REASON,
                                    target_item="minecraft:raw_gold")
        reasons[gold.value] = blocker
    if iron_ready and stock < target:
        from .pearl_armor_kit import batch_due

        if _repairing(state) and batch_due(state, current) is not None:
            reasons[iron.value] = "armor_iron_processing"
            return None
        pending = pending_iron(state, current)
        if stock + pending >= target:
            reasons[iron.value] = "iron_processing"
            return None
        return LocalOpportunity(iron, trips.IRON_REFILL_SCORE, f"iron stock {stock} is below {target}",
                                target_item=trips.RAW_IRON)
    return None
