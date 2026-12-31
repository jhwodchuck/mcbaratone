"""Home-only equipment recovery for pearl hunts. Mining belongs to the scheduler."""

import time

from ..common import crafting_grid, crafting_workstation, inventory, pearl_recovery
from ..common.armor_swap import swap_armor_in
from ..common.combat_action import exclusive_combat_action
from ..common.copper import COPPER, prefer_copper
from ..common.combat import eat_until_hunger
from ..common.combat_loadout import SHIELD, equip_expedition_shield, expedition_shield_status
from ..common.food_supply import _base_anchor
from ..common.health_recovery import recover_health
from ..common.path_lighting import INTERRUPTS, _read
from ..inventory_evidence import observed_free_slots
from ..observability import emit_diagnostic
from . import pack_upkeep, weapon_upkeep
from .armor_upkeep import ARMOR_PLAN, copper_piece

IRON = "minecraft:iron_ingot"
RAW = "minecraft:raw_iron"
KEY = "pearl_gear_resupply"
BATCH = "pearl_armor_furnace"


def _station(state):
    structures = state.custom_data.get("structures")
    house = structures.get("starter_house") if isinstance(structures, dict) else None
    coords = house.get("furnace") if isinstance(house, dict) else None
    if not isinstance(coords, (list, tuple)) or len(coords) != 3 or any(type(v) is not int for v in coords):
        return None
    pos = tuple(coords)
    anchor = _base_anchor(state)
    return pos if pos and anchor and pack_upkeep._at_home(pos, anchor) else None


def batch_due(state, now):
    """A short collection window, never credit against iron stock or armor."""
    data = getattr(state, "custom_data", {})
    row = data.get(BATCH)
    if data.get(KEY) is not True or not isinstance(row, dict):
        return None
    started, count, needed = (row.get(k) for k in ("started", "count", "needed"))
    if (type(started) not in (float, int) or not now - 900 <= started <= now
            or type(count) is not int or not 1 <= count <= 64
            or type(needed) is not int or not 1 <= needed <= 25
            or not isinstance(row.get("position"), list) or any(type(v) is not int for v in row["position"])
            or tuple(row["position"]) != _station(state)):
        return None
    from ..common.furnace_tending import SECONDS_PER_ITEM

    due = started + min(count, needed) * SECONDS_PER_ITEM + 2
    return due if started <= now <= due + 60 else None


def _remember_batch(state, pos, visit, short):
    """Only a verified new load or fuel transfer can start a new timer."""
    from ..common.furnace_tending import FurnaceVisit

    if (not isinstance(visit, FurnaceVisit) or visit.opened is not True
            or visit.slots_verified is not True or visit.problem):
        return
    collected = visit.collected.get(IRON, 0)
    if type(collected) is not int or collected < 0:
        return
    n = visit.input_count
    if (visit.input_item != RAW or type(n) is not int or not 1 <= n <= 64
            or collected >= short):
        state.custom_data.pop(BATCH, None)
        return
    if (all(type(v) is int and 0 <= v <= 64 for v in (visit.loaded, visit.fuelled, visit.fuel_count))
            and (visit.loaded or visit.fuelled) and (visit.fuel_count or visit.fuelled)):
        state.custom_data[BATCH] = dict(position=list(pos), started=time.time(), count=n,
                                        needed=short - collected)


def gaps(client):
    """Return None on incomplete evidence. Never plan a craft from a missing snapshot."""
    if not hasattr(client, "transport"):
        return None
    data = _read(client, "get_inventory")
    armor = data.get("armor")
    if (observed_free_slots(data) is None or not isinstance(armor, list)
            or len(armor) != 4 or {row.get("slot") for row in armor} != set(range(36, 40))):
        return None
    entries = [row for row in data["inventory"] if row["count"]]
    for tool in entries:
        if tool["id"].endswith(("_pickaxe", "_sword", "_axe")):
            maximum, damage = tool.get("max_damage"), tool.get("damage")
            if type(maximum) is not int or type(damage) is not int or not 0 <= damage < maximum:
                return None
    missing = {}
    for item, cost in ARMOR_PLAN:
        piece = item.rsplit("_", 1)[1]
        slot = 44 - inventory._PLAYER_ARMOR_CONTAINER_SLOTS[piece]
        row = next(r for r in armor if r["slot"] == slot)
        if row["count"]:
            identity = inventory._armor_identity(row["id"])
            maximum, damage = row.get("max_damage"), row.get("damage")
            if (not identity or identity[1] != piece or row["count"] != 1
                    or type(maximum) is not int or type(damage) is not int or not 0 <= damage < maximum):
                return None
            uses = maximum - damage
            if identity[2] >= inventory._ARMOR_RANK["iron"] and uses >= inventory.MIN_COMBAT_ARMOR_DURABILITY:
                continue
        missing[item] = cost
    if not weapon_upkeep.has_usable(entries, "weapon"):
        missing["minecraft:stone_sword"] = 0
    if not weapon_upkeep._mining_pickaxe(entries):
        missing["minecraft:stone_pickaxe"] = 0
    shield = expedition_shield_status(client)
    if shield is None:
        return None
    if not shield[0] and shield[1] is None:
        missing[SHIELD] = 1
    return missing


