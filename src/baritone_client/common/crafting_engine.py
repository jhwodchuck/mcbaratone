"""Offline, versioned grid recipes shared with the Fabric bridge."""
import json
from importlib.resources import files
from typing import Mapping

RECIPES = json.loads(files(__package__).joinpath("crafting_recipes.json").read_text(encoding="utf-8"))


def table_slots(recipe):
    """Translate a packed 2x2 or 3x3 grid to one-based crafting table slots."""
    grid = recipe["grid"]
    width = 2 if len(grid) == 4 else 3
    for index, selector in enumerate(grid):
        if selector:
            yield 1 + (index // width) * 3 + index % width, selector.split("|")


def _allocate(recipe, counts):
    # Match each slot to one carried unit. Reassignment avoids using a scarce
    # exact ingredient in a slot that also accepts another material.
    owners = {}
    slots = dict(table_slots(recipe))

    def assign(slot, seen):
        for item in slots[slot]:
            for unit in range(min(counts.get(item, 0), len(slots))):
                key = item, unit
                if key in seen:
                    continue
                seen.add(key)
                if key not in owners or assign(owners[key], seen):
                    owners[key] = slot
                    return True
        return False

    if all(assign(slot, set()) for slot in slots):
        return sorted(((item, slot) for (item, _), slot in owners.items()), key=lambda p: p[1])
    return None


def manual_spec(item_id: str, counts: Mapping[str, int]):
    """Resolve one feasible operation without mutating the inventory snapshot."""
    primary = RECIPES.get(item_id)
    if primary:
        for recipe in (primary, *primary.get("variants", ())):
            placements = _allocate(recipe, counts)
            if placements:
                return {"placements": placements, "output": recipe["output"]}
    return None
