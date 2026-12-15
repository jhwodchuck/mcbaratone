"""Bounded provisioning of small home machines from the pack and managed chests."""

from collections import Counter
import sqlite3

from ..common import container_reads
from ..common.chest_pairs import _data, _valid_slot
from ..common.container_transfer import withdraw_bounded_items
from ..common.crafting_engine import RECIPES, manual_spec, table_slots
from ..common.food_supply import _base_anchor
from ..common.harness_ops import open_container
from ..common.material_needs import supplier
from ..common.recipe_bridge import try_place_recipe
from ..common.storage_access import unavailable
from ..common.storage_organizer import _fleet_managed
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..observability import emit_diagnostic
from . import station_jobs as jobs, station_provision as bench
from .iron_stockpile import LOW_STOCK
from .spent_gear import _home_rows, reserved_home_cells
from .station_jobs import require
from .station_supplies import _Stock

MC = "minecraft:"
IRON = MC + "iron_ingot"
LIMITS = {MC + name: 1 for name in (
    "chest", "hopper", "observer", "piston", "redstone", "sugar_cane",
    "crafter", "barrel", "stone_button", "composter",
)}
LIMITS[MC + "cobblestone"] = 4
COMPONENTS = {MC + name for name in (
    "hopper", "observer", "piston", "chest", "barrel", "crafter", "crafting_table",
    "dropper", "stone_button", "composter",
)}
FEED = {MC + "gold_nugget", MC + "iron_nugget", MC + "wheat"}
MAX_PULLS = 8
MAX_CRAFTS = 14


def _ingredient_choices(item):
    if item not in RECIPES or (item not in COMPONENTS and not item.endswith(("_planks", "_slab"))):
        return ()
    return tuple(choices for _, choices in table_slots(RECIPES[item]))


def _supplies():
    supplies = set(LIMITS)
    pending = list(supplies)
    while pending:
        for choices in _ingredient_choices(pending.pop()):
            new = set(choices) - supplies
            pending.extend(new)
            supplies.update(new)
    return supplies


SUPPLIES = _supplies()


def _counts(pack):
    counts = Counter()
    for slot in pack:
        if slot["count"]:
            counts[slot["id"]] += slot["count"]
    return counts


def _sources(state, anchor, only=None):
    catalog = _Stock(state)
    feed = catalog.find_item(only) if only in FEED else None
    if feed == []:
        return {}
    allowed = {pos for pos, row, _ in _home_rows(catalog, anchor)
               if row.get("container_type") == MC + "chest" and row.get("capacity_slots") in (27, 54)
               and _fleet_managed(row)} - unavailable(state)
    if only in FEED:
        # Selection uses one world-scoped lookup, never a chest tour.
        eligible = allowed - reserved_home_cells(catalog, [only])
        for row in feed:
            pos = tuple(row[k] for k in "xyz")
            if row["dimension"] == MC + "overworld" and pos in eligible:
                return {only: (row["count"], pos)}
        return {}
    stock = {}
    reserved = {}
    for pos in sorted(allowed)[:64]:
        for item, n in catalog.container_inventory(pos, dimension=MC + "overworld").items():
            if item not in SUPPLIES or (only and only != item):
                continue
            if item not in reserved:
                reserved[item] = reserved_home_cells(catalog, [item])
            if n > stock.get(item, (0,))[0] and pos not in reserved[item]:
                stock[item] = (n, pos)
    return stock


def managed_count(state, item):
    """Count one eligible source, matching the bounded withdrawal planner."""
    try:
        anchor = _base_anchor(state)
        if anchor:
            return _sources(state, anchor, item).get(item, (0, None))[0]
    except (ValueError, TypeError, AttributeError, OSError, KeyError, sqlite3.Error):
        pass
    return 0


