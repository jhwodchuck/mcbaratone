"""Combine two retired home items in the player's 2x2 crafting grid.

Only standard iron or copper armour and stone/iron picks with positive bridge proof
that no custom components are present qualify. Older bridges cannot prove
this and leave the items alone. Never use unassigned or player-owned storage. No cursor
clicks, drops, or speculative retries after uncertain input.
"""

from __future__ import annotations

from collections import Counter
import time

from ..common.chest_pairs import _data, _valid_slot, complete_screen
from ..common.combat_action import exclusive_combat_action
from ..common.container_reads import open_verified_container
from ..common.container_transfer import verified_quick_move
from ..common.storage_catalog import catalog_for, observe_open_container
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..observability import emit_diagnostic
from .goal_reservations import protected_gear_slots
from .local_opportunity import LocalOpportunity, OpportunityKind
from .spent_gear import _home_rows, reserved_home_cells, spent_gear

SCORE = 165
DURABILITY = {
    "minecraft:copper_helmet": 121, "minecraft:copper_chestplate": 176,
    "minecraft:copper_leggings": 165, "minecraft:copper_boots": 143,
    "minecraft:iron_helmet": 165, "minecraft:iron_chestplate": 240,
    "minecraft:iron_leggings": 225, "minecraft:iron_boots": 195,
    "minecraft:iron_pickaxe": 250, "minecraft:stone_pickaxe": 131,
}
AIR = "minecraft:air"
OVERWORLD = "minecraft:overworld"


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _plain(stack):
    item = stack.get("id")
    damage = stack.get("damage")
    return (item in DURABILITY and stack.get("plain_for_repair") is True
            and stack.get("count") == 1 and stack.get("max_count") == 1
            and type(damage) is int and 0 <= damage < DURABILITY[item]
            and stack.get("max_damage") == DURABILITY[item]
            and stack.get("name") == item
            and stack.get("display_name") == item.split(":")[1].replace("_", " ").title()
            and stack.get("components") == {} and stack.get("enchantments") == []
            and stack.get("stored_enchantments") == []
            and not any(stack.get(k) for k in ("custom_name", "trim", "lore", "unbreakable", "custom_data")))


def _pair(slots, reserve, selected):
    groups = {}
    for s in slots:
        if (_plain(s) and s["damage"] > 0 and s["slot"] != selected
                and (s["id"], s["damage"]) in reserve):
            pool = groups.setdefault(s["id"], [])
            pool.append(s)
            if len(pool) == 2:
                return pool
    return None


def _inventory(client):
    data = _data(client.transport.dispatch("get_screen", {}))
    slots = data.get("slots")
    _require(data.get("type") == "InventoryMenu" and type(data.get("sync_id")) is int
             and data["sync_id"] == 0 and data.get("total_slots") == 46
             and isinstance(slots, list) and len(slots) == 46
             and all(_valid_slot(s) and s["slot"] == i for i, s in enumerate(slots))
             and data.get("cursor_empty") is True, "unverified_inventory_menu")
    return slots


def _read_pack(client):
    slots = _inventory(client)
    _require(all(not s["count"] for s in slots[:5]), "occupied_crafting_grid")
    selected = _data(client.transport.dispatch("get_inventory", {})).get("selected_slot")
    _require(type(selected) is int and 0 <= selected < 9, "unverified_selected_slot")
    return slots, 36 + selected


def _recoverable_picks(stacks, selected):
    """Two travel-ineligible iron picks can restore a missing expedition pick."""
    from ..common.tunnel_miner import PICKAXE_RETURN_RESERVE

    picks = sorted((s for s in stacks if s.get("id") == "minecraft:iron_pickaxe"
                    and s["slot"] != selected and _plain(s)
                    and s["max_damage"] - s["damage"] <= PICKAXE_RETURN_RESERVE),
                   key=lambda s: s["damage"])
    if len(picks) >= 2:
        uses = sum(s["max_damage"] - s["damage"] for s in picks[:2])
        if uses + picks[0]["max_damage"] // 20 > PICKAXE_RETURN_RESERVE:
            return picks[:2]
    return None


