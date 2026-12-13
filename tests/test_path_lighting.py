"""Offline checks for traffic-driven lighting. No client or server is started."""

import json
import time
from types import SimpleNamespace

import pytest

from baritone_client.automator import systems
from baritone_client.common import navigation
from baritone_client.common import path_lighting as light
from baritone_client.common import path_traffic as traffic
from baritone_client.common.tunnel_miner import TunnelMiner

SITE = (-3, 20, 0)
HERE = (-2, 20, 0)
AWAY = (2, 20, 0)
FLOOR = (-3, 19, 0)
STONE = "minecraft:stone"
AIR = "minecraft:air"


def xyz(pos):
    return dict(zip("xyz", pos))


def live(pos=HERE, **fields):
    x, y, z = pos
    return dict({"block_position": xyz(pos), "position": xyz((x + .5, y, z + .5)),
                 "health": 20, "is_dead": False, "is_on_ground": True, "is_pathing": False,
                 "on_fire": False, "eyes_in_water": False, "game_mode": "survival",
                 "dimension": "minecraft:overworld", "food_level": 18, "fall_distance": 0,
                 "velocity": xyz((0, 0, 0))}, **fields)


class World:
    def __init__(self):
        self.state = SimpleNamespace(custom_data={})
        self.transport = self
        self._path_traffic = traffic.PathTraffic(self.state)
        self.calls = []
        self.blocks = {FLOOR: STONE, (-2, 19, 0): STONE}
        self.current = live()
        self.frame = dict(player=live(), snapshot_version=1, tick=2, entities=[], count=0, skipped_count=0)
        self.appear = True
        self.torches = 10
        self.events = []
        self.menu = "InventoryMenu"

    def walk(self, *points):
        for point in points:
            traffic.observe_walk(self, live(point))

    def dispatch(self, route, params, **kwargs):
        self.calls.append(route)
        if route == "get_state":
            return self.current
        if route == "get_combat_snapshot":
            return self.frame
        if route == "get_view":
            return {"voxels": [dict(xyz(p), id=b) for p, b in self.blocks.items()]}
        if route == "get_screen":
            return {"type": self.menu}
        if route == "get_inventory":
            return {"selected_slot": 2, "inventory": [
                {"slot": 2, "count": self.torches, "id": light.TORCH}]}
        if route == "select_slot":
            assert params["slot"] == 2
            return {}
        pos = tuple(params[k] for k in "xyz")
        if route == "get_block":
            return {"id": self.blocks.get(pos, AIR)}
        if route == "place_block":
            assert params["block"] == light.TORCH and pos == SITE and pos not in self.blocks
            if self.appear:
                self.blocks[pos] = light.TORCH
            return {"success": True, "placed": True}
        raise AssertionError(route)


@pytest.fixture
def world(monkeypatch):
    monkeypatch.delenv("MC_PATH_LIGHT_VISITS", raising=False)
    w = World()
    monkeypatch.setattr(light.observability, "emit_event",
                        lambda name, **fields: w.events.append((name, fields)))
    return w


@pytest.fixture
def busy(world):
    world.walk(SITE, AWAY, SITE, AWAY, SITE, HERE)
    return world


def test_only_distinct_returns_count_including_after_checkpoint(world):
    world.walk(SITE, SITE, HERE, SITE, HERE, SITE)
    assert world._path_traffic.cells[SITE][0] == 1
    world.walk(AWAY, SITE, HERE)
    assert light.check_path_light(world) is None
    assert world.calls == []
    saved = json.loads(json.dumps(world.state.custom_data))
    world._path_traffic = traffic.PathTraffic(SimpleNamespace(custom_data=saved))
    world.walk(HERE, SITE)
    assert world._path_traffic.cells[SITE][0] == 2
    world.walk(AWAY, SITE, HERE)
    assert world.events == [("path_light_due", {"position": pos, "visits": 3})
                            for pos in (SITE, HERE)]
    assert light.check_path_light(world) == "placed"
    assert world.blocks[SITE] == light.TORCH
    assert world._path_traffic.cells[HERE][1] > time.time()
    assert world.events[-1][1]["outcome"] == "placed"
    assert world.calls.count("place_block") == 1
    assert not set(world.calls) & {"goto", "cancel", "break_block"}


@pytest.mark.parametrize("value, expected", [("5", 5), ("-2", 3), ("abc", 3), ("0", 3)])
def test_threshold_is_configurable(monkeypatch, value, expected):
    monkeypatch.setenv("MC_PATH_LIGHT_VISITS", value)
    w = World()
    assert w._path_traffic.threshold == expected


