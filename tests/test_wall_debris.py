"""Offline ownership, removal and interruption tests for yard cleanup."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import wall_debris as yard

HERE = (5, 70, 1)
CELL = (6, 70, 1)
KEEP = (0, 70, 0)
BOUNDS = (-10, -10, 10, 10, 70)
STONE = "minecraft:stone"
AIR = "minecraft:air"


def xyz(p):
    return dict(zip("xyz", p))


class World:
    def __init__(self):
        self.transport = self
        self.row = dict(**xyz(CELL), block=yard.TABLE, dimension="minecraft:overworld")
        self.state = SimpleNamespace(custom_data={
            "temporary_workstations": [self.row],
            "base_wall": {"ring": list(BOUNDS[:4])},
            "structures": {"starter_house": {"crafting_table": KEEP}},
        })
        self.live = dict(block_position=xyz(HERE), position=xyz((5.5, 70, 1.5)),
                         world_time=1000, is_thundering=False, health=20, is_dead=False,
                         screen="none", has_gui=False, is_using_item=False,
                         is_on_ground=True, is_pathing=False, path_calculating=False,
                         on_fire=False, eyes_in_water=False, game_mode="survival",
                         dimension="minecraft:overworld", food_level=18, fall_distance=0,
                         velocity=xyz((0, 0, 0)))
        self.frame = dict(player=self.live, radius=12, snapshot_version=1, tick=2,
                          entities=[], count=0, skipped_count=0)
        self.blocks = {KEEP: yard.TABLE, CELL: yard.TABLE, (5, 69, 1): STONE, (6, 69, 1): STONE}
        self.calls = []
        self.mode = "ok"
        self.events = []

    def dispatch(self, route, params):
        self.calls.append(route)
        if route == "get_state":
            return self.live
        if route == "get_combat_snapshot":
            return self.frame
        if route == "get_inventory":
            return dict(snapshot_valid=True, inventory=[
                dict(slot=i, id=AIR, count=0) for i in range(36)])
        if route == "get_block":
            p = tuple(params[k] for k in "xyz")
            return dict(loaded=self.mode != "unloaded", id=self.blocks.get(p, AIR))
        if route == "dig_block":
            assert all(params[k] == v for k, v in xyz(CELL).items())
            if self.mode == "timeout":
                raise TimeoutError
            if self.mode != "unchanged":
                self.blocks.pop(CELL)
            return dict(started=True, **xyz(CELL if self.mode != "wrong" else KEEP))
        if route == "cancel":
            return dict(cancelled=self.mode != "stop_failed")
        raise AssertionError(route)


@pytest.fixture
def world(monkeypatch):
    world = World()
    monkeypatch.setattr(yard, "wall_bounds", lambda _: BOUNDS)
    monkeypatch.setattr(yard, "emit_diagnostic", lambda event, **kw: world.events.append((event, kw)))
    monkeypatch.setattr(yard.time, "sleep", lambda _: None)
    return world


@pytest.mark.parametrize("source", ["live", "frame"])
@pytest.mark.parametrize("change", [dict(screen="ContainerScreen"), dict(has_gui=True),
                                     dict(is_using_item=True), dict(is_using_item=None)])
def test_idle_controls_required_for_debris(world, source, change):
    world.frame["player"] = dict(world.live)
    (world.live if source == "live" else world.frame["player"]).update(change)
    assert yard.clear(world, world.state) == (0, yard.STOP)
    assert "dig_block" not in world.calls
    assert world.state.custom_data["temporary_workstations"] == [world.row]


@pytest.mark.parametrize("key,block", [("temporary_workstations", yard.TABLE),
                                       ("wall_debris_allowlist", "minecraft:dirt")])
def test_removes_only_verified_target(world, key, block):
    world.row["block"] = world.blocks[CELL] = block
    world.state.custom_data[key] = world.state.custom_data.pop("temporary_workstations")
    assert yard.clear(world, world.state) == (1, "removed")
    assert world.state.custom_data[key] == []
    assert world.blocks[KEEP] == yard.TABLE
    assert world.calls.count("dig_block") == world.calls.count("cancel") == 1
    assert world.events[-1][1]["removed"] == 1


@pytest.mark.parametrize("mode", ["no_owner", "active", "last_table", "underfoot", "night", "thunder",
                                  "wrong_world", "other_block", "unloaded", "missing_entities", "busy",
                                  "out_of_bounds", "supported", "wet", "floating", "near_machine"])
def test_refuses_unverified_or_protected_work(world, mode):
    world.mode = mode
    if mode == "no_owner":
        world.state.custom_data.clear()
    elif mode == "active":
        world.state.custom_data["crafting_table"] = CELL
    elif mode == "last_table":
        world.blocks.pop(KEEP)
    elif mode == "underfoot":
        world.live["block_position"] = xyz((6, 71, 1))
    elif mode == "night":
        world.live["world_time"] = 13000
    elif mode == "thunder":
        world.live["is_thundering"] = True
    elif mode == "wrong_world":
        world.row["dimension"] = "minecraft:the_nether"
    elif mode == "other_block":
        world.row["block"] = world.blocks[CELL] = "minecraft:furnace"
    elif mode == "missing_entities":
        world.frame["skipped_count"] = 1
    elif mode == "busy":
        world.live["is_pathing"] = True
    elif mode == "out_of_bounds":
        world.row["x"] = 10
    elif mode == "supported":
        world.blocks[6, 71, 1] = "minecraft:torch"
    elif mode == "wet":
        world.blocks[7, 70, 1] = "minecraft:water"
    elif mode == "floating":
        world.blocks.pop((6, 69, 1))
    elif mode == "near_machine":
        world.state.custom_data["crafter_machine"] = {"origin": list(CELL)}
    assert yard.clear(world, world.state)[0] == 0
    assert "dig_block" not in world.calls


@pytest.mark.parametrize("mode", ["wrong", "stop_failed", "unchanged", "timeout"])
def test_unverified_removal_aborts_without_replay(world, mode):
    world.mode = mode
    assert yard.clear(world, world.state) == (0, yard.STOP)
    assert world.calls.count("dig_block") == world.calls.count("cancel") == 1
    assert world.state.custom_data["temporary_workstations"] == []
    world.blocks[CELL] = yard.TABLE
    assert yard.clear(world, world.state)[0] == 0
    assert world.calls.count("dig_block") == 1


def test_walk_restores_movement_after_navigation_failure(monkeypatch, world):
    world._protected_home_anchor = KEEP
    settings = {"allowBreak": "true", "allowPlace": "true"}
    monkeypatch.setattr(yard.home_surface, "_read_route_setting", lambda _, key: settings[key])
    write = lambda _, key, value: settings.update({key: value})
    monkeypatch.setattr(yard.home_surface, "_write_route_setting", write)
    monkeypatch.setattr(yard.home_surface, "_write_owed", write)

    def fail(*args, **kwargs):
        assert set(settings.values()) == {"false"}
        return False

    monkeypatch.setattr(yard.navigation, "goto", fail)
    assert not yard.walk(world, HERE)
    assert set(settings.values()) == {"true"}


def test_missing_target_cannot_authorize_a_future_replacement(world):
    world.blocks.pop(CELL)
    assert yard.clear(world, world.state)[0] == 0
    world.blocks[CELL] = yard.TABLE
    assert yard.clear(world, world.state)[0] == 0
    assert "dig_block" not in world.calls


def test_cancel_failure_cannot_hide_death(world, monkeypatch):
    original = world.dispatch

    def interrupted(route, params):
        if route == "dig_block":
            raise yard.INTERRUPTS[0]("death")
        if route == "cancel":
            raise TimeoutError
        return original(route, params)

    monkeypatch.setattr(world, "dispatch", interrupted)
    with pytest.raises(yard.INTERRUPTS[0], match="death"):
        yard.clear(world, world.state)
    assert not world.state.custom_data["temporary_workstations"]


def test_rotates_past_obstructed_targets(world):
    for x in range(-9, -3):
        row = dict(world.row, x=x)
        world.state.custom_data["temporary_workstations"].append(row)
        world.blocks[x, 70, 1] = yard.TABLE
    assert yard.clear(world, world.state) == (0, "no_candidate")
    assert yard.clear(world, world.state) == (1, "removed")


def test_approach_can_check_safety_outside_ring_without_authorizing_cleanup(world):
    assert yard.safe_stand(world, None) == HERE
    with pytest.raises(ValueError):
        yard.safe_stand(world, (1, 1, 4, 4, 70))
    world.live["health"] = 12
    with pytest.raises(ValueError):
        yard.safe_stand(world, None)
