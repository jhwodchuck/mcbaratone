"""Strict, target-aware melee weapon selection.

Combat admission uses fresh per-client inventory evidence. Historical
inventory counts cannot establish equipment after death or a bridge outage.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Iterable

from ..inventory_evidence import unwrap_inventory, valid_inventory
from .combat_targeting import normalize_mob_type
from .combat_action import exclusive_combat_action


@dataclass(frozen=True)
class WeaponStats:
    damage: float
    speed: float
    kind: str


_WEAPON_STATS = {
    "minecraft:wooden_sword": WeaponStats(4.0, 1.6, "sword"),
    "minecraft:golden_sword": WeaponStats(4.0, 1.6, "sword"),
    "minecraft:stone_sword": WeaponStats(5.0, 1.6, "sword"),
    "minecraft:copper_sword": WeaponStats(5.0, 1.6, "sword"),
    "minecraft:iron_sword": WeaponStats(6.0, 1.6, "sword"),
    "minecraft:diamond_sword": WeaponStats(7.0, 1.6, "sword"),
    "minecraft:netherite_sword": WeaponStats(8.0, 1.6, "sword"),
    "minecraft:wooden_axe": WeaponStats(7.0, 0.8, "axe"),
    "minecraft:golden_axe": WeaponStats(7.0, 1.0, "axe"),
    "minecraft:stone_axe": WeaponStats(9.0, 0.8, "axe"),
    "minecraft:copper_axe": WeaponStats(9.0, 0.8, "axe"),
    "minecraft:iron_axe": WeaponStats(9.0, 0.9, "axe"),
    "minecraft:diamond_axe": WeaponStats(9.0, 1.0, "axe"),
    "minecraft:netherite_axe": WeaponStats(10.0, 1.0, "axe"),
    "minecraft:wooden_pickaxe": WeaponStats(2.0, 1.2, "tool"),
    "minecraft:stone_pickaxe": WeaponStats(3.0, 1.2, "tool"),
    "minecraft:copper_pickaxe": WeaponStats(3.0, 1.2, "tool"),
    "minecraft:iron_pickaxe": WeaponStats(4.0, 1.2, "tool"),
    "minecraft:diamond_pickaxe": WeaponStats(5.0, 1.2, "tool"),
    "minecraft:netherite_pickaxe": WeaponStats(6.0, 1.2, "tool"),
}

_UNDEAD = {
    "bogged",
    "drowned",
    "husk",
    "phantom",
    "skeleton",
    "skeleton_horse",
    "stray",
    "wither",
    "wither_skeleton",
    "zoglin",
    "zombie",
    "zombie_horse",
    "zombie_villager",
    "zombified_piglin",
}
_ARTHROPODS = {"bee", "cave_spider", "endermite", "silverfish", "spider"}


def _validated_combat_inventory(response: Any) -> dict | None:
    from ..inventory_evidence import _carried_slots

    data = unwrap_inventory(response)
    if not valid_inventory(data) or not isinstance(data.get("inventory"), list):
        return None
    if any(row.get("complete", True) is not True or row.get("status") in ("error", "failed")
           or row.get("snapshot_valid", True) is not True or row.get("success") is False
           or row.get("error") for row in (response, data)):
        return None
    if ("snapshot_valid" in data or "snapshot_valid" in response) and _carried_slots(response) is None:
        return None
    return data


def combat_inventory_entries(response: Any) -> list[dict]:
    data = _validated_combat_inventory(response)
    if data is None:
        return []
    return [
        item for item in data["inventory"] if item.get("id") and item.get("count", 0) > 0
    ]

def _enchantment_level(item: dict, enchantment: str) -> int:
    best = 0
    for entry in item.get("enchantments", []) or []:
        if not isinstance(entry, dict):
            continue
        if normalize_mob_type(entry.get("id")) == enchantment:
            best = max(best, int(entry.get("level", 0) or 0))
    return best


def remaining_durability(item: dict) -> int | None:
    """Return remaining uses, or None for unbreakable/legacy metadata."""
    maximum = int(item.get("max_damage", 0) or 0)
    if maximum <= 0:
        return None
    return maximum - int(item.get("damage", 0) or 0)


SHIELD = "minecraft:shield"
EXPEDITION_SHIELD_MIN_USES = 24


MELEE_RESERVE_USES = 16
BOW_RESERVE_USES = 24
COMBAT_ARROWS = frozenset({"minecraft:arrow", "minecraft:spectral_arrow", "minecraft:tipped_arrow"})


@dataclass(frozen=True)
class CombatReadiness:
    health: float | None = None
    food_level: int | None = None
    inventory_known: bool = False
    melee_weapon: dict | None = None
    durable_melee_weapon: dict | None = None
    shield_available: bool = False
    shield_equipped: bool = False
    durable_shield_available: bool | None = None
    shield_materials_carried: bool = False
    bow: dict | None = None
    arrows: int = 0


def _observed_uses(item: dict) -> int | None:
    maximum, damage = item.get("max_damage"), item.get("damage")
    if type(maximum) is int and type(damage) is int and maximum > 0 and 0 <= damage <= maximum:
        return maximum - damage
    return None


def choose_combat_bow(entries: Iterable[dict], *, durable: bool = False) -> dict | None:
    """Choose a bow with a measured durability reserve."""
    floor = BOW_RESERVE_USES if durable else 3
    candidates = (
        (uses, item) for item in entries if item.get("id") == "minecraft:bow"
        and item.get("count", 0) > 0 and type(item.get("slot")) is int and 0 <= item["slot"] < 36
        and (uses := _observed_uses(item)) is not None and uses > floor
    )
    best = max(
        candidates,
        key=lambda candidate: (candidate[0], -candidate[1]["slot"]),
        default=None,
    )
    return best[1] if best else None


def _durable_melee_weapon(item: dict) -> bool:
    stats = _WEAPON_STATS.get(item.get("id"))
    return bool(
        stats is not None
        and stats.kind != "tool"
        and (_observed_uses(item) or 0) > MELEE_RESERVE_USES
    )


def observe_combat_readiness(
    client: Any, snapshot: dict | None = None, *, target_type: object = ""
) -> CombatReadiness:
    """Read tactical evidence without changing slots or restricting emergency defense."""
    from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    health = food = None
    try:
        if snapshot is None:
            snapshot = client.transport.dispatch("get_state", {})
        if isinstance(snapshot, dict) and not snapshot.get("error") and snapshot.get("success") is not False:
            state = snapshot.get("data", snapshot)
            if isinstance(state, dict) and not state.get("error") and state.get("success") is not False:
                hp = state.get("health")
                hunger = state.get("food_level", state.get("food"))
                if type(hp) in (float, int) and isfinite(hp) and hp >= 0:
                    health = float(hp)
                if type(hunger) is int and 0 <= hunger <= 20:
                    food = hunger
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        pass
    try:
        data = _validated_combat_inventory(client.transport.dispatch("get_inventory", {}))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        data = None

    if data is None:
        return CombatReadiness(health=health, food_level=food)
    carried = [item for item in data["inventory"] if item.get("count", 0) > 0]
    offhand = data.get("offhand")
    if not isinstance(offhand, list):
        offhand = []
    shield_equipped = any(
        item.get("id") == SHIELD and item.get("count", 0) > 0 and (_observed_uses(item) or 0) > 3
        for item in offhand
    )
    shield_available = shield_equipped or any(
        item.get("id") == SHIELD and (_observed_uses(item) or 0) > 3 for item in carried
    )
    shield_status = _expedition_shield_status(data)
    melee = choose_best_weapon(carried, target_type)
    return CombatReadiness(
        health=health,
        food_level=food,
        inventory_known=True,
        melee_weapon=melee,
        durable_melee_weapon=melee if melee is not None and _durable_melee_weapon(melee) else None,
        shield_available=shield_available,
        shield_equipped=shield_equipped,
        durable_shield_available=(
            None if shield_status is None else shield_status[0] or shield_status[1] is not None
        ),
        shield_materials_carried=(
            sum(item["count"] for item in carried if item.get("id", "").endswith("_planks")) >= 6
            and any(item.get("id") == "minecraft:iron_ingot" for item in carried)
        ),
        bow=choose_combat_bow(carried),
        arrows=sum(
            item.get("count", 0) for item in carried + offhand if item.get("id") in COMBAT_ARROWS
        ),
    )


def expedition_shield_status(client: Any) -> tuple[bool, int | None, int] | None:
    """Observe a ready offhand, the best ready spare's slot, and total shields."""
    from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    try:
        response = client.transport.dispatch("get_inventory", {})
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None
    inventory = _validated_combat_inventory(response)
    if inventory is None:
        return None
    return _expedition_shield_status(inventory)


