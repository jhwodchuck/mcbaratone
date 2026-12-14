"""Fetch equipment stock only while safely at home, with observed receipts."""

from __future__ import annotations

import time
from typing import Any

from ..common.copper import COPPER, COPPER_RECIPES, IRON, STOCK_CAP
from ..common.inventory import get_equipped_armor
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from . import armor_recovery, pack_upkeep, weapon_upkeep
from .local_opportunity import LocalOpportunity, OpportunityKind

OVERWORLD = "minecraft:overworld"
RETRY_KEY = "copper_restock"


def _target(client: Any, state: Any, anchor) -> int:
    """A catalog hint can justify a trip, never a craft or a successful transfer."""
    from .armor_upkeep import ARMOR_PLAN, in_freezing_biome

    stored = pack_upkeep.home_stock(client, state, anchor, COPPER)
    if stored <= 0:
        return 0
    entries = weapon_upkeep.observed_entries(client)
    if entries is None:
        return 0
    carried = weapon_upkeep._amount(entries, COPPER)
    iron = weapon_upkeep._amount(entries, IRON)
    available = min(STOCK_CAP, stored + carried)
    if (available <= iron or carried >= available
            or stored + carried <= iron + pack_upkeep.home_stock(client, state, anchor, IRON)):
        return 0
    worn = get_equipped_armor(client)
    if in_freezing_biome(client) and worn.get("boots") != "minecraft:leather_boots":
        return 0
    projected = entries + [{"id": COPPER, "count": available - carried}]
    recipes = weapon_upkeep._kit_recipes(projected)
    if len(worn) == 4 and weapon_upkeep._sword_target(projected) == weapon_upkeep.COPPER_SWORD:
        if weapon_upkeep.COPPER_SWORD not in recipes:
            recipes.append(weapon_upkeep.COPPER_SWORD)
    costs = [sum(item == COPPER for item, _ in COPPER_RECIPES[recipe])
             for recipe in recipes if recipe in COPPER_RECIPES]
    for piece, cost in ARMOR_PLAN:
        slot = piece.rsplit("_", 1)[-1]
        if slot not in worn and not any(i["id"] in armor_recovery.SLOT_ITEMS[slot] for i in entries):
            costs.append(cost)
    # Keep enough to stay above the carried iron count through the last
    # planned craft. Withdrawals use an absolute target, bounded to a stack.
    target = spent = 0
    for cost in costs:
        wanted = spent + max(cost, iron + 1)
        if wanted <= available:
            target = wanted
            spent += cost
    return target if target > carried else 0


def restock_opportunity(client: Any, state: Any, signals: Any):
    if (not getattr(signals, "safe_for_local_work", False)
            or getattr(signals, "dimension", "") != OVERWORLD
            or getattr(signals, "nearby_hostiles", 0)
            or not getattr(state, "checkpoint_dir", None)
            or not armor_recovery._ready(state, RETRY_KEY, armor_recovery.STORAGE_INTERVAL, time.time())):
        return None
    anchor = armor_recovery._home(state)
    if not anchor or not pack_upkeep._at_home(getattr(signals, "position", None), anchor):
        return None
    try:
        target = _target(client, state, anchor)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except (TypeError, ValueError, KeyError):
        return None
    if target:
        return LocalOpportunity(OpportunityKind.ARMOR_UPKEEP, 195,
                                "surplus copper for missing equipment at home",
                                location=anchor, target_item=COPPER)
    return None


def restock(client: Any, state: Any):
    from ..common.chest_pairs import _data
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.inventory import count_item
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    try:
        anchor = armor_recovery._home(state)
        live = _data(client.transport.dispatch("get_state", {}))
        position = live.get("block_position") or {}
        if (not anchor or live.get("dimension") != OVERWORLD or live.get("is_dead") is not False
                or live.get("is_on_ground") is not True or live.get("is_pathing") is not False
                or live.get("health", 0) < 16 or live.get("food_level", 0) < 14
                or not pack_upkeep._at_home([position.get(key) for key in "xyz"], anchor)):
            return False, "cannot verify safe home position", 0, 0
        target = _target(client, state, anchor)
        before = count_item(client, COPPER)
        if target <= before:
            return False, "copper top-up no longer needed", before, before
        # A stale chest hint must not starve the ordinary stone or iron fallback.
        armor_recovery._record(state)[RETRY_KEY] = time.time()
        withdraw_from_home_containers(client, state, COPPER, target, origin=anchor,
                                      radius=HOME_RADIUS, max_vertical=HOME_VERTICAL, recovery=True)
        after = count_item(client, COPPER)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False, "copper transfer unverified", 0, 0
    if after > before:
        armor_recovery._record(state).pop(RETRY_KEY, None)
    return after > before, f"carried copper ingots {before}->{after}", before, after
