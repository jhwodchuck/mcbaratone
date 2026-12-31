"""Restore a missing bread workstation without changing the house layout."""

from ..inventory_evidence import _carried_slots

TABLE = "minecraft:crafting_table"


def _carrying(client):
    slots = _carried_slots(client.transport.dispatch("get_inventory", {}))
    return any(s["id"] == TABLE and s["count"] > 0 for s in slots or ())


def repair_target(client, state, origin):
    from .farming import _block_data

    x, y, z = origin
    target = (x + 1, y + 1, z + 1)
    saved = state.custom_data["structures"]["starter_house"].get("crafting_table")
    if not isinstance(saved, (tuple, list)) or tuple(saved) != target:
        return None
    if _block_data(client, *target).get("id") != "minecraft:air" or not _carrying(client):
        return None
    return target


def restore_table(client, origin, target, stand, survival_ready):
    """One placement only. Unknown enclosure or placement never authorizes craft."""
    from .food_workstation import _door_interaction_safe, _fresh_safe_position, _safe_stand_block
    from .inventory import select_item
    from .survival_farm import _enclosure_bounds
    from math import floor

    from .farming import _block_data

    x, y, z = origin
    live = client.transport.dispatch("get_state", {})
    if _enclosure_bounds(client, live, strict=True) != (x, x + 6, y + 1, z, z + 6):
        return False
    for dx in range(1, 6):
        for dz in range(1, 6):
            block = _block_data(client, x + dx, y + 1, z + dz)
            if block.get("loaded") is not True or not block.get("id") or block["id"] == TABLE:
                return False
    if not _carrying(client) or not select_item(client, TABLE, allow_swap=True):
        return False
    if not _door_interaction_safe(client, survival_ready) or not _safe_stand_block(client, target):
        return False
    here = _fresh_safe_position(client, require_grounded=True)
    if here is None or tuple(map(floor, here)) != stand:
        return False
    tx, ty, tz = target
    client.transport.dispatch("place_block", {"x": tx, "y": ty, "z": tz, "block": TABLE})
    return _block_data(client, *target).get("id") == TABLE
