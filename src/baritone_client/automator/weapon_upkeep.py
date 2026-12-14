"""Keep a usable sword and pickaxe, in any phase, from cheap local materials.

Armour upkeep dressed the bot, but nothing ever asked "can you still fight?".
Live A1 2026-09-28: its only sword was an iron one at 247/250 damage, which
`combat_loadout.weapon_score` rightly refuses (three uses left), so every
defence ended in `attack_declined:weapon_unavailable`. It carried 73
cobblestone and sticks -- a stone sword is one craft away -- and died to a
single zombie beside its own house. It had no pickaxe at all either, so the
armour-recovery mining stage could never produce iron.

Prefer spare copper to stone for missing kit. Keep iron for armour until
dressed and retain the cobblestone and wood fallbacks.
"""

from __future__ import annotations

from typing import Any, List

from ..common.copper import COPPER, IRON, prefer_copper
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..inventory_evidence import unwrap_inventory, valid_inventory

#: Remaining uses at or below which a tool counts as already gone. Well above
#: `weapon_score`'s own floor of 3 so a replacement exists *before* the fight
#: that breaks the old one.
WORN_OUT_USES = 16
#: (role, stone recipe, cobblestone cost, wooden recipe, plank cost)
KIT = (
    ("weapon", "minecraft:stone_sword", 2, "minecraft:wooden_sword", 2),
    ("pickaxe", "minecraft:stone_pickaxe", 3, "minecraft:wooden_pickaxe", 3),
)
#: Sticks are made from planks by `craft`, so reserve two for them.
STICK_PLANKS = 2


def observed_entries(client: Any) -> list | None:
    try:
        response = client.transport.dispatch("get_inventory", {})
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None
    data = unwrap_inventory(response)
    if not valid_inventory(data) or not isinstance(data.get("inventory"), list):
        return None
    if not all("id" in i and "count" in i for i in data["inventory"]):
        return None
    return [i for i in data["inventory"] if i["count"] > 0]


def _entries(client: Any) -> list:
    return observed_entries(client) or []


def _durable(item: dict, minimum_uses: int = WORN_OUT_USES) -> bool:
    from ..common.combat_loadout import remaining_durability

    try:
        remaining = remaining_durability(item)
        if remaining is None and item.get("id") in {
            "minecraft:copper_sword", "minecraft:copper_pickaxe", "minecraft:copper_axe"
        }:
            remaining = 190 - int(item.get("damage", 0))
    except (TypeError, ValueError):
        return False
    return remaining is None or remaining > minimum_uses


def has_usable(entries: list, role: str) -> bool:
    """A carried weapon or pickaxe with real life left in it."""
    from ..common.tunnel_miner import PICKAXE_RETURN_RESERVE

    # A pickaxe scores as a weapon too, but at 3 damage it is not a defence.
    suffixes = ("_sword", "_axe") if role == "weapon" else ("_pickaxe",)
    minimum = WORN_OUT_USES if role == "weapon" else PICKAXE_RETURN_RESERVE
    return any(str(i.get("id", "")).endswith(suffixes) and _durable(i, minimum) for i in entries)


def has_mining_pickaxe(client: Any) -> bool:
    """Iron requires a durable stone-or-better pickaxe, not wood or gold."""
    return _mining_pickaxe(_entries(client))


def _mining_pickaxe(entries: list) -> bool:
    from ..common.tunnel_miner import MINING_PICKAXES, PICKAXE_RETURN_RESERVE

    return any(item.get("id") in MINING_PICKAXES and _durable(item, PICKAXE_RETURN_RESERVE)
               for item in entries)


def _count(entries: list, predicate) -> int:
    return sum(int(i.get("count", 0) or 0) for i in entries if predicate(str(i.get("id", ""))))


def _amount(entries: list, item: str) -> int:
    return _count(entries, lambda i: i == item)


def kit_gaps(client: Any) -> List[str]:
    """Plan both gaps from one observation, reserving each ingredient once."""
    return _kit_recipes(_entries(client))


