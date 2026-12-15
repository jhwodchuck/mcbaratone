"""Shared copper gear recipes and the spendable-ingot policy."""

from collections import Counter

from .crafting_engine import RECIPES, table_slots

COPPER = "minecraft:copper_ingot"
RAW_COPPER = "minecraft:raw_copper"
IRON = "minecraft:iron_ingot"
STOCK_CAP = 64

# Equipment policy is deliberately narrower than the recipe catalog.
COPPER_RECIPES = {
    item: [(choices[0], slot) for slot, choices in table_slots(RECIPES[item])]
    for item in (f"minecraft:copper_{name}" for name in (
        "helmet", "chestplate", "leggings", "boots", "sword", "pickaxe", "axe", "shovel", "hoe",
    ))
}

# Ingredient totals per item, for requirement planning.
COPPER_INGREDIENTS = {
    item: {"ingredients": list(Counter(material for material, _ in slots).items()), "yield": RECIPES[item]["output"]}
    for item, slots in COPPER_RECIPES.items()
}


def prefer_copper(copper: int, iron: int, cost: int) -> bool:
    """Only spend an observed surplus of ready ingots on routine gear."""
    return copper >= cost and copper > iron
