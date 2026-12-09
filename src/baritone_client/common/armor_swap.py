"""Exchange one exact carried armour stack into its armour slot.

Shared by ``equip_best_armor`` and the Nether piglin ward, which puts on a
golden helmet that the best-armour ranking would never choose.
"""

from __future__ import annotations

import time
from typing import Any, Dict


def _swap_click(client: Any, slot: int) -> None:
    client.transport.dispatch(
        "inventory_click", {"slot": slot, "type": "SWAP", "button": 0, "sync_id": 0}
    )


def swap_armor_in(client: Any, piece: str, item: Dict) -> None:
    """Wear carried ``item`` as ``piece``; raise unless it is observed worn.

    Stage the exact stack in hotbar zero, exchange it with the armour slot and
    restore the hotbar. SWAP needs neither a cursor nor an empty slot, so this
    works with a full pack. A failed or unobserved exchange raises and is not
    rolled back: unknown clicks need reconciliation, not more mutation.
    """
    from .inventory import _PLAYER_ARMOR_CONTAINER_SLOTS, get_equipped_armor_details

    inventory_slot = int(item["slot"])
    if not 0 <= inventory_slot < 36:
        raise ValueError("Armor candidate is not in player inventory")
    player_slot = 36 + inventory_slot if 0 <= inventory_slot <= 8 else inventory_slot
    staged = inventory_slot != 0
    if staged:
        _swap_click(client, player_slot)
    _swap_click(client, _PLAYER_ARMOR_CONTAINER_SLOTS[piece])
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        worn = get_equipped_armor_details(client).get(piece, {})
        if (
            worn.get("id") == item["id"]
            and worn.get("damage", 0) == item.get("damage", 0)
            and worn.get("components", {}) == item.get("components", {})
        ):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("Selected armor was not observed equipped")
    if staged:
        _swap_click(client, player_slot)
