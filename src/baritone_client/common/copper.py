"""Shared copper gear recipes and the spendable-ingot policy."""

from collections import Counter

COPPER = "minecraft:copper_ingot"
RAW_COPPER = "minecraft:raw_copper"
IRON = "minecraft:iron_ingot"
STOCK_CAP = 64

# One-based crafting table slots. Planning and the click-grid crafter use
# the same shapes so ingredient counts cannot drift between the two.
COPPER_RECIPES = {
    f"minecraft:copper_{name}": [
        *((COPPER, slot) for slot in metal),
        *(("minecraft:stick", slot) for slot in handle),
    ]
    for name, metal, handle in (
        ("helmet", (1, 2, 3, 4, 6), ()),
        ("chestplate", (1, 3, 4, 5, 6, 7, 8, 9), ()),
        ("leggings", (1, 2, 3, 4, 6, 7, 9), ()),
        ("boots", (4, 6, 7, 9), ()),
        ("sword", (2, 5), (8,)),
        ("pickaxe", (1, 2, 3), (5, 8)),
        ("axe", (1, 2, 4), (5, 8)),
        ("shovel", (2,), (5, 8)),
        ("hoe", (1, 2), (5, 8)),
    )
}

# Ingredient totals per item, for requirement planning.
COPPER_INGREDIENTS = {
    item: {"ingredients": list(Counter(material for material, _ in slots).items()), "yield": 1}
    for item, slots in COPPER_RECIPES.items()
}


def prefer_copper(copper: int, iron: int, cost: int) -> bool:
    """Only spend an observed surplus of ready ingots on routine gear."""
    return copper >= cost and copper > iron
