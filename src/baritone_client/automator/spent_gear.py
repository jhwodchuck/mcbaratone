"""Bank carried tools that nothing will use again, chosen by wear, not id.

Spent tools ride along forever. ``equip_best_pickaxe`` takes the most durable
pickaxe and the tunnel miner refuses one at or under
``PICKAXE_RETURN_RESERVE``. Combat refuses a sword at or under
``WORN_OUT_USES``, and a bow is no weapon without arrows. So the worn stack is
never used up and never put away: the bank lists name no tools, and a by-id
deposit could not tell the spent twin from the good one anyway.

Live A1 2026-12-07: three bows at 3-16 uses with no arrows, a stone pickaxe at
19 uses beside a new one, and a stone sword at 16 uses beside an iron sword
held 5 of the 27 used slots. Iron trips need 10 free slots and had 9, and
every bank list moved 0 stacks.
"""

from __future__ import annotations

from typing import Any, Iterable, Set, Tuple

ARROWS = frozenset({"minecraft:arrow", "minecraft:spectral_arrow", "minecraft:tipped_arrow"})


def spent_gear(entries: Iterable[dict]) -> Set[Tuple[str, int]]:
    """``(id, damage)`` of carried tool stacks that nothing will use again.

    A pickaxe at or under the return reserve is spent only beside a durable
    stone-or-better pickaxe, and a sword at or under ``WORN_OUT_USES`` only
    beside a weapon above it. A bow at or under ``WORN_OUT_USES`` is spent
    when no arrows are carried or a better bow is. Unknown wear never counts.
    """
    from ..common.combat_loadout import remaining_durability
    from ..common.tunnel_miner import MINING_PICKAXES, PICKAXE_RETURN_RESERVE
    from .weapon_upkeep import WORN_OUT_USES

    carried = [e for e in entries if isinstance(e, dict) and int(e.get("count", 0) or 0) > 0]
    tools = [(e, remaining_durability(e)) for e in carried if type(e.get("damage")) is int]
    tools = [(str(e.get("id", "")), e["damage"], uses) for e, uses in tools if uses is not None]

    def replaced(kind, floor: int) -> bool:
        return any(kind(item_id) and uses > floor for item_id, _damage, uses in tools)

    arrows = any(e.get("id") in ARROWS for e in carried)
    rules = (
        (lambda i: i.endswith("_pickaxe"), PICKAXE_RETURN_RESERVE,
         replaced(MINING_PICKAXES.__contains__, PICKAXE_RETURN_RESERVE)),
        (lambda i: i.endswith("_sword"), WORN_OUT_USES,
         replaced(lambda i: i.endswith(("_sword", "_axe")), WORN_OUT_USES)),
        (lambda i: i == "minecraft:bow", WORN_OUT_USES,
         not arrows or replaced(lambda i: i == "minecraft:bow", WORN_OUT_USES)),
    )
    return {
        (item_id, damage)
        for item_id, damage, uses in tools
        for kind, floor, gone in rules
        if kind(item_id) and gone and uses <= floor
    }


def bank_spent_gear(client: Any, chest, *, state: Any = None) -> int:
    """Quick-move spent stacks into one verified chest; return the stacks moved."""
    from ..common import harness_ops
    from ..common.container_transfer import verified_quick_move
    from ..inventory_evidence import unwrap_inventory, valid_inventory

    raw = client.transport.dispatch("get_inventory", {})
    data = unwrap_inventory(raw)
    if not valid_inventory(raw) or not isinstance(data, dict):
        return 0
    carried = [e for e in data.get("inventory") or [] if isinstance(e, dict)
               and type(e.get("slot")) is int and 0 <= e["slot"] < 36]
    if not isinstance(data.get("inventory"), list) or not spent_gear(carried):
        return 0  # nothing spent, or no evidence: never open a chest for it
    position = tuple(int(axis) for axis in chest)
    moved = 0
    try:
        if not harness_ops.open_container(client, position, timeout=4.0):
            return 0
        opened = harness_ops.open_container_slots(client)
        if opened is None or opened[1] not in (27, 54):
            return 0
        slots, chest_slots = opened
        player = [s for s in slots if isinstance(s, dict) and type(s.get("slot")) is int and s["slot"] >= chest_slots]
        # Judge wear from the open screen itself: these are the stacks clicked.
        wanted = spent_gear(player)
        for stack in player:
            count = stack.get("count")
            if (type(count) is int and count > 0 and (stack.get("id"), stack.get("damage")) in wanted
                    and verified_quick_move(client, slot=stack["slot"], item_id=stack["id"],
                                            before_count=count, sync_id=None) == count):
                moved += 1
        if moved:
            from ..common.storage_catalog import observe_open_container

            try:
                observe_open_container(client, position, client.transport.dispatch("get_screen", {}),
                                       state=state, label="home_storage", purpose="general_storage")
            except Exception as exc:
                print(f"IRON PREPARATION: spent-gear catalog update deferred ({exc})")
    finally:
        harness_ops.close_container(client)
    if moved:
        print(f"IRON PREPARATION: banked {moved} spent tool stack(s) at {position}")
    return moved


__all__ = ["ARROWS", "bank_spent_gear", "spent_gear"]