def _expedition_shield_status(inventory: dict) -> tuple[bool, int | None, int] | None:
    carried, offhand = inventory.get("inventory"), inventory.get("offhand")
    if (
        not isinstance(carried, list)
        or not isinstance(offhand, list)
        or len(offhand) > 1
        or any("id" not in item or "count" not in item for item in carried + offhand)
    ):
        return None

    count = 0
    worn_ready = False
    best = None
    for entries, worn in ((carried, False), (offhand, True)):
        for item in entries:
            if item.get("id") != SHIELD or not item.get("count"):
                continue
            maximum, damage = item.get("max_damage"), item.get("damage")
            if type(maximum) is not int or type(damage) is not int or maximum <= 0 or not 0 <= damage <= maximum:
                return None
            count += item["count"]
            uses = maximum - damage
            if uses < EXPEDITION_SHIELD_MIN_USES:
                continue
            if worn:
                worn_ready = True
            else:
                slot = item.get("slot")
                if type(slot) is not int or not 0 <= slot < 36:
                    return None
                if best is None or uses > best[0]:
                    best = (uses, slot)
    return worn_ready, best[1] if best else None, count


def equip_expedition_shield(client: Any) -> bool:
    """Place the observed durable shield in the offhand and verify the result."""
    from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    with exclusive_combat_action(client) as acquired:
        if not acquired:
            return False
        status = expedition_shield_status(client)
        if status is None:
            return False
        worn, slot, _ = status
        if worn or slot is None:
            return worn
        # Vanilla's SWAP button 40 exchanges the clicked stack with the
        # offhand in one operation, including when every carried slot is full.
        try:
            client.transport.dispatch(
                "inventory_click",
                {"slot": slot + 36 if slot < 9 else slot, "button": 40, "type": "SWAP", "sync_id": 0},
            )
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            # A timeout can follow a completed swap. Reconcile from inventory
            # before any later attempt rather than repeating the click here.
            pass
        after = expedition_shield_status(client)
        return after is not None and after[0]