def _kit_recipes(entries: list) -> List[str]:
    copper, iron = _amount(entries, COPPER), _amount(entries, IRON)
    cobble = _amount(entries, "minecraft:cobblestone")
    sticks = _amount(entries, "minecraft:stick")
    planks = _count(entries, lambda i: i.endswith("_planks")) + 4 * _count(
        entries, lambda i: i.endswith("_log") and "stripped" not in i
    )
    recipes = []
    for role, stone, cost, wood, wood_cost in KIT:
        usable = has_usable(entries, role)
        if usable and (role == "weapon" or _mining_pickaxe(entries)):
            continue
        handles = 1 if role == "weapon" else 2
        if sticks < handles and planks >= STICK_PLANKS:
            sticks += 4
            planks -= STICK_PLANKS
        if prefer_copper(copper, iron, cost) and sticks >= handles:
            recipes.append(stone.replace("stone_", "copper_"))
            copper -= cost
        elif cobble >= cost:
            # The existing stone bootstrap can gather wood for handles.
            recipes.append(stone)
            cobble -= cost
        elif not usable and sticks >= handles and planks >= wood_cost:
            recipes.append(wood)
            planks -= wood_cost
        else:
            continue
        sticks = max(0, sticks - handles)
    return recipes


#: Iron and better; a stone sword is still worth replacing once iron is spare.
STRONG_SWORDS = frozenset(f"minecraft:{t}_sword" for t in ("iron", "diamond", "netherite"))
IRON_SWORD = "minecraft:iron_sword"
COPPER_SWORD = "minecraft:copper_sword"
SWORD_INGOTS = 2


def sword_upgrade_target(client: Any) -> str:
    """Improve a dressed worker's weapon without replacing serviceable metal."""
    return _sword_target(_entries(client))


def _sword_target(entries: list) -> str:
    if any(i["id"] in STRONG_SWORDS | {COPPER_SWORD} and _durable(i) for i in entries):
        return ""
    if not _amount(entries, "minecraft:stick") and _count(entries, lambda i: i.endswith("_planks")) < 2:
        return ""
    iron = _amount(entries, IRON)
    if prefer_copper(_amount(entries, COPPER), iron, SWORD_INGOTS):
        return COPPER_SWORD
    return IRON_SWORD if iron >= SWORD_INGOTS else ""


def sword_upgrade_ready(client: Any) -> bool:
    return bool(sword_upgrade_target(client))


def _made_copper(client: Any, recipe: str, before: int) -> bool:
    from ..common.tunnel_miner import PICKAXE_RETURN_RESERVE

    entries = _entries(client)
    sword = recipe == COPPER_SWORD
    minimum = WORN_OUT_USES if sword else PICKAXE_RETURN_RESERVE
    return (_amount(entries, COPPER) == before - (SWORD_INGOTS if sword else 3)
            and any(i["id"] == recipe and _durable(i, minimum) for i in entries))


def upgrade_sword(client: Any) -> str:
    """Report the upgrade only after observing a usable sword."""
    from ..common.inventory import craft

    entries = _entries(client)
    target = _sword_target(entries)
    if not target:
        return ""
    before = _amount(entries, COPPER)
    try:
        craft(client, target, 1)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return ""
    if target == COPPER_SWORD:
        return "copper_sword" if _made_copper(client, target, before) else ""
    made = any(i.get("id") == IRON_SWORD and _durable(i) for i in _entries(client))
    return "iron_sword" if made else ""


def restore_kit(client: Any) -> List[str]:
    """Craft what `kit_gaps` names; return the short names actually made."""
    from ..common.inventory import craft

    made = []
    for recipe in kit_gaps(client):
        try:
            if recipe.startswith("minecraft:copper_"):
                entries = _entries(client)
                if recipe not in _kit_recipes(entries):
                    break
                before = _amount(entries, COPPER)
                if not craft(client, recipe, 1) or not _made_copper(client, recipe, before):
                    break
            elif not craft(client, recipe, 1):
                continue
            made.append(recipe.split(":")[1])
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            if recipe.startswith("minecraft:copper_"):
                break
            continue
    return made


__all__ = ["KIT", "WORN_OUT_USES", "has_usable", "kit_gaps", "restore_kit", "sword_upgrade_ready", "upgrade_sword"]