def feed_source(state, item, amount):
    """Retrieve at most one recipe's worth from one managed home chest."""
    if item not in FEED or type(amount) is not int or not 1 <= amount <= 9:
        return None
    try:
        anchor = _base_anchor(state)
        if anchor:
            count, pos = _sources(state, anchor, item).get(item, (0, None))
            if count >= amount:
                return pos
    except (ValueError, TypeError, AttributeError, OSError, KeyError, sqlite3.Error):
        return None
    return None


def restock_feed(client, state, pack, item, amount):
    """Never repeat an uncertain transfer or handle a customized input."""
    pos = feed_source(state, item, amount)
    require(pos is not None, "no_managed_feed")
    require(any(not s["count"] for s in pack), "no_feed_space")
    require(all(s.get("plain_for_feed") is True for s in pack if s["id"] == item), "custom_feed")
    expected = _counts(pack)
    expected[item] += amount
    jobs.safe(client, _base_anchor(state))
    require(feed_source(state, item, amount) == pos, "changed_feed_source")
    require(withdraw_bounded_items(client, pos, [item], target_total=expected[item],
                                   open_attempts=1, allow_recovery_access=False, require_plain_feed=True) == amount,
            "feed_withdrawal_unverified")
    require(_counts(bench.available_pack(client)) == expected, "feed_inventory_delta")


def _plan(pack, needed, stock, *, shortages=None):
    """Simulate the entire bill, reserving finished components before their ingredients."""
    if shortages is not None:
        # Exhaust real alternatives before simulating any missing ingredients.
        try:
            return _plan(pack, needed, stock)
        except ValueError:
            pass
    pulls, crafts = Counter(), []
    available = pack.copy()

    def in_storage(item):
        return stock.get(item, (0,))[0] - pulls[item]

    def use_one(choices):
        if len(choices) == 1:
            use(choices[0], 1)
            return choices[0]
        for item in sorted(choices, key=lambda key: (available[key], in_storage(key)), reverse=True):
            if available[item] or in_storage(item):
                use(item, 1)
                return item
        for item in choices:
            if not _ingredient_choices(item):
                continue
            saved_available, saved_pulls, saved_crafts = available.copy(), pulls.copy(), len(crafts)
            try:
                use(item, 1)
            except ValueError:
                available.clear()
                available.update(saved_available)
                pulls.clear()
                pulls.update(saved_pulls)
                del crafts[saved_crafts:]
            else:
                return item
        if shortages is not None:
            use(choices[0], 1)
            return choices[0]
        raise ValueError("missing_" + choices[0].removeprefix(MC))

    def use(item, amount):
        if available[item] < amount and item in stock:
            take = min(amount - available[item], in_storage(item))
            if take:
                pulls[item] += take
                available[item] += take
        while available[item] < amount:
            ingredients = _ingredient_choices(item)
            if not ingredients and shortages is not None:
                shortages[item] += amount - available[item]
                available[item] = amount
                break
            require(ingredients, "missing_" + item.removeprefix(MC))
            # Reserve wood subcomponents before taking interchangeable planks from their supply.
            ordered = sorted(ingredients, key=lambda choices: choices[0].endswith("_planks"))
            reserved = Counter(use_one(choices) for choices in ordered)
            spec = manual_spec(item, reserved)
            require(spec, "invalid_recipe_" + item.removeprefix(MC))
            require(len(crafts) < MAX_CRAFTS, "craft_limit")
            crafts.append((item, spec["placements"], spec["output"]))
            available[item] += spec["output"]
        available[item] -= amount

    for item, n in needed.items():
        use(item, n)
    if any(ingredient == IRON for _, cells, _ in crafts for ingredient, _ in cells):
        use(IRON, LOW_STOCK)
    if shortages:
        raise ValueError("missing_" + next(iter(shortages)).removeprefix(MC))
    require(len(pulls) <= MAX_PULLS, "withdrawal_limit")
    return pulls, crafts