def weapon_score(item: dict, target_type: object = "") -> float:
    """Score sustained melee damage with target enchantments and durability."""
    stats = _WEAPON_STATS.get(str(item.get("id", "")))
    if stats is None:
        return float("-inf")
    remaining = remaining_durability(item)
    if remaining is not None and remaining <= 3:
        return float("-inf")

    target = normalize_mob_type(target_type)
    bonus = 0.0
    sharpness = _enchantment_level(item, "sharpness")
    if sharpness:
        bonus += 0.5 * sharpness + 0.5
    if target in _UNDEAD:
        bonus += 2.5 * _enchantment_level(item, "smite")
    if target in _ARTHROPODS:
        bonus += 2.5 * _enchantment_level(item, "bane_of_arthropods")

    sustained_damage = (stats.damage + bonus) * stats.speed
    durability_margin = 0.0 if remaining is None else min(0.5, remaining / 1280.0)
    # Swords retain a small crowd-control preference because their sweep can
    # reduce pressure when several melee mobs reach the bot at once.
    sweep_margin = 0.2 if stats.kind == "sword" else 0.0
    return sustained_damage + durability_margin + sweep_margin


def choose_best_weapon(
    entries: Iterable[dict], target_type: object = ""
) -> dict | None:
    """Prefer an observed durable sword or axe, with a usable emergency fallback."""
    candidates = []
    for item in entries:
        try:
            score = weapon_score(item, target_type)
            if score != float("-inf"):
                candidates.append((item, score))
        except (TypeError, ValueError):
            continue
    best = max(
        candidates,
        key=lambda candidate: (
            _durable_melee_weapon(candidate[0]),
            candidate[1],
            remaining_durability(candidate[0]) or 10**9,
            candidate[0]["id"],
        ),
        default=None,
    )
    return best[0] if best else None


