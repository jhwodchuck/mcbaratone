"""Offline dependency planning and shared inventory allocation checks."""

from collections import Counter

import pytest

from baritone_client.common.crafting_plan import PlanningError, plan


def recipe(*selectors, output=1, variants=()):
    return {"grid": [*selectors, *([None] * (4 - len(selectors)))],
            "output": output, "variants": variants}


def test_backtracks_across_crafts_to_keep_a_shared_ingredient():
    recipes = {"first": recipe("a|b"), "second": recipe("a")}
    pack = {"a": 1, "b": 1}
    assert plan(pack, {"first": 1, "second": 1}, recipes=recipes) == [
        ("first", [("b", 1)], 1),
        ("second", [("a", 1)], 1),
    ]
    assert pack == {"a": 1, "b": 1}


def test_preserves_exact_slots_when_mixing_choices():
    assert plan({"a": 1, "b": 1, "c": 1}, {"result": 1},
                recipes={"result": recipe("a|b", "a", "b|c")}) == [
        ("result", [("b", 1), ("a", 2), ("c", 4)], 1),
    ]


def test_combines_variant_yields_with_carried_output_and_reuses_leftovers():
    stick = "minecraft:stick"
    planks = "minecraft:oak_planks"
    bamboo = "minecraft:bamboo"
    result = "minecraft:torch"
    plan_steps = plan({stick: 1, planks: 2, bamboo: 2, "minecraft:coal": 1},
                      {stick: 5, result: 4})
    assert [(item, output) for item, _, output in plan_steps] == [(stick, 4), (stick, 1), (result, 4)]
    pack = Counter({stick: 1, planks: 2, bamboo: 2, "minecraft:coal": 1})
    for item, placements, output in plan_steps:
        ingredients = Counter(ingredient for ingredient, _ in placements)
        assert ingredients <= pack
        pack.subtract(ingredients)
        pack[item] += output
    assert pack[stick] == 5 and pack[result] == 4


def test_reports_shortages_after_pack_and_stock_without_mutating_pull_counts():
    pulls = Counter()
    with pytest.raises(PlanningError) as exc:
        plan({"a": 1}, {"result": 2}, recipes={"result": recipe("a", "b")},
             stock={"b": 1}, pulls=pulls)
    assert exc.value.missing == {"a": 1, "b": 1}
    assert not pulls


def test_craft_limits_and_recipe_allowlist():
    recipes = {"intermediate": recipe("raw"), "result": recipe("intermediate")}
    with pytest.raises(PlanningError, match="craft_limit"):
        plan({"raw": 1}, {"result": 1}, recipes=recipes, max_crafts=1)
    with pytest.raises(PlanningError, match="planning_limit"):
        plan({"raw": 1}, {"result": 1}, recipes=recipes, max_steps=1)
    with pytest.raises(PlanningError) as exc:
        plan({"raw": 1}, {"result": 1}, recipes=recipes, allowed={"result"})
    assert exc.value.missing == {"intermediate": 1}


def test_unseeded_conversion_cycle_cannot_produce_items():
    recipes = {"a": recipe("b"), "b": recipe("a")}
    with pytest.raises(PlanningError):
        plan({}, {"a": 1}, recipes=recipes)
    assert plan({"b": 1}, {"a": 1}, recipes=recipes) == [("a", [("b", 1)], 1)]


def test_prefers_a_carried_variant_over_crafting_another_variants_inputs():
    assert plan({"minecraft:bamboo": 2, "minecraft:oak_log": 1}, {"minecraft:stick": 1}) == [
        ("minecraft:stick", [("minecraft:bamboo", 1), ("minecraft:bamboo", 4)], 1),
    ]


def test_duplication_recipe_can_use_a_seed_already_held_for_the_finish_count():
    steps = plan({"template": 1, "diamond": 2}, {"template": 3},
                 recipes={"template": recipe("template", "diamond", output=2)})
    assert steps == [("template", [("template", 1), ("diamond", 2)], 2)] * 2


def test_repeated_crafts_group_the_same_available_substitution():
    torch = "minecraft:torch"
    steps = plan({"minecraft:stick": 3, "minecraft:coal": 1, "minecraft:charcoal": 2}, {torch: 12})
    assert [cells[0][0] for _, cells, _ in steps] == ["minecraft:coal", "minecraft:charcoal",
                                                    "minecraft:charcoal"]
