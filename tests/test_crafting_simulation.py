"""Exhaustive offline inventory checks for every shipped crafting grid."""
from collections import Counter

import pytest

from baritone_client.common import crafting_engine
from baritone_client.common.crafting_plan import plan


def _recipe_counts(recipe):
    # Give each ingredient slot its first accepted item. Repeated selectors
    # represent separate carried units, as they do in an actual inventory.
    return Counter(choices[0] for _, choices in crafting_engine.table_slots(recipe))


@pytest.mark.parametrize(
    "item, recipe_index",
    [(item, index) for item, primary in crafting_engine.RECIPES.items()
     for index, _ in enumerate((primary, *primary.get("variants", ())))],
)
def test_each_recipe_is_independently_satisfiable_and_consumes_distinct_stock(
    monkeypatch, item, recipe_index
):
    primary = crafting_engine.RECIPES[item]
    recipe = (primary, *primary.get("variants", ()))[recipe_index]
    recipe = {"grid": recipe["grid"], "output": recipe["output"]}
    # Expose exactly this grid to manual_spec so an earlier variant cannot
    # mask a broken alternative recipe.
    monkeypatch.setitem(crafting_engine.RECIPES, item, recipe)
    inventory = _recipe_counts(recipe)
    spec = crafting_engine.manual_spec(item, inventory)
    assert spec is not None
    assert spec["output"] == recipe["output"]
    assert len(spec["placements"]) == sum(inventory.values())
    assert Counter(material for material, _ in spec["placements"]) == inventory
    expected_slots = {slot for slot, _ in crafting_engine.table_slots(recipe)}
    assert {slot for _, slot in spec["placements"]} == expected_slots
    assert len({slot for _, slot in spec["placements"]}) == len(spec["placements"])

    steps = plan(inventory, {item: recipe["output"]}, recipes={item: recipe})
    assert len(steps) == 1
    result, placements, quantity = steps[0]
    assert result == item and quantity == recipe["output"]
    assert Counter(i for i, _ in placements) == inventory
    assert {slot for _, slot in placements} == expected_slots

    # Removing any one required unit must make the isolated recipe infeasible.
    for material in inventory:
        short = inventory.copy()
        short[material] -= 1
        assert crafting_engine.manual_spec(item, short) is None

    # Extra stock is not silently reused to satisfy more grid positions.
    assert crafting_engine.manual_spec(item, Counter()) is None
