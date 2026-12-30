"""Bounded container transfers that avoid one bot hoarding shared supplies."""

from __future__ import annotations

import time
from typing import Any, Iterable, Mapping, Sequence

from .chest_pairs import complete_screen
from .container_reads import open_verified_container
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

Position = tuple[int, int, int]


def count_item(client: Any, item_id: str) -> int:
    """Resolve the inventory helper lazily to avoid a module import cycle."""
    from .inventory import count_item as inventory_count_item

    return inventory_count_item(client, item_id)


def _screen_data(client: Any, *, screen=None, complete=False) -> tuple[list[Mapping[str, Any]], int, Any] | None:
    if screen is None:
        screen = client.transport.dispatch("get_screen", {})
    try:
        data = complete_screen(screen) if complete else screen.get("data", screen)
    except ValueError:
        return None
    slots = list(data.get("slots", ()) or ())
    total = int(data.get("total_slots") or len(slots))
    container_slots = total - 36
    if container_slots not in (27, 54):
        return None
    sync_id = data.get("sync_id", screen.get("sync_id"))
    if complete and (type(sync_id) is not int or sync_id <= 0):
        return None
    return slots, container_slots, sync_id


def _player_target_slot(
    slots: Sequence[Mapping[str, Any]],
    container_slots: int,
    item_id: str,
    needed: int,
) -> int | None:
    """Find a player slot that can receive ``needed`` right-click deposits."""
    empty: int | None = None
    for item in slots:
        slot = int(item.get("slot", -1))
        if slot < container_slots:
            continue
        current_id = str(item.get("id", "minecraft:air"))
        count = int(item.get("count", 0) or 0)
        if current_id == item_id:
            capacity = int(item.get("max_count", 64) or 64) - count
            if capacity >= needed:
                return slot
        if empty is None and (not current_id or current_id == "minecraft:air" or count <= 0):
            empty = slot
    return empty


def _container_target_slot(
    slots: Sequence[Mapping[str, Any]],
    container_slots: int,
    item_id: str,
    needed: int,
) -> int | None:
    """Find a container slot that can receive ``needed`` right-click deposits."""
    empty: int | None = None
    for item in slots:
        slot = int(item.get("slot", -1))
        if slot >= container_slots:
            continue
        current_id = str(item.get("id", "minecraft:air"))
        count = int(item.get("count", 0) or 0)
        if current_id == item_id:
            capacity = int(item.get("max_count", 64) or 64) - count
            if capacity >= needed:
                return slot
        if empty is None and (not current_id or current_id == "minecraft:air" or count <= 0):
            empty = slot
    return empty


def _click(client: Any, slot: int, click_type: str, button: int, sync_id: Any) -> None:
    payload = {"slot": int(slot), "type": click_type, "button": int(button)}
    if sync_id is not None:
        payload["sync_id"] = sync_id
    client.transport.dispatch("inventory_click", payload)


def verified_quick_move(
    client: Any,
    *,
    slot: int,
    item_id: str,
    before_count: int,
    sync_id: Any,
    expected_damage: int | None = None,
    source_guard=None,
) -> int:
    """Quick-move one stack and return only its observed count delta."""
    opened = _screen_data(client, complete=expected_damage is not None)
    if opened is None:
        return 0
    slots, container_slots, live_sync_id = opened
    source = next((item for item in slots if int(item.get("slot", -1)) == slot), None)
    if (source is None or source.get("id") != item_id
            or int(source.get("count", 0)) != before_count
            or (expected_damage is not None and (
                type(expected_damage) is not int or type(source.get("damage")) is not int
                or source["damage"] != expected_damage))
            or (sync_id is not None and sync_id != live_sync_id)):
        return 0
    if source_guard is not None and not source_guard(
            source, [item for item in slots if item["slot"] >= container_slots]):
        return 0
    if not any(_quick_move_destination(source, item, container_slots) for item in slots):
        return 0
    _click(client, slot, "QUICK_MOVE", 0, live_sync_id)
    time.sleep(0.05)
    opened = _screen_data(client, complete=expected_damage is not None)
    if opened is None or opened[1:] != (container_slots, live_sync_id):
        return 0
    updated_entry = next(
        (item for item in opened[0] if int(item.get("slot", -1)) == slot),
        None,
    )
    if updated_entry is None:
        return 0
    updated_id = updated_entry.get("id")
    updated_count = int(updated_entry.get("count", 0) or 0) if updated_entry else 0
    return before_count if updated_id != item_id else before_count - updated_count


