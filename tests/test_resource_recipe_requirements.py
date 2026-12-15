"""Offline checks for shared recipe costs and recursive requirements."""

from baritone_client.automator.resource_manager import (
    ResourceManager,
    ResourceRequirementValidator,
)


def test_plank_output_requires_matching_log():
    validator = ResourceRequirementValidator(ResourceManager.DEFAULT_RECIPES, ResourceManager.EQUIVALENCIES)
    assert validator.has_requirement("minecraft:birch_planks", 4, {"minecraft:birch_log": 1})
    assert not validator.has_requirement("minecraft:birch_planks", 4, {"minecraft:oak_log": 1})


def test_recursive_recipe_cycle_does_not_satisfy_requirement():
    recipes = {
        "a": {"ingredients": [("b", 1)], "yield": 1},
        "b": {"ingredients": [("a", 1)], "yield": 1},
    }
    validator = ResourceRequirementValidator(recipes, {})
    assert not validator.has_requirement("a", 1, {})
    assert validator.has_requirement("a", 1, {"b": 1})


def test_torch_accepts_either_fuel():
    validator = ResourceRequirementValidator(ResourceManager.DEFAULT_RECIPES, ResourceManager.EQUIVALENCIES)
    assert validator.has_requirement("minecraft:torch", 4, {"minecraft:charcoal": 1, "minecraft:stick": 1})


def test_slab_rounds_up_to_full_crafts():
    validator = ResourceRequirementValidator(ResourceManager.DEFAULT_RECIPES, ResourceManager.EQUIVALENCIES)
    assert validator.has_requirement("minecraft:birch_slab", 7, {"minecraft:birch_planks": 6})
    assert not validator.has_requirement("minecraft:birch_slab", 7, {"minecraft:birch_planks": 5})
    assert "minecraft:composter" in ResourceManager.DEFAULT_RECIPES


def test_live_recipe_uses_resolved_output_and_canonical_cost():
    from types import SimpleNamespace

    transport = SimpleNamespace(dispatch=lambda *args, **kwargs: {"recipes": [
        {"id": "minecraft:birch_slab", "type": "minecraft:crafting_shaped",
         "ingredients": [["minecraft:oak_planks"]], "yield": 1},
        {"type": "minecraft:crafting_shapeless", "ingredients": [["minecraft:stick"]]},
    ]})
    manager = ResourceManager(SimpleNamespace(transport=transport))
    manager.initialize_recipes()
    assert manager.recipes["minecraft:birch_slab"]["ingredients"] == [("minecraft:birch_planks", 3)]


def test_composter_can_use_crafted_birch_slabs():
    validator = ResourceRequirementValidator(ResourceManager.DEFAULT_RECIPES, ResourceManager.EQUIVALENCIES)
    assert validator.has_requirement("minecraft:composter", 1, {"minecraft:birch_planks": 6})
    assert not validator.has_requirement("minecraft:composter", 1, {"minecraft:birch_planks": 5})


def test_existing_slab_reduces_the_required_batches():
    validator = ResourceRequirementValidator(ResourceManager.DEFAULT_RECIPES, ResourceManager.EQUIVALENCIES)
    pack = {"minecraft:birch_slab": 1, "minecraft:birch_planks": 3}
    assert validator.has_requirement("minecraft:composter", 1, pack)


def test_overlapping_requests_cannot_share_the_same_ingredient():
    validator = ResourceRequirementValidator({
        "first": {"ingredients": [("raw", 1)]},
        "second": {"ingredients": [("raw", 1)]},
    }, {})
    assert validator.has_requirement("first", 1, {"raw": 1})
    assert validator.has_requirement("second", 1, {"raw": 1})
    assert not validator.has_requirements({"first": 1, "second": 1}, {"raw": 1})
    assert validator.get_missing_requirements({"first": 1, "second": 1}, {"raw": 1}) == {"second": 1}


def test_interchangeable_and_exact_inputs_cannot_count_the_same_carried_unit():
    validator = ResourceRequirementValidator({
        "result": {"ingredients": [("#group", 1), ("a", 1)]},
    }, {"#group": ["a", "b"]})
    assert not validator.has_requirement("result", 1, {"a": 1})
    assert validator.has_requirement("result", 1, {"a": 1, "b": 1})


def test_resource_requirements_include_alternate_yields():
    validator = ResourceRequirementValidator(ResourceManager.DEFAULT_RECIPES, ResourceManager.EQUIVALENCIES)
    assert validator.has_requirement("minecraft:stick", 1, {"minecraft:bamboo": 2})
    assert not validator.has_requirement("minecraft:stick", 2, {"minecraft:bamboo": 2})
    assert validator.has_requirement("minecraft:stick", 5, {"minecraft:bamboo": 2, "minecraft:oak_planks": 2})
