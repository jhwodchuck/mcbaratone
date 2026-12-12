"""Offline evidence checks for restoring soil and reusing stored seeds."""

from types import SimpleNamespace

import pytest

from baritone_client.common import (
    container_transfer, farm_planting, farming, food_supply, harness_ops, storage_catalog,
    wheat_recovery,
)
from baritone_client.common.tasks import SurvivalRecoveryRequired


def _client(blocks, interact=None):
    def dispatch(route, payload):
        if route == "get_state":
            return {"health": 20, "food_level": 20, "is_dead": False, "is_pathing": False,
                    "is_on_ground": True, "dimension": "minecraft:overworld",
                    "position": {"x": .5, "y": 65, "z": .5}}
        if route == "get_block":
            pos = tuple(payload[k] for k in ("x", "y", "z"))
            value = blocks.get(pos, "minecraft:air")
            return value if isinstance(value, dict) else {"id": value}
        if route == "interact_block" and interact:
            interact()
        return {}
    return SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))


@pytest.mark.parametrize("changes,expected", [
    (["minecraft:dirt", "minecraft:farmland"], True),
    (["minecraft:dirt"], False),
    (["minecraft:stone"], False),
    ([{"status": "error", "id": "minecraft:farmland"}], False),
    ([], False),
])
def test_coarse_dirt_requires_verified_farmland_before_seed(monkeypatch, changes, expected):
    tile = (1, 64, 0)
    blocks = {tile: "minecraft:coarse_dirt"}
    selected, uses = [], []

    def interact():
        if selected[-1] == "minecraft:wheat_seeds":
            assert blocks[tile] == "minecraft:farmland"
            blocks[1, 65, 0] = "minecraft:wheat"
        else:
            uses.append(blocks[tile])
            if changes:
                blocks[tile] = changes.pop(0)

    monkeypatch.setattr(farming, "count_item", lambda *_: 1)
    monkeypatch.setattr(farming, "select_item", lambda _, item, **kw: selected.append(item) or True)
    monkeypatch.setattr(farming.time, "sleep", lambda *_: None)
    assert farming._till_and_plant_tile(_client(blocks, interact), *tile) is expected
    assert ("minecraft:wheat_seeds" in selected) == expected
    assert len(uses) <= 2
    if expected:
        assert uses == ["minecraft:coarse_dirt", "minecraft:dirt"]


def _plot():
    return {(0, 64, 0): {"id": "minecraft:water", "state": {"level": "0"}},
            (1, 63, 0): "minecraft:stone", (1, 64, -1): "minecraft:farmland",
            (1, 64, 1): "minecraft:farmland"}


@pytest.mark.parametrize("pos,block", [
    ((0, 64, 0), {"id": "minecraft:water", "state": {"level": "2"}}),
    ((1, 63, 0), {"status": "error", "id": "minecraft:stone"}),
    ((1, 63, 0), "minecraft:air"), ((1, 63, 0), "minecraft:water"),
    ((1, 64, 1), "minecraft:stone"), ((1, 65, 0), "minecraft:carrots"),
    ((1, 64, 0), "minecraft:chest"),
])
def test_plot_repair_refuses_uncertain_or_occupied_tiles(monkeypatch, pos, block):
    blocks = _plot()
    blocks[pos] = block
    monkeypatch.setattr(farming, "count_item", lambda *_: 1)
    monkeypatch.setattr(harness_ops, "place_block_exact", lambda *a, **kw: pytest.fail("invalid site"))
    farm_planting.repair_plot_gap(_client(blocks), (0, 64, 0), [(1, 64, 0)])


@pytest.mark.parametrize("placed", [False, True])
def test_repair_reads_back_real_soil_and_never_breaks_blocks(monkeypatch, placed):
    blocks, attempts = _plot(), []
    client = _client(blocks)

    def place(_client, x, y, z, item, *, allow_break):
        assert allow_break is False and item == "minecraft:dirt"
        attempts.append((x, y, z))
        if placed:
            blocks[x, y, z] = item
        return True  # A command acknowledgment alone cannot make planting succeed.

    def plant(_client, tiles):
        assert (1, 64, 0) in tiles
        return int(farming._block_id(_client, 1, 64, 0) == "minecraft:dirt")

    monkeypatch.setattr(harness_ops, "place_block_exact", place)
    monkeypatch.setattr(farming, "count_item", lambda *_: 24)
    monkeypatch.setattr(farming, "plant_farm_tiles", plant)
    result = farming.reestablish_wheat_farm(client, 0, 64, 0)
    assert attempts == [(1, 64, 0)]
    assert result == ((0, 64, 0) if placed else None)


def test_seeds_use_one_nearby_managed_chest_and_absolute_target(tmp_path, monkeypatch):
    catalog = storage_catalog.StorageCatalog(tmp_path / "catalog.db", "fixture")
    state = SimpleNamespace(custom_data={"base_location": [0, 65, 0]})
    client = _client({})
    held = {food_supply.SEEDS: 3}
    calls = []
    for x, y, dim in [(1, 65, "overworld"), (2, 65, "overworld"), (4, 65, "overworld"),
                      (0, 55, "overworld"), (0, 65, "the_nether"), (25, 65, "overworld")]:
        catalog.observe_inventory((x, y, 0), [{"id": food_supply.SEEDS, "count": 25, "slot": 0}],
                                  dimension="minecraft:" + dim, purpose="general_storage", capacity_slots=27)
    catalog.register_container((1, 65, 0), dimension="minecraft:overworld", metadata={"player_owned": True})
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_: catalog)
    monkeypatch.setattr(food_supply, "get_inventory", lambda _: held.copy())
    monkeypatch.setattr(farming, "_gather_seeds", lambda *a, **kw: pytest.fail("already stocked"))

    def take(_client, pos, items, *, target_total, allow_recovery_access):
        calls.append(pos)
        assert items == [food_supply.SEEDS] and target_total == 8 and not allow_recovery_access
        held[food_supply.SEEDS] += 5
        return 5

    monkeypatch.setattr(container_transfer, "withdraw_bounded_items", take)
    assert wheat_recovery.stock_home_seeds(client, state, 8)
    assert food_supply._stock_seeds(client, 8) == 0
    assert wheat_recovery.stock_home_seeds(client, state, 8)
    assert calls == [(4, 65, 0)]
    held[food_supply.SEEDS] = 1
    monkeypatch.setattr(container_transfer, "withdraw_bounded_items", lambda *a, **kw: -1)
    assert wheat_recovery.stock_home_seeds(client, state, 8) is False

    def disconnected(*args, **kwargs):
        raise TimeoutError("connection lost")

    monkeypatch.setattr(container_transfer, "withdraw_bounded_items", disconnected)
    assert wheat_recovery.stock_home_seeds(client, state, 8) is False

    def interrupt(*args, **kwargs):
        raise SurvivalRecoveryRequired("stop")

    monkeypatch.setattr(container_transfer, "withdraw_bounded_items", interrupt)
    with pytest.raises(SurvivalRecoveryRequired):
        wheat_recovery.stock_home_seeds(client, state, 8)
