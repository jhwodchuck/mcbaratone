"""Bounded provisioning of small home machines from the pack and managed chests."""

from collections import Counter
import sqlite3

from ..common import container_reads
from ..common.chest_pairs import _data, _valid_slot
from ..common.container_transfer import withdraw_bounded_items
from ..common.crafting_engine import RECIPES, table_slots
from ..common.crafting_plan import PlanningError, plan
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
    recipe = RECIPES[item]
    return tuple(choices for variant in (recipe, *recipe.get("variants", ()))
                 for _, choices in table_slots(variant))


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


def _sources(state, anchor, only=None, *, exclude=()):
    catalog = _Stock(state)
    feed = catalog.find_item(only) if only in FEED else None
    if feed == []:
        return {}
    allowed = {pos for pos, row, _ in _home_rows(catalog, anchor)
               if row.get("container_type") == MC + "chest" and row.get("capacity_slots") in (27, 54)
               and _fleet_managed(row)} - unavailable(state) - set(exclude)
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
    """Reserve all components and needed pulls before touching inventory."""
    pulls = Counter()
    try:
        crafts = plan(pack, needed, allowed={item for item in SUPPLIES if _ingredient_choices(item)},
                      stock={item: count for item, (count, _) in stock.items()}, pulls=pulls,
                      max_crafts=MAX_CRAFTS, max_pulls=MAX_PULLS, reserves={IRON: LOW_STOCK},
                      diagnose_missing=shortages is not None)
    except PlanningError as exc:
        if shortages is not None:
            shortages.update(exc.missing)
        raise
    return pulls, crafts


def _craft(client, anchor, table, expected, item, placements, output):
    try:
        _verified_craft(client, anchor, table, expected, item, placements, output)
    except Exception as exc:
        emit_diagnostic("craft_outcome", item=item, requested=output, produced=None, success=False,
                        reason=str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                        consumed=None, source="machine")
        raise
    emit_diagnostic("craft_outcome", item=item, requested=output, produced=output, success=True,
                    reason="verified", consumed=dict(Counter(k for k, _ in placements)), source="machine")


def _access_result(client, table, verified):
    attempt = getattr(client, "_container_stand", None)
    stand = attempt[1] if attempt and attempt[0] == table else None
    container_reads.remember_access(client, table, verified)
    emit_diagnostic("workstation_access", station=table, access_stand=stand, verified=verified)


def _approach_table(client, anchor, table):
    """Accept one observed stand after a short approach misses its exact destination."""
    from ..common.navigation import _verified_navigation_state
    from ..common.storage_safety import storage_distance, storage_travel_safe

    prior = getattr(client, "_last_navigation_evidence", None)
    if jobs.approach_container(client, table):
        return
    require(not getattr(client, "_storage_survival_abort", False)
            and not getattr(client, "_last_navigation_survival_abort", False), "table_survival_abort")
    # Only a freshly completed walk can authorize the alternate stand. Never
    # interpret a stale navigation result as evidence after a failed state read.
    if (getattr(client, "_last_navigation_evidence", None) is prior
            or getattr(client, "_last_navigation_outcome", None) not in ("arrived", "stalled", "timeout")):
        _access_result(client, table, False)
        raise ValueError("table_unreachable")
    jobs.safe(client, anchor)
    live = _verified_navigation_state(_data(client.transport.dispatch("get_state", {})))
    stand = tuple(live["block_position"][axis] for axis in "xyz")
    require(live.get("is_pathing") is False and live.get("is_on_ground") is True
            and live.get("dimension") == MC + "overworld" and storage_travel_safe(live)
            and abs(stand[1] - table[1]) <= 2 and storage_distance(live, table) <= 4.5,
            "table_out_of_reach")
    require(all(n.is_integer() for n in stand), "table_stand_unverified")
    stand = tuple(map(int, stand))
    require(container_reads._safe_stand(client, stand), "table_stand_unverified")
    client._container_stand = (table, stand)


def _verified_craft(client, anchor, table, expected, item, placements, output):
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
            _access_result(client, table, False)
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
                _access_result(client, table, False)
                raise
            _access_result(client, table, True)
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
            _approach_table(client, anchor, table)
            for craft in crafts:
                _craft(client, anchor, table, expected, *craft)
        actual = _counts(bench.available_pack(client))
        require(actual == expected and Counter(needed) <= actual, "final_inventory")
        return True
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        emit_diagnostic("machine_materials", outcome="blocked", reason=reason[:100], consumer=consumer,
                        shortages=dict(shortages), suppliers={k: supplier(k) for k in shortages})
        return False
