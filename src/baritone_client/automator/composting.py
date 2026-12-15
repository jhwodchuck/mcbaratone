"""A composter at home that turns surplus seeds and saplings into bone meal.

Harvests leave far more wheat seeds than replanting needs, and the grove's
felled trunks drop more saplings than it plants. Both pile up: seeds have
clogged A1's pack, and thrown-away items get picked straight back up. A
composter takes them instead. Each item may raise its level by one (seeds
30%, saplings 30%, carrots 65%); at level 7 it ripens to 8 and gives one
bone meal.

The composter is a one-block ``Blueprint``. A visit composts at most
``MAX_ITEMS`` of whatever is over its keep, carried or in home storage, and
empties the composter whenever it is full. Bone meal stays in the pack for
the crops.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional, Tuple

from ..common.crafting_engine import RECIPES, table_slots
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from . import blueprint
from .blueprint import Blueprint

KEY = "composter"
COMPOSTER = "minecraft:composter"
BONE_MEAL = "minecraft:bone_meal"
#: (item, how many to keep at home and in the pack), composted in this order.
COMPOSTABLE: Tuple[Tuple[str, int], ...] = (
    ("minecraft:wheat_seeds", 64),
    ("minecraft:beetroot_seeds", 32),
    ("minecraft:oak_sapling", 32),
    ("minecraft:birch_sapling", 32),
    ("minecraft:spruce_sapling", 32),
    ("minecraft:carrot", 1024),
)
MAX_ITEMS = 64
#: Surplus worth a visit on its own.
MIN_SURPLUS = 16
SCORE = 95
CHECK_SECONDS = 6 * 3600.0
#: When more surplus is left after a visit, come back soon.
AGAIN_SECONDS = 600.0
RIPEN_SECONDS = 1.5


def _count(client: Any, item: str) -> int:
    from .furnace_bank import _count as count

    return count(client, item)


def _stored(state: Any, item: str) -> int:
    from .furnace_bank import _stored as stored

    return stored(state, item)


def supply_composter(client: Any, state: Any, block: str, wanted: int) -> int:
    """Carry a composter: from home storage, else crafted from seven wooden slabs."""
    from ..common.inventory import _craft_family_count, _ensure_raw_planks
    from ..common.resources import _craft_with_table

    carried = blueprint.stock(client, state, block, wanted, "COMPOSTER")
    if block != COMPOSTER or carried >= wanted:
        return carried

    recipe = RECIPES[COMPOSTER]
    cells = list(table_slots(recipe))
    batches = (wanted - carried + recipe["output"] - 1) // recipe["output"]
    slabs = {item: _count(client, item) for item in cells[0][1]}
    missing = batches * len(cells) - sum(slabs.values())
    slab_inputs = {}
    for slab in slabs:
        slab_recipe = RECIPES[slab]
        plank_cells = list(table_slots(slab_recipe))
        slab_inputs[slab] = (plank_cells[0][1][0], len(plank_cells), slab_recipe["output"])

    try:
        while missing > 0:
            plank_counts = {plank: _count(client, plank) for plank, _, _ in slab_inputs.values()}
            batch_counts = {slab: plank_counts[plank] // cost for slab, (plank, cost, _) in slab_inputs.items()}
            slab = max(batch_counts, key=batch_counts.get)
            if not batch_counts[slab]:
                needed = min(cost - plank_counts[plank] for plank, cost, _ in slab_inputs.values())
                if not _ensure_raw_planks(client, _craft_family_count(client, "minecraft:oak_planks") + needed):
                    break
                # The plank helper may choose a different wood than the one we were short of.
                if not any(_count(client, plank) >= cost for plank, cost, _ in slab_inputs.values()):
                    break
                continue
            output = slab_inputs[slab][2]
            craft_batches = min((missing + output - 1) // output, batch_counts[slab])
            target = slabs[slab] + craft_batches * output
            if not _craft_with_table(client, slab, target):
                break
            actual = _count(client, slab)
            if actual < target:
                break
            missing -= actual - slabs[slab]
            slabs[slab] = actual
        if missing <= 0:
            _craft_with_table(client, COMPOSTER, wanted)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"COMPOSTER: could not craft a composter ({exc})")
    return _count(client, COMPOSTER)


BIN = blueprint.register(Blueprint(KEY, "composter", 3, 2, 2, 1, ((1, 1, 1, COMPOSTER),), supply_composter))


def _record(state: Any) -> dict:
    return blueprint.record_of(state, KEY)


def built(state: Any) -> bool:
    return blueprint.origin_of(state, KEY) is not None and bool(_record(state).get("finished"))


def bin_cell(origin) -> Tuple[int, int, int]:
    return origin[0] + 1, origin[1] + 1, origin[2] + 1


def stand(origin) -> Tuple[int, int, int]:
    return origin[0] + 1, origin[1] + 1, origin[2]


def surplus(client: Any, state: Any) -> Dict[str, int]:
    """Items over their keep, carried and stored together."""
    found = {}
    for item, keep in COMPOSTABLE:
        extra = _count(client, item) + _stored(state, item) - keep
        if extra > 0:
            found[item] = extra
    return found


def _empty(client: Any, cell) -> bool:
    from ..common.utility_processing import extract_compost
    from ..common.utility_production import _select_empty_hand

    time.sleep(RIPEN_SECONDS)  # level 7 ripens to 8 a second later
    _select_empty_hand(client)
    return bool(extract_compost(client, cell).get("ok"))


def tend(client: Any, state: Any, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """Compost up to ``MAX_ITEMS`` of the surplus and empty the bin whenever it fills."""
    from ..common.inventory import select_item
    from ..common.navigation import goto
    from ..common.utility_processing import compost_item

    current = time.time() if now is None else float(now)
    record = _record(state)
    origin = blueprint.origin_of(state, KEY)
    cell = bin_cell(origin)
    extra = surplus(client, state)
    budget = MAX_ITEMS
    for item, count in extra.items():
        wanted = min(count, budget)
        if _count(client, item) < wanted:
            blueprint.stock(client, state, item, wanted, "COMPOSTER")
        budget -= min(wanted, _count(client, item))
        if budget <= 0:
            break
    goto(client, *stand(origin), timeout=60, tolerance=1.0)
    meal_before = _count(client, BONE_MEAL)
    used, emptied, problem = 0, 0, ""
    for item, count in extra.items():
        for _ in range(min(count, MAX_ITEMS - used)):
            if _count(client, item) <= 0 or not select_item(client, item, allow_swap=True):
                break
            result = compost_item(client, cell, item)
            status = result.get("status")
            if status in ("needs_maturation", "ready_for_extraction"):
                if not _empty(client, cell):
                    problem = "the full composter could not be emptied"
                    break
                emptied += 1
                continue
            if status not in ("composted", "compost_failed_or_unobserved"):
                problem = f"composting stopped: {status}"
                break
            used += 1
            if result.get("level") == 7 and _empty(client, cell):
                emptied += 1
        if problem or used >= MAX_ITEMS:
            break
    meal = _count(client, BONE_MEAL) - meal_before
    left = sum(surplus(client, state).values())
    record.update(last_run=current, composted=int(record.get("composted", 0)) + used,
                  next_check=current + (AGAIN_SECONDS if left >= MIN_SURPLUS and used and not problem
                                        else CHECK_SECONDS))
    detail = f"composter: composted {used}, emptied {emptied}, bone meal +{meal}, surplus left {left}"
    if problem:
        detail += f"; {problem}"
    print(f"COMPOSTER: {detail}")
    return used + meal > 0, detail, 0, used


def run_composting(client: Any, state: Any) -> Tuple[bool, str, int, int]:
    if built(state):
        return tend(client, state)
    return blueprint.run(client, state, BIN)


def select_composting(state: Any, signals: Any, cooldown_ready: bool, *, now: Optional[float] = None):
    """Build the bin once there is something to compost, then visit when surplus has built up."""
    from .house_upkeep import _house_origin
    from .local_opportunity import LocalOpportunity, OpportunityKind

    current = time.time() if now is None else float(now)
    house = _house_origin(state)
    if (not cooldown_ready or house is None or not getattr(signals, "safe_for_local_work", False)
            or not blueprint.due(state, KEY, now=current)):
        return None
    counter = getattr(signals, "count", None)
    extra = sum(max(0, (counter(item) if callable(counter) else 0) + _stored(state, item) - keep)
                for item, keep in COMPOSTABLE)
    if extra < MIN_SURPLUS:
        return None
    reason = f"compost {extra} surplus seeds and saplings" if built(state) else "build a composter at home"
    return LocalOpportunity(OpportunityKind.COMPOSTING, SCORE, reason, location=house)


__all__ = ["BIN", "COMPOSTABLE", "KEY", "bin_cell", "built", "run_composting", "select_composting", "surplus",
           "tend"]