def _quick_move_destination(source, target, container_slots: int) -> bool:
    """A full chest may accept one item type while rejecting another.

    Do not dispatch a known no-op: the bridge correctly cannot verify an
    inventory change for a shift-click that has nowhere to put its stack.
    Missing slot/capacity evidence never implies room for a stack merge.
    """
    source_slot = int(source.get("slot", -1))
    target_slot = int(target.get("slot", -1))
    if not 0 <= target_slot < container_slots + 36:
        return False
    if (source_slot < container_slots) == (target_slot < container_slots):
        return False
    count = int(target.get("count", 0) or 0)
    if target.get("id") in ("", "minecraft:air") and count == 0:
        return True
    if source.get("id") != target.get("id"):
        return False
    if any(source.get(key, default) != target.get(key, default) for key, default in (
        ("components", {}), ("enchantments", []), ("stored_enchantments", []), ("damage", 0),
    )):
        return False
    # ``components`` lists only a few kinds. Two strengths of ominous bottle
    # look alike in it but never merge, and the hash covers every component.
    if source.get("component_hash") != target.get("component_hash"):
        return False
    return 0 < count < int(target.get("max_count", 1) or 1)


def verified_partial_move(
    client: Any,
    *,
    slot: int,
    item_id: str,
    before_count: int,
    transfer_count: int,
    sync_id: Any,
) -> int:
    """Deposit only ``transfer_count`` of a player stack, leaving the rest.

    ``verified_quick_move`` shift-clicks an entire stack, which cannot honor a
    retain floor when the whole holding sits in one slot -- the common case,
    since Minecraft auto-merges same-item stacks together. This finds a
    container slot that can accept ``transfer_count`` and splits the stack
    into it with ordinary pickup/place clicks, mirroring the withdraw-side
    split in ``withdraw_bounded_items``.
    """
    opened = _screen_data(client)
    if opened is None:
        return 0
    slots, container_slots, live_sync_id = opened
    source = next((entry for entry in slots if entry.get("slot") == slot), None)
    if (type(live_sync_id) is not int or live_sync_id <= 0
            or (sync_id is not None and (type(sync_id) is not int or sync_id != live_sync_id))
            or not container_slots <= slot < container_slots + 36
            or source is None or source.get("id") != item_id
            or source.get("count") != before_count or not 0 < transfer_count < before_count):
        return 0
    target_slot = _container_target_slot(slots, container_slots, item_id, transfer_count)
    if target_slot is None:
        return 0
    _click(client, slot, "PICKUP", 0, live_sync_id)
    for _ in range(transfer_count):
        _click(client, target_slot, "PICKUP", 1, live_sync_id)
    _click(client, slot, "PICKUP", 0, live_sync_id)
    time.sleep(0.05)
    opened = _screen_data(client)
    if opened is None or opened[1:] != (container_slots, live_sync_id):
        return 0
    updated_entry = next(
        (item for item in opened[0] if int(item.get("slot", -1)) == slot),
        None,
    )
    if updated_entry is None or updated_entry.get("id") != item_id:
        return 0
    return transfer_count if updated_entry.get("count") == before_count - transfer_count else 0


def deposit_stack_respecting_reserve(
    client: Any,
    *,
    slot: int,
    item_id: str,
    count: int,
    totals: Mapping[str, int],
    retains: Mapping[str, int],
    sync_id: Any,
) -> int | None:
    """Move as much of a stack as clears its retain floor.

    Returns ``None`` when the floor protects the whole stack -- the caller
    should move on to the next item without treating this as a full chest.
    Otherwise attempts a transfer and returns the number of items actually
    moved: a full shift-click when that clears the whole slot, or a split
    transfer via ``verified_partial_move`` when only part of it does, since
    Minecraft auto-merges same-item stacks into one slot and a shift-click
    cannot leave a remainder behind.
    """
    surplus = totals.get(item_id, 0) - retains.get(item_id, 0)
    if surplus <= 0:
        return None
    transfer = min(count, surplus)
    if transfer >= count:
        return verified_quick_move(
            client, slot=slot, item_id=item_id, before_count=count, sync_id=sync_id
        )
    return verified_partial_move(
        client,
        slot=slot,
        item_id=item_id,
        before_count=count,
        transfer_count=transfer,
        sync_id=sync_id,
    )