def test_bounded_checkpoint_rejects_corrupt_values(world, monkeypatch):
    monkeypatch.setattr(traffic, "MAX_CELLS", 4)
    world.state.custom_data[traffic.KEY] = {"cells": [[0, 1, 2, True, 0], None, [False, 4, 3, 9, 0]]}
    world._path_traffic = traffic.PathTraffic(world.state)
    assert not world._path_traffic.cells
    for x in range(10):
        world.walk((x, 1, -5))
    assert len(world.state.custom_data[traffic.KEY]["cells"]) == 4
    assert (0, 1, -5) not in world._path_traffic.cells


@pytest.mark.parametrize("fields", [
    {"dimension": "minecraft:the_nether"}, {"is_dead": True}, {"game_mode": "creative"},
    {"is_on_ground": False}, {"block_position": xyz((True, 20, 0))},
    {"health": float("nan")}, {"success": False}, {"block_position": {}},
])
def test_bad_observations_do_not_create_passages(world, fields):
    traffic.observe_walk(world, live(**fields))
    assert not world.state.custom_data


def test_navigation_polls_count_only_real_positions(world):
    window = navigation._VerifiedStateWindow(live())
    for pos in (SITE, SITE, HERE, AWAY, SITE):
        world.current = live(pos)
        window.read(world)
    assert world._path_traffic.cells[SITE][0] == 2
    assert len(world._path_traffic.cells) == 3
    assert world.calls == ["get_state"] * 5


def test_tracker_lifetime_matches_resumed_controller(world, monkeypatch):
    monkeypatch.setattr(systems.BackgroundSystem, "start", lambda self: None)
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    system = systems.SafetySystem(world, None, state_manager=world.state)
    world.walk(SITE)
    system.start()
    assert world._path_traffic.cells[SITE][0] == 1
    system.stop()
    assert world._path_traffic is None


@pytest.mark.parametrize("level,expected", [
    (0, "placed"), (1, "covered"), (15, "covered"),
    (True, "unverified_ValueError"), (-1, "unverified_ValueError"), (16, "unverified_ValueError"),
])
def test_direct_light_at_feet_overrides_proxy(busy, monkeypatch, level, expected):
    if level == 0:
        busy.blocks[(-6, 20, 0)] = light.TORCH
    original = busy.dispatch

    def measured(route, params):
        row = original(route, params)
        if route == "get_block" and params == xyz(SITE):
            row["block_light"] = 14 if row["id"] == light.TORCH else level
        return row

    monkeypatch.setattr(busy, "dispatch", measured)
    assert light.check_path_light(busy) == expected
    assert ("place_block" in busy.calls) is (expected == "placed")


def test_voxel_light_available_on_occupied_floor_cell(busy, monkeypatch):
    busy.blocks[SITE] = "minecraft:short_grass"
    original = busy.dispatch

    def measured(route, params):
        row = original(route, params)
        if route == "get_view":
            for voxel in row["voxels"]:
                voxel["block_light"] = 8
        return row

    monkeypatch.setattr(busy, "dispatch", measured)
    assert light.check_path_light(busy) == "covered"
    assert busy.events[-1][1]["block_light"] == 8
    assert busy.events[-1][1]["coverage"] == "measured"


def test_lit_path_rechecked_after_torch_loss(busy, monkeypatch):
    now = time.time()
    monkeypatch.setattr(light.time, "time", lambda: now)
    busy.blocks[(-6, 20, 0)] = "minecraft:wall_torch"
    assert light.check_path_light(busy) == "covered"
    del busy.blocks[(-6, 20, 0)]
    now += 120
    assert light.check_path_light(busy) is None
    now += traffic.RECHECK_SECONDS
    assert light.check_path_light(busy) == "placed"


def test_light_cannot_pass_through_solid_wall_or_floor(busy):
    busy.blocks[(-3, 18, 0)] = light.TORCH
    for x in range(-8, 4):
        for z in range(-5, 6):
            busy.blocks[(x, 19, z)] = STONE
    assert light.check_path_light(busy) == "placed"


def test_positive_ack_does_not_prove_placement(busy):
    busy.appear = False
    assert light.check_path_light(busy) == "unverified"
    assert busy.events[-1][1]["outcome"] == "unverified"
    assert light.check_path_light(busy) is None
    assert busy.calls.count("place_block") == 1


@pytest.mark.parametrize("pos, block", [(SITE, "minecraft:chest"), (FLOOR, "minecraft:farmland"),
                                        (FLOOR, "minecraft:water"), ((-3, 21, 0), STONE)])
