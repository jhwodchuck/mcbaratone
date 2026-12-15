"""Execute crafting recipes against verified player and crafting-table menus."""

import logging
import time
from collections import Counter
from dataclasses import dataclass

from .crafting_engine import RECIPES, manual_spec
from .recipe_bridge import try_place_recipe

logger = logging.getLogger(__name__)

_PLAYER_MENUS = {"InventoryMenu", "PlayerScreenHandler", "class_1723"}
_TABLE_MENUS = {"CraftingMenu", "CraftingScreenHandler", "class_1714"}
_DISCARD_PRIORITY = (
    "minecraft:rotten_flesh",
    "minecraft:poisonous_potato",
    "minecraft:spider_eye",
    "minecraft:leaf_litter",
    "minecraft:beetroot_seeds",
    "minecraft:melon_seeds",
    "minecraft:pumpkin_seeds",
    "minecraft:wheat_seeds",
    "minecraft:wildflowers",
    "minecraft:birch_sapling",
    "minecraft:oak_sapling",
    "minecraft:spruce_sapling",
    "minecraft:grass_block",
    "minecraft:moss_block",
    "minecraft:dirt",
)


@dataclass
class _Menu:
    data: dict
    identity: tuple
    grid_size: int
    slots: dict
    ingredients: set
    discardable: set


def response_data(response):
    if not isinstance(response, dict) or response.get("error") or response.get("success") is False:
        return {}
    data = response.get("data", response)
    return data if isinstance(data, dict) and not data.get("error") else {}


def read_menu(client, *, player=None, identity=None):
    """Read a complete crafting grid and its 36 carried inventory slots."""
    return parse_menu(client.transport.dispatch("get_screen", {}), player=player, identity=identity)


def parse_menu(response, *, player=None, identity=None):
    data = response_data(response)
    menu_type = data.get("type")
    if menu_type in _PLAYER_MENUS:
        grid_size = 4
    elif menu_type in _TABLE_MENUS:
        grid_size = 9
    else:
        return None
    if player is not None and player != (grid_size == 4):
        return None
    menu_identity = (menu_type, data.get("sync_id"))
    if identity is not None and identity != menu_identity:
        return None
    rows = data.get("slots")
    if not isinstance(rows, list):
        return None
    slots = {
        row["slot"]: (row.get("id"), row["count"])
        for row in rows
        if isinstance(row, dict)
        and type(row.get("slot")) is int
        and type(row.get("count")) is int
        and row["count"] >= 0
        and (row["count"] == 0 or isinstance(row.get("id"), str))
    }
    if len(rows) != len(slots) or not all(slot in slots for slot in range(46)):
        return None
    ingredients = {
        row["slot"] for row in rows
        if row.get("plain_for_crafting", row.get("plain_for_feed")) is True
    }
    discardable = {row["slot"] for row in rows if row.get("plain_for_feed") is True}
    return _Menu(data, menu_identity, grid_size, slots, ingredients, discardable)


def _click(client, menu, slot, action, button=0):
    payload = {"slot": slot, "type": action, "button": button}
    if menu.identity[1] is not None:
        payload["sync_id"] = menu.identity[1]
    reply = client.transport.dispatch("inventory_click", payload)
    data = response_data(reply)
    return isinstance(reply, dict) and not (
        reply.get("error") or reply.get("success") is False
        or (isinstance(reply.get("data"), dict) and reply["data"].get("error"))
        or data.get("retry_safe") is False
    )


def _wait_menu(client, menu, predicate):
    for _ in range(15):
        current = read_menu(client, identity=menu.identity)
        if current is None or predicate(current):
            return current
        time.sleep(0.1)
    return None


def _player_slots(menu):
    return range(9, 45) if menu.grid_size == 4 else range(10, 46)


def _counts(menu, available=None):
    counts = Counter()
    for slot in _player_slots(menu):
        item_id, count = menu.slots[slot]
        if count and (available is None or slot in available):
            counts[item_id] += count
    return counts


