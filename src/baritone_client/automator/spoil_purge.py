"""Throw digging spoil out of full home chests so banking can work again.

Live A1 2026-10-21: every home chest was 27/27, mostly with spoil (about
3674 cobblestone, 2896 seeds, 950 granite/diorite/andesite/tuff, 654 cobbled
deepslate, 547 dirt and 488 leaf litter). Nothing carried could be banked, so
the iron trip's ten-slot gate refused 45 times in 14 hours while the pack
held four stacks of surplus carrots.

Spoil is thrown straight out of the open chest (a container-slot THROW), so
it needs no pack space. Callers run this only when a trip is about to leave,
so the thrown stacks despawn while the bot is away instead of being picked
back up at home. Each open chest keeps its own observed working reserve.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional, Tuple

#: Minimum retained in this chest. Never rely on other catalog snapshots
#: or player slots for a reserve when deciding to discard a stack.
SPOIL_FLOORS: Dict[str, int] = {
    "minecraft:cobblestone": 512,
    "minecraft:cobbled_deepslate": 128,
    "minecraft:dirt": 128,
    "minecraft:wheat_seeds": 128,
    "minecraft:gravel": 64,
    "minecraft:granite": 0,
    "minecraft:diorite": 0,
    "minecraft:andesite": 0,
    "minecraft:tuff": 0,
    "minecraft:leaf_litter": 0,
}
HOME_RADIUS = 32.0
HOME_VERTICAL = 8.0


def _home_spoil_chests(catalog, anchor):
    """Use cataloged stock only to rank potentially useful visits."""
    from .spent_gear import reserved_home_cells

    reserved = reserved_home_cells(catalog)
    chests = []
    for row in catalog.list_containers():
        try:
            position = (int(row["x"]), int(row["y"]), int(row["z"]))
            capacity, occupied = int(row.get("capacity_slots") or 0), int(row.get("occupied_slots") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if (row.get("dimension") not in ("minecraft:overworld", "overworld")
                or position in reserved
                or math.hypot(position[0] - anchor[0], position[2] - anchor[2]) > HOME_RADIUS
                or abs(position[1] - anchor[1]) > HOME_VERTICAL
                or capacity <= 0 or occupied < capacity - 1):
            continue
        held = catalog.container_inventory(position, dimension=str(row.get("dimension")))
        spoil = sum(count for item, count in held.items() if item in SPOIL_FLOORS)
        if spoil:
            chests.append((spoil, position))
    return [position for _spoil, position in sorted(chests, reverse=True)]


def _slot_emptied(client, slot: int, sync_id: int, capacity: int) -> Optional[Dict[str, Any]]:
    """Return the fresh screen once ``slot`` reads empty, else None."""
    from ..common.chest_pairs import complete_screen

    for _ in range(10):
        raw = client.transport.dispatch("get_screen", {})
        try:
            data = complete_screen(raw, capacity)
        except ValueError:
            return None
        live_sync = data.get("sync_id", raw.get("sync_id"))
        if type(live_sync) is not int or live_sync != sync_id:
            return None
        if any(s["slot"] == slot and s["count"] == 0 for s in data["slots"]):
            return raw
        time.sleep(0.1)
    return None


def purge_home_spoil(client: Any, state: Any, anchor: Tuple[float, float, float], max_stacks: int) -> List[Tuple[int, int, int]]:
    """Throw up to ``max_stacks`` spoil stacks out of full home chests.

    Returns the chests that now have room, so the caller banks into them.
    """
    from ..common.chest_pairs import complete_screen
    from ..common.container_reads import open_verified_container
    from ..common.harness_ops import close_container
    from ..common.storage_catalog import catalog_for, observe_open_container

    if max_stacks <= 0 or anchor is None:
        return []
    catalog = catalog_for(client, state)
    thrown = 0
    emptied_chests: List[Tuple[int, int, int]] = []
    for position in _home_spoil_chests(catalog, anchor):
        if thrown >= max_stacks:
            break
        raw = open_verified_container(client, position, attempts=1, allow_recovery_access=False)
        if raw is None:
            continue
        try:
            try:
                data = complete_screen(raw)
            except ValueError:
                continue
            slots = data["slots"]
            chest_slots = len(slots) - 36
            sync_id = data.get("sync_id", raw.get("sync_id"))
            if type(sync_id) is not int or sync_id <= 0:
                continue
            if sum(s["count"] > 0 for s in slots if s["slot"] < chest_slots) < chest_slots - 1:
                observe_open_container(client, position, raw, state=state)
                continue  # Stale catalog. The open chest already has room.
            final = raw
            for entry in list(slots):
                slot, item, count = int(entry.get("slot", -1)), entry.get("id"), int(entry.get("count", 0) or 0)
                if thrown >= max_stacks:
                    break
                if slot >= chest_slots or count <= 0 or item not in SPOIL_FLOORS:
                    continue
                # Recompute from the original screen or the latest confirmed
                # throw. Other actors may have removed part of the reserve.
                live = complete_screen(final, chest_slots)["slots"]
                if entry not in live:
                    return emptied_chests  # Another actor replaced or moved this stack.
                remaining = sum(s["count"] for s in live if s["slot"] < chest_slots
                                and s["slot"] != slot and s["id"] == item and s["count"] <= 64)
                if count > 64 or remaining < SPOIL_FLOORS[item]:
                    continue
                payload = {"slot": slot, "type": "THROW", "button": 1, "sync_id": sync_id}
                client.transport.dispatch("inventory_click", payload)
                emptied = _slot_emptied(client, slot, sync_id, chest_slots)
                if emptied is None:
                    return emptied_chests  # Never spend an uncertain reserve again.
                thrown += 1
                final = emptied
                if position not in emptied_chests:
                    emptied_chests.append(position)
            try:
                observe_open_container(client, position, final, state=state)
            except Exception as exc:
                print(f"STORAGE: catalog refresh after spoil purge failed ({exc})")
        finally:
            close_container(client)
    if thrown:
        print(f"STORAGE: threw {thrown} spoil stack(s) out of {len(emptied_chests)} full home chest(s)")
    return emptied_chests