def test_protect_occupied_or_unsupported_sites(busy, pos, block):
    busy.blocks[pos] = block
    assert light.check_path_light(busy) == "unsuitable"
    assert "select_slot" not in busy.calls


@pytest.mark.parametrize("fields", [{"is_pathing": True}, {"on_fire": True}, {"health": 12},
                                    {"food_level": 3}, {"is_on_ground": False},
                                    {"eyes_in_water": True}, {"block_position": xyz(AWAY)}])
def test_waits_for_a_safe_stop(busy, fields):
    busy.current.update(fields)
    assert light.check_path_light(busy) == "unsafe"
    assert "place_block" not in busy.calls


def test_does_not_interfere_with_open_container(busy):
    busy.menu = "ChestMenu"
    assert light.check_path_light(busy) == "busy"
    assert "select_slot" not in busy.calls


def test_missing_or_hostile_entity_evidence_defers(busy):
    busy.frame["skipped_count"] = 1
    assert light.check_path_light(busy) == "unsafe"
    busy.frame.update(skipped_count=0, count=1, entities=[dict(
        id=4, type="minecraft:zombie", position=xyz(SITE), distance=1, velocity=xyz((0, 0, 0)),
    )])
    assert not light._safe_stop(busy, HERE)


def test_failed_read_and_survival_interrupt_are_distinct(busy, monkeypatch):
    monkeypatch.setattr(light, "_view", lambda *args: {}["missing"])
    assert light.check_path_light(busy) == "unverified_KeyError"
    assert "place_block" not in busy.calls
    busy.walk(AWAY, SITE, HERE)
    busy._path_traffic.next_scan = 0
    busy._path_traffic.cells[SITE] = (4, 0)

    def interrupted(*args):
        raise light.SurvivalRecoveryRequired()

    monkeypatch.setattr(light, "_view", interrupted)
    with pytest.raises(light.SurvivalRecoveryRequired):
        light.check_path_light(busy)


def test_descending_checks_the_previous_step_but_never_delays_retreat(busy):
    miner = TunnelMiner(busy, surface_y=70, deadline=time.monotonic() + 100)
    miner._record_passage(live(), returning=True)
    assert busy.calls == []
    miner._record_passage(live(), returning=False)
    assert busy.blocks[SITE] == light.TORCH
    assert miner.stats.torches == 1
    assert miner.stats.path_light_checks == {"placed": 1}


def test_mining_reserve_is_preserved(busy):
    busy.state.custom_data["base_lighting"] = {"next_check": time.time() + 1700}
    busy.torches = 4
    miner = TunnelMiner(busy, surface_y=70, deadline=time.monotonic() + 100)
    miner._record_passage(live(), returning=False)
    assert busy.events[-1][1]["outcome"] == "reserve"
    assert "place_block" not in busy.calls
    assert miner.stats.torches == 0
    assert miner.stats.path_light_checks == {"reserve": 1}
    assert busy.state.custom_data["path_torch_refill"] is True
    assert busy.state.custom_data["base_lighting"]["next_check"] <= time.time() + 300


def test_outbound_pass_can_light_first_visit_to_unlit_stair(world):
    world.walk(SITE, HERE)
    assert light.check_path_light(world) is None
    miner = TunnelMiner(world, surface_y=70, deadline=time.monotonic() + 100)
    miner._record_passage(live(), returning=False)
    assert world.blocks[SITE] == light.TORCH
    assert world.events[-1][1]["visits"] == 1
    assert not set(world.calls) & {"goto", "cancel", "break_block"}


def test_entrance_lit_during_safe_stop_even_before_threshold(world):
    world.state.custom_data["iron_stockpile"] = {"entrance": list(SITE)}
    world.walk(SITE, HERE)
    assert light.check_path_light(world) == "placed"


def test_verifies_site_again_after_selecting_torch(busy, monkeypatch):
    def changed(*args, **kwargs):
        busy.blocks[SITE] = "minecraft:chest"
        return True

    monkeypatch.setattr(light.inventory, "select_item", changed)
    assert light.check_path_light(busy) == "changed"
    assert "place_block" not in busy.calls


def test_untrusted_view_must_not_trigger_a_placement(busy, monkeypatch):
    original = busy.dispatch

    def partial(route, params):
        if route == "get_view":
            return {"success": False, "data": original(route, params)}
        return original(route, params)

    monkeypatch.setattr(busy, "dispatch", partial)
    assert light.check_path_light(busy) == "unverified_ValueError"
    assert "place_block" not in busy.calls
