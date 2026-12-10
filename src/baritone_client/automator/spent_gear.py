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

Retired armour piles up the same way. Armour upkeep crafts a replacement once
a worn piece falls to the combat floor, and the old piece lands in the pack.
Live A1 2026-12-09: ten iron pieces at 39-62 uses, beside a worn set at
103-191, held 10 of 29 used slots. Every iron trip was refused for space
while seven home chests had about 44 free slots.

Only the house-wall chests were offered spent gear at first, and those were
full; the 10 and 22 free slots were in two other home chests. So
``bank_spent_gear_at_home`` offers it to the home chests the storage catalog
last saw with room, the roomiest first.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, List, Set, Tuple

ARROWS = frozenset({"minecraft:arrow", "minecraft:spectral_arrow", "minecraft:tipped_arrow"})
#: Armour retired by wear. Leather boots stop freezing and gold is the piglin
#: ward, so a carried leather or golden piece is never retired, however worn.
RETIRED_ARMOR = frozenset({"chainmail", "iron", "diamond", "netherite"})
#: Home bounds, the same as the spoil purge and the prep's storage gate.
HOME_RADIUS = 32.0
HOME_VERTICAL = 8.0
#: Chests visited per call; a stale catalog row costs one wasted visit.
MAX_HOME_CHESTS = 3


def spent_gear(entries: Iterable[dict], worn: Iterable[dict] = ()) -> Set[Tuple[str, int]]:
    """``(id, damage)`` of carried tool stacks that nothing will use again.

    A pickaxe at or under the return reserve is spent only beside a durable
    stone-or-better pickaxe, and a sword at or under ``WORN_OUT_USES`` only
    beside a weapon above it. A bow at or under ``WORN_OUT_USES`` is spent
    when no arrows are carried or a better bow is. A carried armour piece at
    or under the combat floor is spent only while ``worn`` (the bridge's
    ``armor`` list) has a piece for that slot of at least its tier above the
    floor. Unknown wear never counts.
    """
    from ..common.combat_loadout import remaining_durability
    from ..common.inventory import MIN_COMBAT_ARMOR_DURABILITY, _armor_identity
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
    spent = {
        (item_id, damage)
        for item_id, damage, uses in tools
        for kind, floor, gone in rules
        if kind(item_id) and gone and uses <= floor
    }
    covered: dict = {}  # armour slot -> best tier worn above the floor
    for item in worn or ():
        identity = _armor_identity(str(item.get("id", ""))) if isinstance(item, dict) else None
        if identity and type(item.get("count")) is int and item["count"] > 0 and type(item.get("damage")) is int:
            uses = remaining_durability(item)
            if uses is not None and uses > MIN_COMBAT_ARMOR_DURABILITY:
                covered[identity[1]] = max(covered.get(identity[1], 0), identity[2])
    for item_id, damage, uses in tools:
        identity = _armor_identity(item_id)
        if (identity and identity[0] in RETIRED_ARMOR and uses <= MIN_COMBAT_ARMOR_DURABILITY
                and covered.get(identity[1], 0) >= identity[2]):
            spent.add((item_id, damage))
    return spent


def _carried_spent(client: Any) -> Tuple[list, Set[Tuple[str, int]]]:
    """``(worn, spent)`` from one fresh inventory read; nothing is spent when unread."""
    from ..inventory_evidence import unwrap_inventory, valid_inventory

    raw = client.transport.dispatch("get_inventory", {})
    data = unwrap_inventory(raw)
    if not valid_inventory(raw) or not isinstance(data, dict) or not isinstance(data.get("inventory"), list):
        return [], set()
    carried = [e for e in data["inventory"] if isinstance(e, dict)
               and type(e.get("slot")) is int and 0 <= e["slot"] < 36]
    worn = data.get("armor") if isinstance(data.get("armor"), list) else []
    return worn, spent_gear(carried, worn)


def home_chests_with_room(catalog: Any, anchor) -> List[Tuple[int, int, int]]:
    """Home chests the catalog last saw with a free slot: roomiest, then nearest, first."""
    found = []
    for row in catalog.list_containers():
        try:
            position = (int(row["x"]), int(row["y"]), int(row["z"]))
            room = int(row.get("capacity_slots") or 0) - int(row.get("occupied_slots") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        kind = str(row.get("container_type", ""))
        if ("overworld" not in str(row.get("dimension", ""))
                or not kind.endswith(("chest", "barrel")) or kind.endswith("ender_chest")
                or math.hypot(position[0] - anchor[0], position[2] - anchor[2]) > HOME_RADIUS
                or abs(position[1] - anchor[1]) > HOME_VERTICAL or room <= 0):
            continue
        found.append((-room, math.dist(position, anchor), position))
    return [position for _room, _distance, position in sorted(found)]


def bank_spent_gear_at_home(client: Any, state: Any, anchor) -> int:
    """Bank spent gear in home chests with room; return the stacks moved.

    The catalog only picks where to look: each chest is opened and every
    move is verified, so a stale row costs one visit and moves nothing.
    """
    from ..core.exceptions import CommandError

    if anchor is None or not _carried_spent(client)[1]:
        return 0  # the common case: no catalog read, no chest opened
    try:
        from ..common.storage_catalog import catalog_for

        chests = home_chests_with_room(catalog_for(client, state), anchor)
    except Exception as exc:  # the catalog is a hint; prep goes on without it
        print(f"IRON PREPARATION: spent-gear chest lookup deferred ({exc})")
        return 0
    moved = 0
    for chest in chests[:MAX_HOME_CHESTS]:
        try:
            moved += bank_spent_gear(client, chest, state=state)
        except CommandError as exc:
            print(f"IRON PREPARATION: spent-gear interaction rejected at {chest} ({exc})")
        if not _carried_spent(client)[1]:
            break
    return moved


def bank_spent_gear(client: Any, chest, *, state: Any = None) -> int:
    """Quick-move spent stacks into one verified chest; return the stacks moved."""
    from ..common import harness_ops
    from ..common.container_transfer import verified_quick_move

    worn, spent = _carried_spent(client)
    if not spent:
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
        # A chest screen shows no armour slots, so the worn set comes from the
        # inventory read; opening a chest does not change what is worn.
        wanted = spent_gear(player, worn)
        for stack in player:
            count = stack.get("count")
            if (type(count) is int and count > 0 and (stack.get("id"), stack.get("damage")) in wanted
                    and verified_quick_move(client, slot=stack["slot"], item_id=stack["id"],
                                            before_count=count, sync_id=None) == count):
                moved += 1
        from ..common.storage_catalog import observe_open_container

        # Record the chest even when it took nothing: a full chest whose
        # catalog row still shows room would be revisited on every prep.
        labels = {"label": "home_storage", "purpose": "general_storage"} if moved else {}
        try:
            observe_open_container(client, position, client.transport.dispatch("get_screen", {}),
                                   state=state, **labels)
        except Exception as exc:
            print(f"IRON PREPARATION: spent-gear catalog update deferred ({exc})")
    finally:
        harness_ops.close_container(client)
    if moved:
        print(f"IRON PREPARATION: banked {moved} spent gear stack(s) at {position}")
    return moved


__all__ = [
    "ARROWS", "HOME_RADIUS", "HOME_VERTICAL", "MAX_HOME_CHESTS", "RETIRED_ARMOR",
    "bank_spent_gear", "bank_spent_gear_at_home", "home_chests_with_room", "spent_gear",
]
