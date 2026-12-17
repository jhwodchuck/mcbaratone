"""Optional routine meals that leave the selected hotbar item alone."""

import time

from .chest_pairs import _data
from .combat_action import dispatch_held_item_use


def _use_meal(client, item):
    """Verify hunger and release. The offhand owner checks consumption and restoration."""
    before = _data(client.transport.dispatch("get_state", {}))
    hunger = before.get("food_level")
    health = before.get("health")
    if (type(hunger) is not int or not 12 <= hunger < 20 or before.get("is_using_item") is not False
            or before.get("is_dead") is not False or type(health) not in (int, float) or not 16 <= health <= 20
            or before.get("dimension") != "minecraft:overworld" or before.get("is_pathing") is not False
            or before.get("is_on_ground") is not True or before.get("screen") != "none"):
        return False

    # The held-use driver waits for the scheduled release even on timeout.
    # A slow server can leave the entity using the item for several more ticks.
    receipt = _data(dispatch_held_item_use(client, 1600, hand="OFF_HAND"))
    for attempt in range(6):
        if attempt:
            time.sleep(0.1)
        after = _data(client.transport.dispatch("get_state", {}))
        if after.get("is_dead") is not False:
            return False
        food = after.get("food_level")
        if (after.get("is_using_item") is False and type(food) is int and hunger < food <= 20):
            return (receipt.get("holding") is True and receipt.get("is_using_item") is True
                    and receipt.get("hand") == receipt.get("active_hand") == "OFF_HAND"
                    and receipt.get("held_item") == item)
    return False


def try_meal(client, item):
    """Return None only when the original main-hand meal is still safe to attempt."""
    from .offhand import enabled, try_offhand

    if not enabled():
        return None
    from ..automator.end_readiness import CARROT, PREPARED_FOOD_ITEMS

    if item != CARROT and (item not in PREPARED_FOOD_ITEMS or item == "minecraft:golden_apple"):
        return None
    return try_offhand(client, item, "food", lambda: _use_meal(client, item))
