"""Controller entry points for quantity-aware planning and verified crafting.

`ensure` takes a final inventory target. `craft` requests additional output.
The machine adapter retains its managed-storage, reserve and combat policies.
"""
from collections import Counter
from itertools import groupby

from ..observability import emit_diagnostic
from .crafting_engine import RECIPES
from .crafting_plan import PlanningError, plan
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

# Only routine intermediates may be made implicitly. In particular a request
# for a metal tool must not authorize breaking down blocks or equipment.
_INTERMEDIATES = frozenset(
    item for item in RECIPES if item.endswith("_planks")
) | frozenset(RECIPES["minecraft:composter"]["grid"][0].split("|")) | {
    "minecraft:stick", "minecraft:paper", "minecraft:book", "minecraft:chest",
    "minecraft:crafting_table", "minecraft:dropper",
}


def _id(item):
    return item if ":" in item else "minecraft:" + item


def _display(row, item):
    """Convert a live display's list of per-slot choices into a bounded grid."""
    if not isinstance(row, dict) or row.get("id") != item:
        return None
    cells, output = row.get("ingredients"), row.get("yield")
    if not isinstance(cells, list) or not 1 <= len(cells) <= 9 or type(output) is not int or output < 1:
        return None
    if row.get("type") == "minecraft:crafting_shaped":
        width, height = row.get("width"), row.get("height")
        if any(type(v) is not int or not 1 <= v <= 3 for v in (width, height)) or width * height != len(cells):
            return None
        side = max(2, width, height)
    elif row.get("type") == "minecraft:crafting_shapeless":
        width = side = 2 if len(cells) <= 4 else 3
    else:
        return None
    grid = [None] * (side * side)
    for index, options in enumerate(cells):
        if not isinstance(options, list) or any(
            not isinstance(i, str) or ":" not in i or "|" in i or i == "minecraft:air" for i in options
        ):
            return None
        grid[index // width * side + index % width] = "|".join(dict.fromkeys(options)) or None
    if any(grid):
        return {"grid": grid, "output": output}


def _catalog(client, item):
    from . import inventory

    # Locked recipes do not appear in the client's book. Only use validated
    # display entries for unknown IDs; the bridge verifies the actual preview.
    if item in RECIPES:
        return RECIPES
    if item == "minecraft:suspicious_stew":
        return {}
    variants = [v for row in inventory.get_recipes_for(client, item) if (v := _display(row, item))]
    return {**RECIPES, item: {**variants[0], "variants": variants[1:]}} if variants else {}


def check(client, item, count=1):
    """Read-only preflight for additional output from the carried inventory."""
    from . import inventory

    item = _id(item)
    if type(count) is not int or count <= 0:
        raise ValueError("positive output count required")
    recipes = _catalog(client, item)
    if not recipes:
        return dict(can_craft=False, recipe_id=None, missing=[], reason="unknown_recipe")
    counts = inventory.get_inventory(client)
    try:
        steps = plan(counts, {item: counts.get(item, 0) + count}, recipes=recipes,
                     allowed=_INTERMEDIATES | {item})
    except PlanningError as exc:
        return dict(can_craft=False, recipe_id=item, reason=str(exc),
                    missing=[{"item": k, "count": n} for k, n in exc.missing.items()])
    return dict(can_craft=True, recipe_id=item, missing=[], operations=len(steps))


def _record(item, requested, success, reason, before=None, after=None, inputs=()):
    produced = consumed = None
    if before is not None and after is not None:
        produced = max(0, after.get(item, 0) - before.get(item, 0))
        consumed = None if not inputs else {i: before[i] - after.get(i, 0) for i in inputs if before.get(i, 0) > after.get(i, 0)}
    emit_diagnostic("craft_outcome", source="crafting", item=item, requested=requested,
                    produced=produced, consumed=consumed, success=success, reason=reason)


def execute_grid(client, item, target, *, recipes=RECIPES, reserves=None, select_menu=False):
    """Use an open table or select a fitting menu. Recheck stock between batches."""
    from . import harness_ops, inventory

    counts = inventory.get_inventory(client)
    try:
        steps = plan(counts, {item: target}, recipes=recipes, allowed=_INTERMEDIATES | {item},
                     reserves=reserves)
    except PlanningError as exc:
        _record(item, target - counts.get(item, 0), False, str(exc))
        return False
    player = select_menu and all(
        slot in (1, 2, 4, 5) for _, cells, _ in steps for _, slot in cells
    )
    for index, (step, group) in enumerate(groupby(steps)):
        output, placements, yield_count = step
        repeats = sum(1 for _ in group)
        if index and player:
            counts = inventory.get_inventory(client)
        if (index or select_menu) and not player:
            if not inventory._open_manual_crafting_table(client, bootstrap=False):
                _record(output, repeats * yield_count, False, "table_unavailable")
                return False
            counts = inventory.get_inventory(client)
        cost = Counter(i for i, _ in placements)
        if any(counts.get(i, 0) < n * (1 if i == output else repeats) + (reserves or {}).get(i, 0) for i, n in cost.items()):
            _record(output, repeats * yield_count, False, "changed_inputs")
            return False
        before = counts.get(output, 0)
        expected = before + repeats * (yield_count - cost[output])
        requested = min(target - before, repeats * yield_count) if output == item else repeats * yield_count
        ok = False
        reason = "interrupted"
        try:
            if player:
                from . import crafting_grid

                cells = [(i, {1: 1, 2: 2, 4: 3, 5: 4}[slot]) for i, slot in placements]
                placed = crafting_grid.open_player_grid(client) and crafting_grid.craft_recipe(
                    client, output, cells, repeats, yield_count, player=True
                )
            else:
                placed = harness_ops.craft_recipe_manual(
                    client, output, placements, crafts=repeats, output_per_recipe=yield_count
                )
            if not placed:
                reason = "placement_failed"
                return False
            ok = inventory._wait_craft_result(client, output, expected)
            reason = "verified" if ok else "output_unverified"
            if not ok:
                return False
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            reason = type(exc).__name__
            return False
        finally:
            try:
                after = inventory.get_inventory(client)
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
            except Exception:
                after = None
            _record(output, requested, ok, reason, counts, after, cost)
    return True


def craft(client, item, count=1):
    """Craft additional items, retaining existing survival preparation rules."""
    from . import inventory

    if type(count) is not int or count < 0:
        return False
    if count == 0:
        return True
    item = _id(item)
    try:
        return inventory._craft_prepared(client, item, count)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        _record(item, count, False, type(exc).__name__)
        return False


def ensure(client, item, quantity=1, *, state=None, allow_storage=False, allow_gathering=False,
           reserves=None):
    """Reach a carried target with explicit acquisition policy. Never retry a failed mutation."""
    from . import inventory

    item = _id(item)
    if type(quantity) is not int or quantity < 0:
        return False
    if quantity == 0:
        return True
    if allow_storage:
        # Only the bounded home planner knows which chests it owns. Never
        # silently relax its limits or fall through after uncertain transfers.
        from ..automator.machine_materials import supply

        if state is None or reserves or allow_gathering:
            raise ValueError("Managed storage requires state and the machine reserve policy")
        return supply(client, state, {item: quantity})
    if inventory.count_item(client, item) >= quantity:
        return True
    if allow_gathering:
        from .resources import ensure_supplies

        if reserves:
            raise ValueError("Automatic gathering uses the progression reserve policy")
        return (ensure_supplies(client, {item: quantity}).success
                and inventory.count_item(client, item) >= quantity)
    recipes = _catalog(client, item)
    if not recipes:
        _record(item, quantity, False, "unknown_recipe")
        return False
    return execute_grid(client, item, quantity, recipes=recipes, reserves=reserves, select_menu=True)


def run_station(client, station, *, action, **kwargs):
    """Run a specialized, verified workstation operation with its existing result type."""
    from .crafting_stations import run_station as run

    return run(client, station, action=action, **kwargs)
