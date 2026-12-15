from collections import Counter
from types import SimpleNamespace

import pytest

from baritone_client.common import crafting, crafting_grid, harness_ops, inventory, recipe_bridge

PLANK = "minecraft:birch_planks"
SLAB = "minecraft:birch_slab"
BIN = "minecraft:composter"


@pytest.fixture
def pack(monkeypatch):
    counts = Counter({PLANK: 6})
    batches = []
    events = []
    monkeypatch.setattr(inventory, "get_inventory", lambda client: dict(counts))
    monkeypatch.setattr(inventory, "_wait_craft_result", lambda client, item, target: counts[item] >= target)
    monkeypatch.setattr(crafting, "emit_diagnostic", lambda event, **data: events.append(data))

    def open_table(client, *, bootstrap):
        assert not bootstrap
        return True

    def place(client, output, placements, crafts, output_per_recipe):
        batches.append((output, crafts))
        for item, _ in placements:
            counts[item] -= crafts
            assert counts[item] >= 0
        counts[output] += crafts * output_per_recipe
        return True

    monkeypatch.setattr(inventory, "_open_manual_crafting_table", open_table)
    monkeypatch.setattr(harness_ops, "craft_recipe_manual", place)
    return counts, batches, events


def test_composter_plans_two_batches_and_keeps_surplus(pack):
    counts, batches, events = pack
    assert crafting.check(None, BIN)["operations"] == 3
    assert crafting.ensure(None, "composter")
    assert crafting.ensure(None, BIN)
    assert counts == Counter({SLAB: 5, BIN: 1})
    assert batches == [(SLAB, 2), (BIN, 1)]
    assert events[0]["consumed"] == {PLANK: 6}
    assert events[-1]["success"]


def test_reserves_and_partial_stock(pack):
    counts, batches, _ = pack
    assert not crafting.ensure(None, BIN, reserves={PLANK: 3})
    assert not batches
    counts[SLAB] = 1
    assert crafting.ensure(None, BIN, reserves={PLANK: 3})
    assert counts[PLANK] == 3
    assert batches == [(SLAB, 1), (BIN, 1)]


@pytest.mark.parametrize("timeout", [True, False])
def test_uncertain_or_short_output_stops_plan(pack, monkeypatch, timeout):
    counts, _, events = pack

    def partial(client, item, cells, **kwargs):
        assert item == SLAB
        counts[PLANK] -= 3
        counts[SLAB] += 6
        if timeout:
            raise TimeoutError
        return True

    monkeypatch.setattr(harness_ops, "craft_recipe_manual", partial)
    assert not crafting.ensure(None, BIN)
    assert len(events) == 1 and not events[0]["success"]
    assert events[0]["consumed"] == {PLANK: 3}
    assert events[0]["produced"] == 6


def test_live_display_choices_and_player_slot_conversion(pack, monkeypatch):
    counts, _, _ = pack
    item = "example:peg"
    row = dict(id=item, type="minecraft:crafting_shaped", width=1, height=2,
               ingredients=[[PLANK, "minecraft:oak_planks"], [PLANK]])
    row["yield"] = 2
    monkeypatch.setattr(inventory, "get_recipes_for", lambda *_: [row])
    monkeypatch.setattr(crafting_grid, "open_player_grid", lambda _: True)

    def place(client, output, cells, repeats, size, *, player):
        assert player and cells == [(PLANK, 1), (PLANK, 3)]
        counts[output] += repeats * size
        return True

    monkeypatch.setattr(crafting_grid, "craft_recipe", place)
    assert crafting.check(None, item)["can_craft"]
    assert crafting.ensure(None, item, 3)
    assert counts[item] == 4


@pytest.mark.parametrize("error", [{"status": "error"}, {"success": False}])
def test_reject_nested_failure(error):
    response = {"data": {"crafted": True, **error}}
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *a, **kw: response))
    with pytest.raises(RuntimeError):
        recipe_bridge.dispatch_craft(client, "craft", {})