def withdraw_bounded_items(
    client: Any,
    chest: Position,
    accepted_items: Iterable[str],
    *,
    target_total: int,
    open_attempts: int = 3,
    allow_recovery_access: bool = True,
    require_plain_feed: bool = False,
    require_single_chest: bool = False,
) -> int:
    """Withdraw only enough accepted items to reach ``target_total``.

    Shift-click is retained for stacks no larger than the shortfall. Larger
    stacks are split through normal left/right inventory clicks and the
    remainder is returned to the source slot for the next bot.
    """
    accepted = tuple(dict.fromkeys(str(item_id) for item_id in accepted_items))
    target_total = max(1, int(target_total))
    before = sum(count_item(client, item_id) for item_id in accepted)
    if before >= target_total:
        return 0
    try:
        client.transport.dispatch("close_screen", {})
        screen = open_verified_container(
            client, chest, attempts=1, allow_recovery_access=allow_recovery_access,
        )
        if screen is None:
            return -1
        opened = _screen_data(client, screen=screen, complete=True)
        if opened is None:
            return -1
        if require_single_chest:
            from .chest_pairs import _block

            if opened[1] != 27 or _block(client, chest)[:2] != ("minecraft:chest", "single"):
                return -1
        carried = before
        moved = 0
        while carried < target_total:
            slots, container_slots, sync_id = opened
            item = next(
                (
                    candidate
                    for candidate in slots
                    if 0 <= int(candidate.get("slot", -1)) < container_slots
                    and str(candidate.get("id", "")) in accepted
                    and (not require_plain_feed or candidate.get("plain_for_feed") is True)
                    and int(candidate.get("count", 0) or 0) > 0
                ),
                None,
            )
            if item is None:
                break
            source_slot = int(item.get("slot", -1))
            item_id = str(item.get("id", ""))
            stack_count = int(item.get("count", 0) or 0)
            shortfall = target_total - carried
            transfer = min(shortfall, stack_count)
            if transfer == stack_count:
                _click(client, source_slot, "QUICK_MOVE", 0, sync_id)
            else:
                target_slot = _player_target_slot(
                    slots, container_slots, item_id, transfer
                )
                if target_slot is None:
                    break
                _click(client, source_slot, "PICKUP", 0, sync_id)
                for _ in range(transfer):
                    _click(client, target_slot, "PICKUP", 1, sync_id)
                _click(client, source_slot, "PICKUP", 0, sync_id)
            time.sleep(0.05)
            updated = _screen_data(client, complete=True)
            if updated is None or updated[1:] != (container_slots, sync_id):
                break
            opened = updated
            updated_item = next(
                (
                    candidate
                    for candidate in updated[0]
                    if int(candidate.get("slot", -1)) == source_slot
                ),
                None,
            )
            updated_id = str(updated_item.get("id", "")) if updated_item else ""
            updated_count = int(updated_item.get("count", 0) or 0) if updated_item else 0
            actual = stack_count if updated_id != item_id else stack_count - updated_count
            if actual <= 0:
                break
            carried += actual
            moved += actual
        return moved
    finally:
        try:
            client.transport.dispatch("close_screen", {})
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            pass


def withdraw_bounded_food(
    client: Any,
    chest: Position,
    accepted_items: Iterable[str],
    *,
    target_total: int,
    open_attempts: int = 3,
    allow_recovery_access: bool = True,
) -> int:
    """Backward-compatible food-specific wrapper."""
    return withdraw_bounded_items(
        client,
        chest,
        accepted_items,
        target_total=target_total,
        open_attempts=open_attempts,
        allow_recovery_access=allow_recovery_access,
    )


__all__ = [
    "deposit_stack_respecting_reserve",
    "verified_partial_move",
    "verified_quick_move",
    "withdraw_bounded_food",
    "withdraw_bounded_items",
]
