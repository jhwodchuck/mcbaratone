"""Offline checks for safe replenishment of a damaged farm plot."""

import pytest

from baritone_client.automator import farm_plot, farm_soil as soil
from tests.test_wall_debris import AIR, CELL, World, xyz


class Bank(World):
    def __init__(self):
        super().__init__()
        self.live["armor_points"] = 15
        self.blocks = {CELL: soil.GRASS, (6, 69, 1): soil.DIRT, (5, 69, 1): soil.GRASS}
        self.state.custom_data["base_wall"]["ring"] = [-10, -10, 2, 10]

    def dispatch(self, route, params):
        if route == "get_view":
            return {"voxels": [dict(**xyz(p), id=b) for p, b in self.blocks.items()]}
        data = super().dispatch(route, params)
        if route == "get_inventory" and CELL not in self.blocks and self.mode != "lost":
            data["inventory"][0].update(id=soil.DIRT, count=1)
        return data


@pytest.fixture
def bank(monkeypatch):
    world = Bank()
    monkeypatch.setattr(soil.yard, "wall_bounds", lambda _: (-10, -10, 2, 10, 70))
    monkeypatch.setattr(soil.time, "sleep", lambda _: None)
    monkeypatch.setattr(soil, "emit_diagnostic", lambda *a, **kw: world.events.append(kw))
    return world


def test_trim_one_natural_lip_and_verify_pickup(bank):
    assert soil.gather(bank, bank.state, 1) == 1
    assert bank.calls.count("dig_block") == bank.calls.count("cancel") == 1
    assert bank.blocks[(5, 69, 1)] == soil.GRASS
    assert bank.events[-1]["gathered"] == 1


@pytest.mark.parametrize("change", ["ring", "reserved", "night", "armor", "threat", "unknown",
                                    "roof", "fluid", "below", "side", "floor", "unloaded"])
def test_no_damage_to_base_structures_or_unsafe_cells(bank, change):
    if change == "ring":
        bank.state.custom_data["base_wall"]["ring"][2] = 7
    elif change == "reserved":
        bank.state.custom_data["structures"]["farm_plot"] = {"origin": CELL}
    elif change == "night":
        bank.live["world_time"] = 13500
    elif change == "armor":
        bank.live["armor_points"] = 1
    elif change == "threat":
        bank.frame["skipped_count"] = 1
    elif change == "unknown":
        bank.state.custom_data.pop("base_wall")
    elif change == "roof":
        bank.blocks[6, 71, 1] = "minecraft:torch"
    elif change == "fluid":
        bank.blocks[6, 70, 0] = "minecraft:water"
    elif change == "below":
        bank.blocks[6, 69, 1] = AIR
    elif change == "side":
        bank.blocks[6, 70, 2] = "minecraft:chest"
    elif change == "floor":
        bank.blocks[5, 69, 1] = AIR
    else:
        bank.mode = change
    assert soil.gather(bank, bank.state, 4) == 0
    assert "dig_block" not in bank.calls


@pytest.mark.parametrize("mode", ["lost", "timeout", "stop_failed", "unchanged"])
def test_unconfirmed_soil_is_never_retried_or_credited(bank, mode):
    bank.mode = mode
    assert soil.gather(bank, bank.state, 4) == 0
    assert bank.calls.count("dig_block") == bank.calls.count("cancel") == 1


def test_failed_repair_returns_home_and_checks_stock_before_another_trip(bank, monkeypatch):
    record = bank.state.custom_data["farm_plot"] = {"origin": [2, 69, 0], "built": 12}
    bank.state.custom_data["base_location"] = [35, 70, 1]
    bank.live["armor_points"] = 1
    walks, attempts = [], []

    def run(*args, **kwargs):
        attempts.append(1)
        return False, "farm plot stopped: no dirt to place", 12, 12

    monkeypatch.setattr(farm_plot.blueprint, "run", run)
    monkeypatch.setattr(farm_plot.blueprint, "stock", lambda *_: 0)
    monkeypatch.setattr(soil.yard, "walk", lambda _, target, **kw: walks.append(target))
    assert not farm_plot.run_farm_plot(bank, bank.state, now=10)[0]
    assert record["needs_soil"] and walks == [(35, 70, 1)]
    assert not farm_plot.run_farm_plot(bank, bank.state, now=400)[0]
    assert attempts == [1] and record["next_check"] == 700


def test_existing_damaged_farm_waits_for_armor_before_first_revisit(bank, monkeypatch):
    bank.state.custom_data.update(pearl_gear_resupply=True, farm_plot={
        "origin": [2, 69, 0], "built": 12, "finished": False, "planted_at": 5})
    bank.live["armor_points"] = 1
    monkeypatch.setattr(farm_plot.blueprint, "run", lambda *_: pytest.fail("unsafe visit"))
    assert farm_plot.run_farm_plot(bank, bank.state, now=10) == (
        False, "farm repair waiting for armor and daylight", 12, 12)