def _candidate(slots, selected, state=None):
    pack = slots[9:45]
    worn = slots[5:9]
    protected = protected_gear_slots(state, pack, worn)
    pair = _pair([s for s in pack if s["slot"] not in protected], spent_gear(pack, worn), selected)
    return pair or _recoverable_picks(pack, selected) or _worn_copper(pack, worn, selected)


def _worn_copper(pack, worn, selected):
    """Merge two sub-reserve backups without touching the equipped piece."""
    from ..common.inventory import MIN_COMBAT_ARMOR_DURABILITY

    for slot, part in enumerate(("helmet", "chestplate", "leggings", "boots")):
        item = "minecraft:copper_" + part
        equipped = worn[slot]
        if (equipped.get("id") != item or not _plain(equipped)
                or equipped["slot"] != slot + 5):
            continue
        retired = [s for s in pack if s["id"] == item and s["slot"] != selected and _plain(s)
                   and s["max_damage"] - s["damage"] <= MIN_COMBAT_ARMOR_DURABILITY]
        if len(retired) >= 2:
            return sorted(retired, key=lambda s: s["damage"])[:2]
    return None


def _stores(client, state, anchor):
    if not getattr(state, "checkpoint_dir", None):
        return []
    catalog = catalog_for(client, state)
    forbidden = reserved_home_cells(catalog)
    stores = []
    for pos, row, _ in _home_rows(catalog, anchor):
        if (pos in forbidden or row.get("container_type") != "minecraft:chest"
                or row.get("purpose") not in {"general_storage", "checkpointed_storage", "mining_overflow"}
                or row.get("capacity_slots") not in (27, 54)):
            continue
        stock = catalog.container_inventory(pos, dimension=row["dimension"])
        if any(stock.get(item, 0) >= 2 for item in DURABILITY):
            stores.append(pos)
    return sorted(stores)


def select_gear_recycling(client, state, signals, cooldown_ready):
    from .armor_recovery import _home
    from .pack_upkeep import _at_home

    if not (cooldown_ready and getattr(signals, "safe_for_local_work", False)
            and getattr(signals, "nearby_hostiles", 0) == 0
            and getattr(signals, "dimension", "") == OVERWORLD):
        return None
    anchor = _home(state)
    if not anchor or not _at_home(signals.position, anchor):
        return None
    try:
        if not (any(signals.inventory.get(item, 0) >= 2 for item in DURABILITY)
                or getattr(state, "checkpoint_dir", None)):
            return None
        slots, selected = _read_pack(client)
        pair = _candidate(slots, selected, state)
        if pair or (not state.custom_data.get("pearl_return_for_space")
                    and sum(not s["count"] for s in slots[9:45]) >= 3 and _stores(client, state, anchor)):
            return LocalOpportunity(OpportunityKind.GEAR_RECYCLING, SCORE,
                                    "combine retired matching gear at home", location=anchor)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None


def _safe(client, anchor):
    from .pack_upkeep import _at_home

    live = _data(client.transport.dispatch("get_state", {}))
    _require(live.get("dimension") == OVERWORLD and live.get("is_dead") is False
             and live.get("is_pathing") is False and live.get("is_on_ground") is True
             and live.get("health", 0) >= 16 and live.get("food_level", 0) >= 14
             and _at_home([live["block_position"][a] for a in "xyz"], anchor), "unsafe_or_away")


def _withdraw(client, state, anchor, slots):
    stores = _stores(client, state, anchor)
    _require(stores and sum(not s["count"] for s in slots[9:45]) >= 3, "no_eligible_home_pair")
    index = int(state.custom_data.get("gear_chest_cursor", 0))
    pos = stores[index % len(stores)]
    state.custom_data["gear_chest_cursor"] = index + 1

    def choose(stored, carried):
        # A replacement sitting in storage does not protect the player.
        retired = set()
        for source in stored:
            if _plain(source):
                retired.update(spent_gear(carried + [source], slots[5:9]))
        return _pair(stored, retired, None) or _recoverable_picks(stored, None)

    _require(take_home_gear(client, state, anchor, pos, choose), "no_verified_chest_pair")


