"""Stable classification shared by home storage and warehouse jobs."""


def category_for_item(item_id: str) -> str:
    """Classify an item into one broad, stable warehouse category."""
    item = str(item_id).split(":", 1)[-1]
    if any(token in item for token in (
        "raw_iron", "raw_gold", "raw_copper", "iron_ingot", "gold_ingot", "copper_ingot",
        "diamond", "emerald", "coal", "redstone", "lapis", "quartz", "ancient_debris",
        "netherite",
    )):
        return "ores"
    if any(token in item for token in ("_log", "_wood", "planks", "sapling", "stick", "bamboo")):
        return "wood"
    if any(token in item for token in (
        "bread", "beef", "porkchop", "chicken", "mutton", "rabbit", "potato", "carrot",
        "apple", "wheat", "beetroot", "melon", "pumpkin", "seeds",
    )):
        return "food"
    if item.endswith((
        "_pickaxe", "_axe", "_shovel", "_hoe", "_sword", "_helmet", "_chestplate",
        "_leggings", "_boots",
    )) or item in {"bow", "crossbow", "shield", "shears", "fishing_rod"}:
        return "tools"
    if any(token in item for token in (
        "leather", "string", "bone", "rotten_flesh", "gunpowder", "spider_eye", "blaze_",
        "ender_pearl", "slime_ball",
    )):
        return "mob_drops"
    if any(token in item for token in (
        "nether_", "end_", "chorus", "shulker", "elytra", "dragon_", "ghast_",
        "magma_cream", "prismarine", "heart_of_the_sea", "nautilus", "totem_of_undying",
    )):
        return "rare"
    if any(token in item for token in (
        "cobblestone", "stone", "dirt", "sand", "gravel", "glass", "brick", "concrete",
        "terracotta", "deepslate",
    )):
        return "building"
    return "misc"