def _craft(client, item):
    before = inventory.count_item(client, item)
    try:
        if not (crafting_workstation.reuse_table(client) is True
                and crafting_grid.craft_catalog_recipe(client, item)):
            return False
    finally:
        inventory._safe_close_screen(client, "pearl equipment")
    return inventory.count_item(client, item) == before + 1


def _smelt(client, state, anchor, short):
    """Tend a recorded house furnace, leaving enough boards for recovery."""
    from ..common import escape_kit
    from ..common.crafting_stations import run_station
    from ..common.resources import PLANK_ITEMS

    pos = _station(state)
    if not pos:
        return
    pack = escape_kit._snapshot(client)
    amount = min(pack[RAW], 64)
    fuel = next((f for f in ("minecraft:coal", "minecraft:charcoal") if pack[f]), None)
    needed = (2 * amount + 2) // 3
    if not fuel and amount:
        target = needed + escape_kit.BOARDS
        if not escape_kit._fetch(client, state, anchor, PLANK_ITEMS, target):
            return False
        pack = escape_kit._snapshot(client)
        fuel = next((f for f in PLANK_ITEMS if pack[f] >= target), None)
    if escape_kit._home(client, anchor):
        visit = run_station(client, "furnace", action="tend", position=pos,
                            load=RAW, output=IRON, fuel=fuel, fuel_budget=needed,
                            fuel_floor=escape_kit.BOARDS)
        _remember_batch(state, pos, visit, short)
        emit_diagnostic("pearl_armor", reason="home_smelting", needed=short, loaded=visit.loaded,
                        recheck_at=batch_due(state, time.time()),
                        collected=visit.collected.get(IRON, 0), problem=visit.problem)
        return visit.slots_verified


def _interim(client, anchor, item, cost):
    """Cover bare slots while waiting for iron. Never count copper as hunt-ready."""
    from ..common import escape_kit

    piece = item.rsplit("_", 1)[1]
    slot = 44 - inventory._PLAYER_ARMOR_CONTAINER_SLOTS[piece]
    substitute = copper_piece(item)

    def inspect():
        data = _read(client, "get_inventory")
        armor = data.get("armor")
        if (not isinstance(armor, list) or len(armor) != 4
                or {r.get("slot") for r in armor} != set(range(36, 40))
                or (observed_free_slots(data) or 0) < 2):
            raise ValueError("interim_inventory_unknown")
        worn = next(r for r in armor if r["slot"] == slot)
        copper = sum(r["count"] for r in data["inventory"]
                     if r["id"] == COPPER and r.get("plain_for_crafting") is True)
        carried = [r for r in data["inventory"] if r["id"].endswith("_" + piece)]
        return worn, copper, carried

    def empty(row):
        return row.get("id") == "minecraft:air" and row.get("count") == 0

    worn, before, carried = inspect()
    if (not empty(worn) or carried or not prefer_copper(before, inventory.count_item(client, IRON), cost)):
        return
    if not escape_kit._home(client, anchor) or not _craft(client, substitute):
        raise ValueError("interim_craft_unverified")
    with exclusive_combat_action(client, blocking=False) as owned:
        if not owned or not escape_kit._home(client, anchor):
            raise ValueError("interim_unsafe")
        current, after, candidates = inspect()
        if (not empty(current) or before - after != cost or len(candidates) != 1
                or candidates[0]["id"] != substitute or candidates[0]["count"] != 1
                or candidates[0].get("plain_for_repair") is not True or candidates[0].get("damage") != 0
                or type(candidates[0].get("max_damage")) is not int
                or candidates[0]["max_damage"] < inventory.MIN_COMBAT_ARMOR_DURABILITY):
            raise ValueError("interim_recipe_changed")
        swap_armor_in(client, piece, candidates[0])
        equipped, final, remaining = inspect()
        if remaining or final != after or equipped != dict(candidates[0], slot=slot):
            raise ValueError("interim_equip_unverified")
        emit_diagnostic("pearl_armor", reason="interim_equipped", item=substitute, remaining=equipped["max_damage"])