def _discard_slot(menu, protected, keep_cobble):
    from .space_reclaim import space_reclaim_deposit_items

    slots = menu.slots
    player_slots = [slot for slot in _player_slots(menu) if slot in menu.discardable]
    for item_id in _DISCARD_PRIORITY:
        candidate = next((slot for slot in player_slots if slots[slot][0] == item_id), None)
        if candidate is not None and item_id not in protected:
            return candidate

    cobble = "minecraft:cobblestone"
    counts = _counts(menu, menu.discardable)
    candidates = [
        slot for slot in player_slots
        if slots[slot][0] == cobble and counts[cobble] - slots[slot][1] >= keep_cobble
    ]
    if candidates:
        return min(candidates, key=lambda slot: slots[slot][1])
    shedable = space_reclaim_deposit_items(counts)
    candidates = [
        slot for slot in player_slots
        if slots[slot][0] in shedable and slots[slot][0] not in protected
    ]
    return max(candidates, key=lambda slot: slots[slot][1], default=None)


def _cursor_empty(menu):
    return menu.data.get("cursor_empty", True) is True and not (
        (menu.data.get("cursor") or {}).get("count", 0)
    )


def ensure_output_space(client, menu, *, protected=(), keep_cobble=8):
    """Reserve and observe a free destination using only approved discard items."""
    if not _cursor_empty(menu):
        return None
    if any(menu.slots[slot][1] == 0 for slot in _player_slots(menu)):
        return menu
    candidate = _discard_slot(menu, protected, keep_cobble)
    if candidate is None:
        return None
    logger.info("Dropping %s x%d to make room for crafting output", *menu.slots[candidate])
    if not _click(client, menu, candidate, "THROW", 1):
        return None
    return _wait_menu(client, menu, lambda current: current.slots[candidate][1] == 0)


def _matches(selector, item):
    if selector in ("#planks", "_planks"):
        return item.endswith("_planks")
    if selector in ("#coals", "any_coal"):
        return item in ("minecraft:coal", "minecraft:charcoal")
    return item in selector.split("|")


def _clear_grid(client, menu):
    for slot in range(1, menu.grid_size + 1):
        if not menu.slots[slot][1]:
            continue
        if not _click(client, menu, slot, "QUICK_MOVE"):
            return None
        menu = _wait_menu(client, menu, lambda current: current.slots[slot][1] == 0)
        if menu is None:
            return None
    return menu


def _place_one(client, menu, source, target):
    item, count = menu.slots[source]
    if not _click(client, menu, source, "PICKUP"):
        return None
    if not _click(client, menu, target, "PICKUP", 1):
        return None
    if count > 1 and not _click(client, menu, source, "PICKUP"):
        return None
    return _wait_menu(
        client, menu,
        lambda current: current.slots[target] == (item, 1) and _cursor_empty(current),
    )


def _collect_one(client, menu, result_id, placements, output):
    for selector, target in placements:
        source = next(
            (slot for slot in _player_slots(menu)
             if slot in menu.ingredients and menu.slots[slot][1] and _matches(selector, menu.slots[slot][0])),
            None,
        )
        if source is None:
            return None
        menu = _place_one(client, menu, source, target)
        if menu is None:
            return None
    menu = _wait_menu(client, menu, lambda current: current.slots[0] == (result_id, output))
    if menu is None:
        return None
    target_count = _counts(menu)[result_id] + output
    if not _click(client, menu, 0, "QUICK_MOVE"):
        raise RuntimeError(f"Unverified collection for {result_id}, refusing duplicate fallback")
    collected = _wait_menu(client, menu, lambda current: _counts(current)[result_id] >= target_count)
    if collected is None:
        raise RuntimeError(f"Unverified collection for {result_id}, refusing duplicate fallback")
    return collected


def _collect_by_click(client, menu, result_id, placements, crafts, output):
    for completed in range(crafts):
        # A recipe can return items to its ingredient slots.
        menu = _clear_grid(client, menu) if _cursor_empty(menu) else None
        if menu is not None:
            menu = _collect_one(client, menu, result_id, placements, output)
        if menu is None:
            if completed:
                raise RuntimeError(
                    f"Collected {completed}/{crafts} recipes for {result_id}, refusing duplicate fallback"
                )
            return False
    return True