def _craft(client, anchor, table, expected, item, placements, output):
    with jobs.exclusive_combat_action(client, blocking=False) as acquired:
        require(acquired, "controls_busy")
        jobs.safe(client, anchor)
        require(_counts(bench.available_pack(client)) == expected, "changed_pack")
        require(jobs._stand_block(client, *table) == bench.TABLE, "table_unavailable")

        def screen():
            data = _data(client.transport.dispatch("get_screen", {}))
            require(data["type"] == "CraftingMenu" and data["cursor_empty"] is True
                    and type(data["sync_id"]) is int and data["sync_id"] > 0, "wrong_menu")
            return data

        try:
            require(open_container(client, table, attempts=1, allow_reposition=False), "table_unavailable")
            sync = screen()["sync_id"]
        except Exception:
            container_reads.remember_access(client, table, False)
            raise

        def verify():
            current = screen()
            slots = current["slots"]
            require(current["sync_id"] == sync and len(slots) == 46
                    and all(_valid_slot(s) and s["slot"] == i for i, s in enumerate(slots))
                    and not any(s["count"] for s in slots[:10])
                    and _counts(slots[10:]) == expected, "unexpected_crafting_inventory")

        try:
            try:
                verify()
            except Exception:
                container_reads.remember_access(client, table, False)
                raise
            container_reads.remember_access(client, table, True)
            jobs.safe(client, anchor)
            costs = Counter(k for k, _ in placements)
            require(costs <= expected and (not costs[IRON] or expected[IRON] >= LOW_STOCK + costs[IRON]),
                    "material_reserve")
            require(try_place_recipe(client, item, placements, output_per_recipe=output),
                    "unverified_" + item.removeprefix(MC))
            expected.subtract(costs)
            expected[item] += output
            verify()
        finally:
            if screen()["sync_id"] == sync:
                _data(client.transport.dispatch("close_screen", {}))


def supply(client, state, needed) -> bool:
    """Prepare one machine. Never gather, retry a craft, or spend the iron reserve."""
    shortages = Counter()
    consumer = "unknown"
    try:
        consumer = "composter" if MC + "composter" in needed else (
            "cane_machine" if MC + "sugar_cane" in needed else "crafter_machine")
        require(all(type(n) is int and 0 < n <= LIMITS.get(k, 0) for k, n in needed.items()),
                "unsupported_requirements")
        pack = bench.available_pack(client)
        expected = _counts(pack)
        if Counter(needed) <= expected:
            return True
        anchor = _base_anchor(state)
        require(anchor, "no_home")
        jobs.safe(client, anchor)
        stock = {}
        try:
            pulls, crafts = _plan(expected, needed, stock)
        except ValueError:
            stock = _sources(state, anchor)
            pulls, crafts = _plan(expected, needed, stock, shortages=shortages)
        # Do not rely on an ingredient stack being exhausted to fit its output.
        outputs = {item for item, _, _ in crafts}
        require(sum(not s["count"] for s in pack) >= len(pulls) + len(outputs), "insufficient_space")
        if crafts:
            found = bench.scan(client, anchor, [])
            require(bench.complete(found, anchor) and bench.tables(found, anchor), "no_home_table")
            table = bench.tables(found, anchor)[0]
        for item, n in pulls.items():
            jobs.safe(client, anchor)
            pos = stock[item][1]
            require(_sources(state, anchor, item).get(item) == stock[item], "changed_source")
            require(withdraw_bounded_items(client, pos, [item], target_total=expected[item] + n,
                                           open_attempts=1, allow_recovery_access=False) == n,
                    "withdrawal_unverified")
            expected[item] += n
            require(_counts(bench.available_pack(client)) == expected, "withdrawal_delta")
        if crafts:
            require(jobs.approach_container(client, table), "table_unreachable")
            for craft in crafts:
                _craft(client, anchor, table, expected, *craft)
        actual = _counts(bench.available_pack(client))
        require(actual == expected and Counter(needed) <= actual, "final_inventory")
        return True
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        emit_diagnostic("machine_materials", outcome="blocked", reason=reason[:100], consumer=consumer,
                        shortages=dict(shortages), suppliers={k: supplier(k) for k in shortages})
        return False