def _shield_boards(pack):
    """Keep boards for an escape and, when absent, a portable table too."""
    from ..common import escape_kit

    return 6 + escape_kit.BOARDS + (0 if pack[escape_kit.TABLE] else 4)


def _supply_shield(client, state, anchor):
    from ..common import escape_kit
    from ..common.resources import LOG_TO_PLANKS, PLANK_ITEMS

    pack = escape_kit._snapshot(client)
    target = _shield_boards(pack)
    if pack["planks"] < target:
        if not escape_kit._fetch(client, state, anchor, PLANK_ITEMS, target):
            return False
        pack = escape_kit._snapshot(client)
    need = max(0, (target - pack["planks"] + 3) // 4)
    if pack["logs"] < need:
        if not escape_kit._fetch(client, state, anchor, tuple(LOG_TO_PLANKS), need):
            return False
        pack = escape_kit._snapshot(client)
    if pack["logs"] < need or need > 4:
        return False
    for _ in range(need):
        log = next((item for item in LOG_TO_PLANKS if pack[item]), None)
        if not log or pack["free"] < 2 or not escape_kit._home(client, anchor):
            return False
        if not crafting_grid.craft_planks(client, LOG_TO_PLANKS[log]):
            return False
        after = escape_kit._snapshot(client)
        if after[log] != pack[log] - 1 or after["planks"] != pack["planks"] + 4:
            return False
        pack = after
    return pack["planks"] >= _shield_boards(pack) and pack["free"] >= 1


def _stored_boards(state, anchor, short):
    """Read scoped stock once, without initializing a catalog during selection."""
    import sqlite3
    from .station_supplies import _Stock
    from ..common.resources import LOG_TO_PLANKS, PLANK_ITEMS

    available = 0
    try:
        catalog = _Stock(state)
        for item in (*LOG_TO_PLANKS, *PLANK_ITEMS):
            for row in catalog.find_item(item):
                pos = tuple(row[k] for k in "xyz")
                if row["dimension"] == "minecraft:overworld" and pack_upkeep._at_home(pos, anchor):
                    available += row["count"] * (4 if item in LOG_TO_PLANKS else 1)
                    if available >= short:
                        return True
    except (sqlite3.Error, ValueError, TypeError, KeyError, OSError):
        return False
    return False


def _repair_target(client, state, anchor):
    from ..common import escape_kit

    pack = escape_kit._snapshot(client)
    if pack["free"] < 3 or not pack[IRON]:
        return None
    missing = gaps(client)
    if not missing:
        return None
    funded = next((item for item, cost in ARMOR_PLAN if item in missing and cost <= pack[IRON]), None)
    if SHIELD in missing:
        available = pack["planks"] + 4 * pack["logs"]
        # Stored materials justify a local attempt only. Verify each transfer.
        short = _shield_boards(pack) - available
        if short <= 0 or (not funded and _stored_boards(state, anchor, short)):
            return SHIELD
    return funded


def local_repair_offer(client, state, signals):
    """Use affordable iron during food holds, including upgrades from intact copper."""
    from .local_opportunity import LocalOpportunity, OpportunityKind

    anchor = _base_anchor(state)
    if (not anchor or not getattr(signals, "safe_for_local_work", False)
            or not getattr(signals, "inventory_observed", False)
            or not pack_upkeep._at_home(getattr(signals, "position", None), anchor)
            or not callable(getattr(signals, "count", None)) or not signals.count(IRON)
            or pearl_recovery._pending(client)):
        return None
    try:
        item = _repair_target(client, state, anchor)
    except INTERRUPTS:
        raise
    except (ValueError, TypeError, KeyError, RuntimeError, OSError):
        return None
    if item:
        return LocalOpportunity(OpportunityKind.ARMOR_UPKEEP, 205, f"restore {item} at home",
                                target_item="pearl_protection")
    return None


def local_repair(client, state):
    """One verified equipment improvement. Only the departure gate clears resupply."""
    from ..common import escape_kit

    def result(ok, reason, item=None):
        emit_diagnostic("pearl_armor", reason=reason, item=item)
        return ok, f"home protection {item or ''} {reason}", 0, int(ok)

    anchor = _base_anchor(state)
    try:
        if (state.custom_data.get(KEY) is not True or not anchor or not escape_kit._home(client, anchor)):
            return result(False, "unsafe_or_away")
        inventory.equip_best_armor(client)
        item = _repair_target(client, state, anchor)
        if not item:
            return result(False, "no_funded_gap")
        if item == SHIELD and not _supply_shield(client, state, anchor):
            return result(False, "shield_materials_unverified", item)
        if not escape_kit._home(client, anchor) or item not in (gaps(client) or {}):
            return result(False, "changed_before_craft", item)
        if not _craft(client, item) or not escape_kit._home(client, anchor):
            return result(False, "craft_unverified", item)
        if item == SHIELD:
            if not equip_expedition_shield(client):
                return result(False, "shield_equip_unverified", item)
        else:
            inventory.equip_best_armor(client)
        remaining = gaps(client)
        if remaining is None or item in remaining:
            return result(False, "equip_unverified", item)
        return result(True, "equipped", item)
    except INTERRUPTS:
        raise
    except (ValueError, TypeError, KeyError, RuntimeError, OSError):
        return result(False, "repair_unverified")


def _replenish(client, state, anchor, missing):
    from ..common import escape_kit

    if "minecraft:stone_pickaxe" in missing or "minecraft:stone_sword" in missing:
        if not escape_kit.prepare(client, state):
            return
    if "minecraft:stone_sword" in missing:
        if not escape_kit._home(client, anchor) or not _craft(client, "minecraft:stone_sword"):
            return
    needed = sum(missing.values())
    if needed and inventory.count_item(client, IRON) < needed:
        if not escape_kit._fetch(client, state, anchor, [IRON], needed):
            return
        short = needed - inventory.count_item(client, IRON)
        # A missing furnace must not veto an already funded replacement.
        funded = any(0 < cost <= needed - short for cost in missing.values())
        if short > 0 and not funded and escape_kit._home(client, anchor):
            if _smelt(client, state, anchor, short) is False:
                return
    for item, cost in missing.items():
        if not cost or cost > inventory.count_item(client, IRON):
            continue
        if item == SHIELD and not _supply_shield(client, state, anchor):
            return
        if not escape_kit._home(client, anchor):
            return
        current = gaps(client)
        if current is None:
            return
        if item in current:
            if not _craft(client, item):
                return
            inventory.equip_best_armor(client)
    for item, cost in ARMOR_PLAN:
        if (item in missing and inventory.count_item(client, IRON) < cost
                and inventory.count_item(client, COPPER) >= cost):
            _interim(client, anchor, item, cost)


def _hold(reason, missing=None):
    emit_diagnostic("pearl_armor", reason=reason, missing=missing)
    return False


def ready_to_hunt(client, state, *, local_only=False):
    """Try one bounded rearm, then yield to managed replenishment if still short."""
    from ..common import escape_kit
    from .pearl_supplies import top_up
    from .phases.nether_prep import NetherAndBlazeHandler

    if pearl_recovery._pending(client):
        return _hold("recovery_pending")
    try:
        if not eat_until_hunger(client, minimum_food=18) or not recover_health(
                client, minimum_health=18.0, timeout=60.0):
            return _hold("health_or_food")
        inventory.equip_best_armor(client)
        missing = gaps(client)
        if missing is None:
            return _hold("kit_unverified")
        if missing:
            state.custom_data[KEY] = True
            anchor = _base_anchor(state)
            if not anchor or not escape_kit._home(client, anchor):
                return _hold("resupply_away_or_unsafe", missing)
            # The ten-slot rule applies to travel. Allow a local repair with
            # less room so the new pick can help restore a functioning base.
            if (not pack_upkeep.prepare_departure(client, state)
                    and (observed_free_slots(_read(client, "get_inventory")) or 0) < 3):
                return _hold("resupply_pack_full", missing)
            _replenish(client, state, anchor, missing)
            missing = gaps(client)
            if (BATCH in state.custom_data and missing is not None
                    and inventory.count_item(client, IRON) >= sum(missing.values())):
                state.custom_data.pop(BATCH, None)
            if missing is None or missing:
                return _hold("managed_resupply_needed", missing)
        state.custom_data.pop(KEY, None)
        state.custom_data.pop(BATCH, None)
        from ..common.pearl_shelter import at_partial_site
        if local_only:
            if not at_partial_site(client, state):
                return _hold("left_site")
            # Trimming grass or litter can fill a slot after departure.
            free = observed_free_slots(_read(client, "get_inventory"))
            if free is None or free < 3:
                state.custom_data["pearl_return_for_space"] = True
                return _hold("site_pack_full")
        else:
            top_up(client, state)
            if not pack_upkeep.prepare_departure(client, state):
                state.custom_data["pearl_return_for_space"] = True
                return _hold("departure_pack_full")
        state.custom_data.pop("pearl_return_for_space", None)
        if gaps(client) != {} or not NetherAndBlazeHandler._nether_loadout_ready(client):
            return _hold("departure_kit_changed")
        return True
    except INTERRUPTS:
        raise
    except (ValueError, TypeError, KeyError, RuntimeError, OSError) as exc:
        return _hold("kit_unverified", type(exc).__name__)