def _same_weapon(candidate: dict, selected: dict) -> bool:
    """Match the exact scored stack after a selection or swap."""

    def enchantments(item: dict) -> tuple[tuple[str, int], ...]:
        return tuple(
            sorted(
                (
                    str(entry.get("id", "")),
                    int(entry.get("level", 0) or 0),
                )
                for entry in item.get("enchantments", []) or []
                if isinstance(entry, dict)
            )
        )

    return (
        candidate.get("id") == selected.get("id")
        and candidate.get("max_damage") == selected.get("max_damage")
        and int(candidate.get("damage", 0) or 0) == int(selected.get("damage", 0) or 0)
        and enchantments(candidate) == enchantments(selected)
    )


def select_exact_item(client: Any, selected: dict) -> bool:
    """Select and verify the exact observed stack, preserving its metadata."""
    slot = selected.get("slot")
    if type(slot) is not int or not 0 <= slot < 36:
        return False
    before = client.transport.dispatch("get_inventory", {})
    before_entries = combat_inventory_entries(before)
    observed = [item for item in before_entries if item.get("slot") == slot]
    if len(observed) != 1 or not _same_weapon(observed[0], selected):
        return False
    before_data = unwrap_inventory(before) or {}
    target_slot = slot
    expected = selected
    if slot > 8:
        client.transport.dispatch("close_screen", {})
        current_slot = int(before_data.get("selected_slot", 0) or 0)
        target_slot = current_slot if 0 <= current_slot <= 8 else 0
        client.transport.dispatch(
            "inventory_click", {"slot": slot, "type": "SWAP", "button": target_slot}
        )
        expected = dict(selected, slot=target_slot)
    client.transport.dispatch("select_slot", {"slot": target_slot})
    response = client.transport.dispatch("get_inventory", {})
    entries = combat_inventory_entries(response)
    equipped = [item for item in entries if item.get("slot") == target_slot]
    data = unwrap_inventory(response) or {}
    selected_slot = data.get("selected_slot")
    return (type(selected_slot) is int and selected_slot == target_slot and len(equipped) == 1
            and _same_weapon(equipped[0], expected))


def equip_best_weapon(client: Any, target_type: object = "") -> bool:
    """Select the best weapon from a fresh inventory read, failing closed."""
    try:
        with exclusive_combat_action(client) as acquired:
            if not acquired:
                return False
            response = client.transport.dispatch("get_inventory", {})
            data = unwrap_inventory(response)
            entries = combat_inventory_entries(response)
            selected = choose_best_weapon(entries, target_type)
            if selected is None:
                return False
            # The fresh snapshot already proves selection. Avoid three extra
            # bridge calls on every swing while keeping the action lock.
            slot = data.get("selected_slot")
            if (data.get("snapshot_valid") is True and type(slot) is int and 0 <= slot <= 8
                    and type(selected.get("slot")) is int and selected["slot"] == slot
                    and sum(item.get("slot") == slot for item in entries) == 1):
                return True
            return select_exact_item(client, selected)
    except Exception:
        return False


def choose_armor_replacement(
    candidates: Iterable[tuple[int, int, dict]],
    *,
    current_rank: int,
    current_remaining: int | None,
    minimum_rank: int,
    minimum_remaining: int,
) -> tuple[int, int, dict] | None:
    """Choose a durable combat downgrade when worn high-tier armor is unsafe."""
    values = list(candidates)
    if not values:
        return None
    current_unsafe = (
        current_remaining is not None and current_remaining < minimum_remaining
    )
    durable = [
        value
        for value in values
        if value[0] >= minimum_rank and value[1] >= minimum_remaining
    ]
    best = max(durable if current_unsafe and durable else values, key=lambda value: value[:2])
    rank, remaining, _item = best
    same_tier_upgrade = bool(
        rank == current_rank
        and current_unsafe
        and current_remaining is not None
        and remaining > current_remaining
    )
    safe_downgrade = bool(
        current_unsafe and rank >= minimum_rank and remaining >= minimum_remaining
    )
    if (rank < current_rank and not safe_downgrade) or (
        rank == current_rank and not same_tier_upgrade
    ):
        return None
    return best


__all__ = [
    "choose_armor_replacement",
    "choose_best_weapon",
    "equip_best_weapon",
    "remaining_durability",
    "select_exact_item",
    "weapon_score",
]