def take_home_gear(client, state, anchor, pos, choose):
    """Transfer selected live stacks from a caller-verified managed home store."""
    screen = open_verified_container(client, pos, attempts=1, allow_recovery_access=False)
    _require(screen is not None, "chest_unavailable")
    try:
        data = complete_screen(screen)
        size = len(data["slots"]) - 36
        sync = data.get("sync_id")
        _require(type(sync) is int and sync > 0 and data.get("cursor_empty") is True, "invalid_chest")
        carried = [s for s in data["slots"] if s["slot"] >= size]
        stored = [s for s in data["slots"] if s["slot"] < size]
        pair = choose(stored, carried)
        if pair is None:
            observe_open_container(client, pos, screen, state=state)
            return False
        _safe(client, anchor)
        for source in pair:
            current = complete_screen(client.transport.dispatch("get_screen", {}), size)
            _require(current.get("sync_id") == sync and current.get("cursor_empty") is True
                     and source in current["slots"], "chest_changed")
            _require(verified_quick_move(
                client, slot=source["slot"], item_id=source["id"], before_count=1,
                sync_id=sync, expected_damage=source["damage"],
            ) == 1, "withdrawal_unverified")
        final = complete_screen(client.transport.dispatch("get_screen", {}), size)
        _require(final.get("sync_id") == sync and final.get("cursor_empty") is True, "chest_changed")
        backpack = [s for s in final["slots"] if s["slot"] >= size]
        remaining = [s for s in final["slots"] if s["slot"] < size]
        _require(_contents(backpack) == _contents(carried) + _contents(pair)
                 and _contents(remaining) + _contents(pair) == _contents(stored), "withdrawal_unverified")
        observe_open_container(client, pos, final, state=state)
    finally:
        client.transport.dispatch("close_screen", {})
    time.sleep(0.2)
    return True


def _without_slot(stack):
    return {key: value for key, value in stack.items() if key != "slot"}


def _click(client, slot, action, button=0):
    response = _data(client.transport.dispatch("inventory_click",
                     {"slot": slot, "type": action, "button": button, "sync_id": 0}))
    _require(response.get("clicked") is True, "click_unverified")


def _swap(client, slots, source, hot):
    # Slot zero may update asynchronously while restoring a staging stack.
    _require(_inventory(client)[1:] == slots[1:], "menu_changed")
    expected = slots.copy()
    expected[hot], expected[source] = dict(slots[source], slot=hot), dict(slots[hot], slot=source)
    _click(client, source, "SWAP", hot - 36)
    current = _inventory(client)
    _require(current[1:] == expected[1:], "swap_unverified")
    return current


def _staging_plan(slots, selected, source, grid):
    index = source["slot"]
    _require(slots[index] == source and not slots[grid]["count"], "source_changed")
    if index >= 36:
        return [(grid, index)]
    hot = next((i for i in range(36, 45) if i != selected and not slots[i]["count"]), None)
    if hot is None:
        hot = next((i for i in range(36, 45) if i != selected and slots[i].get("max_count") == 64
                    and slots[i].get("id") in {"minecraft:stone", "minecraft:dirt",
                                                "minecraft:cobblestone", "minecraft:torch",
                                                "minecraft:oak_planks", "minecraft:carrot"}), None)
    _require(hot is not None, "no_staging_slot")
    plan = [(index, hot), (grid, hot)]
    if slots[hot]["count"]:
        plan.append((index, hot))
    return plan


def _contents(slots):
    counts = Counter()
    for stack in slots:
        if stack["count"]:
            counts[stack["id"], stack.get("damage")] += stack["count"]
    return counts


