"""Carry floors for optional storage and recycling during an expedition."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .end_readiness import GATEWAY_PEARLS, PREPARED_FOOD_ITEMS
from .state_manager import Phase

_GOAL = "_expedition_reservation_goal"
_ARMOR = ("helmet", "chestplate", "leggings", "boots")
_COMBAT_GROUPS = tuple(
    tuple(f"minecraft:{tier}_{piece}" for tier in ("iron", "diamond", "netherite"))
    for piece in (*_ARMOR, "sword", "pickaxe")
) + (("minecraft:bow",), ("minecraft:shield",), ("minecraft:golden_helmet",))
_FIELD_SUPPLIES = {
    "minecraft:arrow": 32,
    "minecraft:blaze_powder": 12,
    "minecraft:blaze_rod": 6,
    "minecraft:carrot": 54,  # 32 prepared meals at three hunger restored per carrot
    "minecraft:cobblestone": 64,
    "minecraft:ender_eye": 12,
    "minecraft:ender_pearl": 12 + GATEWAY_PEARLS,
    "minecraft:gold_ingot": 5,
    "minecraft:iron_ingot": 24,
    "minecraft:raw_gold": 5,
    "minecraft:torch": 32,
    "minecraft:water_bucket": 1,
    **{item: 32 for item in PREPARED_FOOD_ITEMS},
    "minecraft:golden_apple": 2,
}
_SUPPLIES = {
    Phase.NETHER_AND_BLAZE: {
        **_FIELD_SUPPLIES,
        "minecraft:flint": 1,
        "minecraft:flint_and_steel": 1,
        "minecraft:obsidian": 10,
    },
    Phase.WORLD_UNLOCK: {
        **_FIELD_SUPPLIES,
        "minecraft:elytra": 1,
        "minecraft:shulker_box": 5,
        "minecraft:shulker_shell": 10,
    },
}


def set_goal(state: Any, phase: Phase | None) -> None:
    """Set a controller-local reservation. A checkpoint stores no active lock."""
    if hasattr(state, "__dict__") or hasattr(state, _GOAL):
        setattr(state, _GOAL, phase if phase in _SUPPLIES else None)


def retain_counts(state: Any, base: Mapping[str, int] | None = None) -> dict[str, int]:
    """Raise ordinary cleanup floors to protect the active expedition's cargo."""
    phase = getattr(state, _GOAL, None)
    reserves = dict(base or {})
    if phase not in _SUPPLIES:
        return reserves
    for item, count in _SUPPLIES[phase].items():
        reserves[item] = max(reserves.get(item, 0), count)
    # The verified screen protects the best pick and weapon by slot.
    # A per-material floor would also lock every broken lower-tier spare.
    for group in _COMBAT_GROUPS:
        if group[0].endswith(("_pickaxe", "_sword")):
            continue
        for item in group:
            reserves[item] = max(reserves.get(item, 0), 1)
    return reserves


def protected_gear_slots(state: Any, carried: Iterable[dict], worn: Iterable[dict] = ()) -> set[int]:
    """Protect the most durable carried gear in each family unless worn gear covers it."""
    if getattr(state, _GOAL, None) not in _SUPPLIES:
        return set()

    def durability(stack):
        maximum = stack.get("max_damage")
        damage = stack.get("damage")
        if type(maximum) is int and type(damage) is int and 0 <= damage < maximum:
            return maximum - damage
        return 0

    pack = [s for s in carried if type(s.get("count")) is int and s["count"] > 0
            and type(s.get("slot")) is int]
    equipped = [s for s in worn if isinstance(s, dict) and type(s.get("count")) is int and s["count"] > 0]
    from ..common.tunnel_miner import MINING_PICKAXES, PICKAXE_RETURN_RESERVE
    from .weapon_upkeep import WORN_OUT_USES

    keep = set()
    for group in _COMBAT_GROUPS:
        pool = [s for s in pack if s.get("id") in group]
        if group[0].endswith(("_pickaxe", "_sword")):
            pick = group[0].endswith("_pickaxe")
            floor = PICKAXE_RETURN_RESERVE if pick else WORN_OUT_USES
            # Prefer an expedition-tier tool. If all are spent, retain a
            # serviceable substitute instead of locking the worn one.
            if not any(durability(s) > floor for s in pool):
                backups = [s for s in pack if durability(s) > floor and (
                    s.get("id") in MINING_PICKAXES if pick else str(s.get("id")).endswith(("_sword", "_axe")))]
                pool = backups or pool
        best = max(pool, key=lambda s: (durability(s), -s["slot"]), default=None)
        if best is None:
            continue
        equipped_uses = max((durability(s) for s in equipped if s.get("id") in group), default=-1)
        if durability(best) > equipped_uses:
            keep.add(best["slot"])
    return keep