def craft_recipe(client, result_id, placements, crafts=1, output_per_recipe=1,
                 *, player=False, try_bridge=True):
    """Craft an explicit recipe in the active menu and verify inventory collection."""
    placements = list(placements)
    targets = {slot for _, slot in placements}
    if (
        not placements or crafts <= 0 or output_per_recipe <= 0
        or len(targets) != len(placements)
        or not targets <= set(range(1, 5 if player else 10))
    ):
        return False
    menu = read_menu(client, player=player)
    if menu is None or not _cursor_empty(menu):
        return False
    counts = _counts(menu)
    protected = {item for item in counts if any(_matches(sel, item) for sel, _ in placements)}
    cobble = "minecraft:cobblestone"
    keep_cobble = max(8, crafts * sum(_matches(sel, cobble) for sel, _ in placements))
    if result_id == cobble:
        keep_cobble = counts[cobble]
    menu = ensure_output_space(
        client, menu, protected=protected | {result_id}, keep_cobble=keep_cobble
    )
    if menu is None:
        return False

    # Use a concrete bridge plan where all repeated cells can be supplied.
    remaining = _counts(menu, menu.ingredients)
    concrete = []
    for selector, target in placements:
        item = next((item for item in remaining
                     if remaining[item] >= crafts and _matches(selector, item)), None)
        if item is None:
            break
        concrete.append((item, target))
        remaining[item] -= crafts
    if try_bridge and len(concrete) == len(placements) and try_place_recipe(
        client, result_id, concrete, crafts, output_per_recipe
    ):
        return True

    # A retry-safe native failure may leave ingredients in the grid.
    menu = read_menu(client, identity=menu.identity)
    if menu is None:
        return False
    try:
        return _collect_by_click(client, menu, result_id, placements, crafts, output_per_recipe)
    finally:
        # Close table menus to return unfinished ingredients to the player.
        # Leave a different menu alone if the active handler changed.
        try:
            current = read_menu(client, identity=menu.identity)
            if current is not None and not player:
                client.transport.dispatch("close_screen", {})
            elif current is not None and _cursor_empty(current):
                _clear_grid(client, current)
        except Exception:
            logger.debug("Unable to clean up crafting menu", exc_info=True)


def craft_catalog_recipe(client, item_id, *, alternatives=()):
    """Craft one operation of a known recipe in the open crafting table."""
    menu = read_menu(client, player=False)
    if menu is None:
        return False
    counts = _counts(menu, menu.ingredients)
    for slot in menu.ingredients.intersection(range(1, menu.grid_size + 1)):
        item, count = menu.slots[slot]
        counts[item] += count
    for output in (item_id, *alternatives):
        spec = manual_spec(output, counts)
        if spec:
            return craft_recipe(client, output, spec["placements"], output_per_recipe=spec["output"])
    return False


def open_player_grid(client):
    for _ in range(10):
        if read_menu(client, player=True) is not None:
            return True
        client.transport.dispatch("close_screen", {})
        time.sleep(0.35)
    return False


def craft_planks(client, plank_id, output_count=4):
    recipe = RECIPES.get(plank_id)
    if not recipe or not plank_id.endswith("_planks"):
        return False
    inputs = [cell for cell in recipe["grid"] if cell]
    if len(inputs) != 1 or not open_player_grid(client):
        return False
    output = recipe["output"]
    crafts = (max(1, int(output_count)) + output - 1) // output
    return craft_recipe(client, plank_id, [(inputs[0], 1)], crafts, output, player=True)


def craft_table(client):
    item_id = "minecraft:crafting_table"
    recipe = RECIPES[item_id]
    return open_player_grid(client) and craft_recipe(
        client, item_id, [(selector, slot) for slot, selector in enumerate(recipe["grid"], 1)],
        player=True, try_bridge=False,
    )