def _combine(client, slots, selected, pair):
    item = pair[0]["id"]
    expected = _contents(slots[9:45])
    original = slots
    # A main-slot plan leaves the staging slot unchanged. A hotbar input
    # is non-stackable so it is never a temporary staging slot.
    plan = []
    for grid, source in enumerate(pair, 1):
        plan.extend(_staging_plan(slots, selected, source, grid))
        expected[item, source["damage"]] -= 1
    for source, hot in plan:
        slots = _swap(client, slots, source, hot)
    for _ in range(6):
        if slots[0]["count"]:
            break
        time.sleep(0.1)
        fresh = _inventory(client)
        _require(fresh[1:] == slots[1:], "recipe_changed")
        slots = fresh
    result = slots[0]
    from ..common.tunnel_miner import PICKAXE_RETURN_RESERVE
    restoring = _recoverable_picks(pair, selected) is not None
    if not (_plain(result) and result["id"] == item
            and (not restoring or result["max_damage"] - result["damage"] > PICKAXE_RETURN_RESERVE)
            and result["damage"] < min(s["damage"] for s in pair)):
        # Only an invalid preview after a fully verified sequence is reversible.
        # Never issue cleanup clicks on a timeout, a stale menu or a failed swap.
        _require(_inventory(client) == slots, "recipe_changed")
        for source, hot in reversed(plan):
            slots = _swap(client, slots, source, hot)
        _require(slots[1:] == original[1:], "restoration_unverified")
        raise ValueError("repair_output_unverified")
    expected[item, result["damage"]] += 1
    _require(_inventory(client) == slots, "recipe_changed")
    _click(client, 0, "QUICK_MOVE")
    final = _inventory(client)
    _require(not any(s["count"] for s in final[:5]) and final[5:9] == original[5:9]
             and final[45] == original[45] and _contents(final[9:45]) == +expected
             and any(_without_slot(s) == _without_slot(result) for s in final[9:45]),
             "combined_gear_unverified")
    return item


def run_gear_recycling(client, state):
    """One verified pair per visit. A changed screen ends the job immediately."""
    from .armor_recovery import _home

    item = None
    try:
        anchor = _home(state)
        _require(anchor, "no_home")
        _safe(client, anchor)
        slots, selected = _read_pack(client)
        if not _candidate(slots, selected, state):
            _require(not state.custom_data.get("pearl_return_for_space"), "departure_space_reserved")
            _withdraw(client, state, anchor, slots)
        with exclusive_combat_action(client, blocking=False) as acquired:
            _require(acquired, "controls_busy")
            _safe(client, anchor)
            slots, selected = _read_pack(client)
            pair = _candidate(slots, selected, state)
            _require(pair, "no_eligible_pair")
            item = pair[0]["id"]
            _combine(client, slots, selected, pair)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else type(exc).__name__
        emit_diagnostic("gear_recycling", item=item, outcome="deferred", reason=reason, before=0, after=0)
        return False, f"gear recycling deferred ({reason})", 0, 0
    emit_diagnostic("gear_recycling", item=item, outcome="verified", reason="combined", before=2, after=1)
    return True, f"combined two retired {item} into one more durable item", 0, 1


def consolidate_carried(client, state, anchor, required):
    """Free up to four slots by repairing only carried, retired gear at home."""
    from ..common.path_lighting import INTERRUPTS
    from ..common.tasks import PacingHoldRequired

    with exclusive_combat_action(client, blocking=False, wait_seconds=.35) as acquired:
        if not acquired:
            raise PacingHoldRequired("pack controls busy")
        for _ in range(4):
            try:
                _safe(client, anchor)
                slots, selected = _read_pack(client)
                if sum(not s["count"] for s in slots[9:45]) >= required:
                    break
                pair = _candidate(slots, selected, state)
                if not pair:
                    break
                # A full hotbar with no safe staging slot can still be
                # unloaded into a chest. Check before issuing any click.
                try:
                    for grid, source in enumerate(pair, 1):
                        _staging_plan(slots, selected, source, grid)
                except ValueError as exc:
                    if str(exc) == "no_staging_slot":
                        break
                    raise
                item = _combine(client, slots, selected, pair)
            except INTERRUPTS:
                raise
            except Exception as exc:
                reason = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else type(exc).__name__
                emit_diagnostic("gear_recycling", outcome="deferred", reason=reason)
                raise PacingHoldRequired("recheck pack after uncertain repair") from exc
            emit_diagnostic("gear_recycling", item=item, outcome="verified", reason="pack_repair",
                            before=2, after=1)
