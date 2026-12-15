"""Bounded provisioning of small home machines from the pack and managed chests."""

from collections import Counter

from ..common.chest_pairs import _data, _valid_slot
from ..common.container_transfer import withdraw_bounded_items
from ..common.crafting_engine import RECIPES, manual_spec, table_slots
from ..common.food_supply import _base_anchor
from ..common.harness_ops import open_container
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
    "crafter", "barrel", "stone_button",
)}
LIMITS[MC + "cobblestone"] = 4
COMPONENTS = {MC + name for name in (
    "hopper", "observer", "piston", "chest", "barrel", "crafter", "crafting_table",
    "dropper", "stone_button",
)}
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
    allowed = {pos for pos, row, _ in _home_rows(catalog, anchor)
               if row.get("container_type") == MC + "chest" and row.get("capacity_slots") in (27, 54)
               and _fleet_managed(row)} - unavailable(state)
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


def _plan(pack, needed, stock):
    """Simulate the entire bill, reserving finished components before their ingredients."""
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
        raise ValueError("missing_" + choices[0].removeprefix(MC))

    def use(item, amount):
        if available[item] < amount and item in stock:
            take = min(amount - available[item], in_storage(item))
            if take:
                pulls[item] += take
                available[item] += take
        while available[item] < amount:
            ingredients = _ingredient_choices(item)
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
    require(len(pulls) <= MAX_PULLS, "withdrawal_limit")
    return pulls, crafts


def _craft(client, anchor, table, expected, item, placements, output):
    with jobs.exclusive_combat_action(client, blocking=False) as acquired:
        require(acquired, "controls_busy")
        jobs.safe(client, anchor)
        require(_counts(bench.available_pack(client)) == expected, "changed_pack")
        require(jobs._stand_block(client, *table) == bench.TABLE and open_container(
            client, table, attempts=1, allow_reposition=False), "table_unavailable")

        def screen():
            data = _data(client.transport.dispatch("get_screen", {}))
            require(data["type"] == "CraftingMenu" and data["cursor_empty"] is True
                    and type(data["sync_id"]) is int and data["sync_id"] > 0, "wrong_menu")
            return data

        sync = screen()["sync_id"]

        def verify():
            current = screen()
            slots = current["slots"]
            require(current["sync_id"] == sync and len(slots) == 46
                    and all(_valid_slot(s) and s["slot"] == i for i, s in enumerate(slots))
                    and not any(s["count"] for s in slots[:10])
                    and _counts(slots[10:]) == expected, "unexpected_crafting_inventory")

        try:
            verify()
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
    try:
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
            pulls, crafts = _plan(expected, needed, stock)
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
        emit_diagnostic("machine_materials", outcome="blocked", reason=reason[:100])
        return False
