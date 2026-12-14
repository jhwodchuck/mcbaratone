import pytest

from baritone_client.common.utility_recipes import run_recipe


def job(family="stonecutter"):
    return {
        "family": family,
        "position": [1, 2, 3],
        "action": "craft",
        "inputs": [{"slot": 0, "item_id": "minecraft:stone", "count": 1}],
        "expected": {"item_id": "minecraft:stone_slab", "count": 1},
        "choice_index": 0,
    }


class Transport:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def dispatch(self, route, payload):
        self.calls.append((route, payload))
        return next(self.responses)


class Client:
    def __init__(self, responses):
        self.transport = Transport(responses)


def test_requires_exact_family_and_schema_before_io():
    c = Client([])
    with pytest.raises(ValueError):
        run_recipe(c, {**job(), "family": "unknown"}, guard=lambda: None)
    with pytest.raises(ValueError):
        run_recipe(c, {**job(), "position": [1, True, 3]}, guard=lambda: None)
    assert c.transport.calls == []


def test_refuses_unverified_target_without_opening_menu():
    c = Client([{"data": {"id": "minecraft:oak_planks", "loaded": True}}])
    with pytest.raises(RuntimeError, match="identity"):
        run_recipe(c, job(), guard=lambda: None)
    assert [call[0] for call in c.transport.calls] == ["get_block"]


@pytest.mark.parametrize(
    "family", ["stonecutter", "loom", "anvil", "smithing_table", "grindstone", "cartography_table"]
)
def test_all_families_have_explicit_single_action_schema(family):
    from baritone_client.common.utility_recipes import _validate

    j = job(family)
    if family == "loom":
        j["pattern"] = "minecraft:stripe"
    if family == "anvil":
        j["budget"] = {"max_levels": 3}
    assert _validate(j)["family"] == family


def test_rejects_duplicate_input_slots():
    j = job()
    j["inputs"].append(dict(j["inputs"][0]))
    with pytest.raises(ValueError, match="unique"):
        from baritone_client.common.utility_recipes import _validate

        _validate(j)


def test_stonecutter_autoselect_requires_unique_exact_preview():
    from baritone_client.common.utility_recipes import _choice

    screen = {
        "visible_recipes": [
            {"slot": 0, "id": "minecraft:stone_slab", "components": {}},
            {"slot": 1, "id": "minecraft:stone_stairs", "components": {}},
        ]
    }
    assert _choice(screen, "stonecutter", job()["expected"], {}) == 0
    screen["visible_recipes"].append({"slot": 2, "id": "minecraft:stone_slab", "components": {}})
    with pytest.raises(ValueError, match="unambiguous"):
        _choice(screen, "stonecutter", job()["expected"], {})


def test_loom_resolves_registered_pattern_not_position_guess():
    from baritone_client.common.utility_recipes import _choice

    j = {"pattern": "minecraft:stripe"}
    screen = {"selectable_patterns": ["minecraft:flower", "minecraft:stripe"]}
    assert _choice(screen, "loom", {}, j) == 1
    with pytest.raises(ValueError, match="unambiguous"):
        _choice({"selectable_patterns": ["minecraft:stripe", "minecraft:stripe"]}, "loom", {}, j)


def test_anvil_repair_schema_requires_budget_without_rename():
    from baritone_client.common.utility_recipes import _validate

    j = job("anvil")
    j.pop("choice_index")
    with pytest.raises(ValueError, match="budget"):
        _validate(j)
    j["budget"] = {"max_levels": 3}
    assert _validate(j)["family"] == "anvil"
    j["operation"] = "rename"
    with pytest.raises(ValueError, match="name"):
        _validate(j)


def test_guard_rejects_before_interact_dispatch():
    block = {"data": {"id": "minecraft:stonecutter", "loaded": True}}
    c = Client(
        [
            block,
            {
                "data": {
                    "type": "InventoryMenu",
                    "sync_id": 0,
                    "workstation_token": "inventory",
                    "total_slots": 46,
                    "cursor": {"id": "minecraft:air", "count": 0},
                    "cursor_empty": True,
                    "slots": [
                        {"slot": i, "id": "minecraft:air", "count": 0, "max_count": 64}
                        for i in range(46)
                    ],
                }
            },
        ]
    )

    def deny():
        raise RuntimeError("unsafe")

    with pytest.raises(RuntimeError, match="unsafe"):
        run_recipe(c, job(), guard=deny)
    assert [route for route, _ in c.transport.calls] == ["get_block", "get_screen"]


def test_refuses_multiple_inventory_sources_for_same_ingredient():
    from baritone_client.common.utility_recipes import _source_slot

    screen = {
        "total_slots": 38,
        "slots": [
            {"slot": 0, "id": "minecraft:air", "count": 0},
            {"slot": 2, "id": "minecraft:stone", "count": 1},
            {"slot": 3, "id": "minecraft:stone", "count": 1},
        ],
    }
    with pytest.raises(ValueError, match="uniquely"):
        _source_slot(screen, "minecraft:stone", 1)
