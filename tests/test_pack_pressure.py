"""Slot pressure from many small stacks should trigger a safe home tidy."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import pack_upkeep, mining_storage, spent_gear
from baritone_client.automator.resource_manager import ResourceManager
from baritone_client.common import food_workstation
from baritone_client.inventory_evidence import observed_free_slots
from tests.test_pack_upkeep import _signals, _state, HOME


def pack(free):
    return dict(snapshot_valid=True, inventory=[
        dict(slot=i, id="minecraft:stone" if i >= free else "minecraft:air", count=int(i >= free))
        for i in range(36)
    ])


@pytest.mark.parametrize("free", [0, 2, 9, 10, None, True, -1])
def test_offer_uses_verified_space_independently_of_item_limits(free):
    signals = _signals(inventory={"minecraft:carrot": 42}, free_pack_slots=free)
    job = pack_upkeep.select_pack_opportunity(None, _state(), signals, True)
    if type(free) is int and 0 <= free < 10:
        assert job.target_item == "pack_space" and job.score > 185
    else:
        assert job is None


def test_full_is_distinct_from_incomplete_or_cached():
    raw = pack(0)
    assert observed_free_slots(raw) == 0
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: raw))
    resources = ResourceManager(client)
    assert resources.refresh_inventory()["minecraft:stone"] == 36
    assert resources.observed_free_slots == 0
    client.transport.dispatch = None
    assert resources.refresh_inventory()["minecraft:stone"] == 36
    assert resources.observed_free_slots is None
    raw["inventory"].pop()
    assert observed_free_slots(raw) is None


@pytest.mark.parametrize("after,progress", [(2, False), (6, True), (10, True), (None, False)])
def test_unload_only_credits_more_verified_slots(monkeypatch, after, progress):
    monkeypatch.setattr("baritone_client.automator.mining_compaction.compact_home_stacks", lambda *_: 0)
    state = _state()
    inventory = [pack(2)]
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: inventory[0]))
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *_a, **_kw: HOME)
    def bank(*_args):
        inventory[0] = pack(after) if after is not None else {}
        return True
    monkeypatch.setattr(mining_storage, "bank_home_excess", bank)
    monkeypatch.setattr(spent_gear, "bank_spent_gear_at_home", lambda *_: 10)
    ok, _, before, remaining = pack_upkeep.make_pack_space(client, state, now=100)
    assert ok == progress and (remaining < before) == progress
    signals = _signals(inventory={"minecraft:carrot": 42}, free_pack_slots=2)
    assert pack_upkeep.select_pack_opportunity(client, state, signals, True, now=101) is None
    retry = pack_upkeep.select_pack_opportunity(client, state, signals, True, now=161)
    assert (retry is not None) == progress


@pytest.mark.parametrize("change", [dict(food=8), dict(observed=False), dict(nearby_hostiles=1)])
def test_pressure_does_not_override_safety(change):
    signals = _signals(inventory={"minecraft:carrot": 42}, free_pack_slots=1, **change)
    assert pack_upkeep.select_pack_opportunity(None, _state(), signals, True) is None


def test_keep_largest_wood_and_replanting_stacks_while_banking_odd_stacks():
    raw = pack(0)
    for slot, (name, count) in enumerate([
        ("oak_planks", 4), ("spruce_planks", 5), ("oak_planks", 4),
        ("birch_sapling", 1), ("oak_sapling", 16), ("lead", 1),
    ]):
        raw["inventory"][slot].update(id="minecraft:" + name, count=count)
    items = pack_upkeep._room_items(raw)
    assert {"minecraft:lead", "minecraft:birch_sapling", "minecraft:spruce_planks"} <= items
    assert not items.intersection({"minecraft:oak_planks", "minecraft:oak_sapling",
                                   "minecraft:torch", "minecraft:iron_ingot", "minecraft:carrot"})


@pytest.mark.parametrize("planks,coal", [(3, 1), (4, 0), (4, 1)])
def test_pressure_banks_incidental_loot_and_only_surplus_food(monkeypatch, planks, coal):
    raw = pack(2)
    for slot, (name, count) in enumerate([
        ("oak_planks", planks), ("oak_log", 2), ("carrot", 64), ("carrot", 30),
        ("red_mushroom", 1), ("leather", 2), ("bread", 16), ("torch", 8), ("coal" if coal else "air", coal),
    ], start=2):
        raw["inventory"][slot].update(id="minecraft:" + name, count=count)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: raw))
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *_a, **_kw: HOME)

    def bank(_client, _state, _anchor, required, items, retains):
        assert {"minecraft:red_mushroom", "minecraft:leather", "minecraft:carrot"} <= items
        assert ("minecraft:oak_log" in items) == (planks >= 4 and coal > 0)
        assert not {"minecraft:oak_planks", "minecraft:bread", "minecraft:iron_ingot"} & items
        assert retains["minecraft:carrot"] == retains["minecraft:cobblestone"] == 64
        raw.update(pack(required))

    monkeypatch.setattr(mining_storage, "bank_home_excess", bank)
    assert pack_upkeep.make_pack_space(client, _state())[0]
