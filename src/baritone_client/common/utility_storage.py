"""Open explicitly chosen containers and transfer to a specific slot."""

import time

from .utility_blocks import FAMILIES
from .utility_menus import _move, get_screen
from .workstations import _data

_TYPES = {
    "ChestMenu": {"chest", "trapped_chest", "copper_chest", "barrel", "ender_chest"},
    "ShulkerBoxMenu": {"shulker_box"},
    "DispenserMenu": {"dispenser", "dropper"},
    "HopperMenu": {"hopper"},
}
_BLOCK_MENU = {
    identifier: menu
    for menu, families in _TYPES.items()
    for family in families
    for identifier in FAMILIES[family].ids
}
UTILITY_STORAGE_BLOCKS = frozenset(_BLOCK_MENU)
_SIZES = {"ChestMenu": (63, 90), "ShulkerBoxMenu": (63,), "DispenserMenu": (45,), "HopperMenu": (41,)}


def _storage(screen):
    return (
        screen["type"] in _SIZES
        and screen["total_slots"] in _SIZES[screen["type"]]
        and screen.get("workstation") == "storage"
        and screen["cursor_empty"]
    )


def open_utility_storage(client, position):
    """Require an empty hand, no open container, and a freshly opened matching menu."""
    if len(position) != 3 or any(type(v) is not int for v in position):
        raise ValueError("Expected integer block position")
    dispatch = client.transport.dispatch
    if _data(dispatch("get_version", {})).get("capabilities", {}).get("utility_blocks_v1") is not True:
        raise ValueError("Bridge lacks block interaction guards")
    pos = dict(zip(("x", "y", "z"), position))
    block = _data(dispatch("get_block", pos))["id"]
    if block not in _BLOCK_MENU:
        raise ValueError("Unknown storage block")
    before = _data(dispatch("get_screen", {}))
    if before.get("sync_id") != 0 or before.get("cursor_empty") is not True or "sign_editor" in before:
        raise ValueError("Close the current menu first")
    result = _data(
        dispatch("interact_block", {**pos, "expected_block": block, "expected_item": "minecraft:air"})
    )
    if result.get("accepted") is not True:
        raise RuntimeError("Container interaction unconfirmed")
    for _ in range(25):
        if _data(dispatch("get_screen", {})).get("sync_id") == 0:
            time.sleep(0.08)
            continue
        screen = get_screen(client)
        if (
            not _storage(screen)
            or screen["type"] != _BLOCK_MENU[block]
            or _data(dispatch("get_block", pos)).get("id") != block
        ):
            raise RuntimeError("Unexpected container or menu")
        return screen
    raise TimeoutError("Container did not open")


def verified_transfer(
    client, *, source_slot, target_slot, item_id, quantity, sync_id, workstation_token
):
    """Move an exact quantity between player and container slots."""
    screen = get_screen(client)
    if (
        not _storage(screen)
        or screen["sync_id"] != sync_id
        or screen["workstation_token"] != workstation_token
    ):
        raise ValueError("Stale or incompatible storage menu")
    split = screen["total_slots"] - 36
    if (source_slot < split) == (target_slot < split):
        raise ValueError("Transfer must cross the player/container boundary")
    if (
        screen["type"] == "ShulkerBoxMenu"
        and target_slot < split
        and item_id in FAMILIES["shulker_box"].ids
    ):
        raise ValueError("Shulker boxes cannot be nested")
    _move(client, screen, source_slot, target_slot, item_id, quantity)
    return quantity
