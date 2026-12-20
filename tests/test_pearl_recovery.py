"""Isolated pillar recovery must prove each single-block drop and its stop height."""

import pytest

from baritone_client.common import pearl_recovery as recovery
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired


class World:
    def __init__(self, height=11):
        self.transport = self
        self.ground = 64
        self.y = self.ground + 1 + height
        self.top = self.y - 1
        self._protected_home_anchor = (200, 65, 200)
        self.blocks = {}
        self.calls = []
        self.entities = []
        self.player_changes = {}
        self.frame_changes = {}
        self.ack = True
        self.cancelled = True
        self.drop = 1
        self.after_dig = lambda: None
        self.failure = None

    def block(self, cell):
        if cell in self.blocks:
            return self.blocks[cell]
        x, y, z = cell
        if y < self.ground:
            return "minecraft:stone"
        if y == self.ground:
            return "minecraft:dirt" if x == z == 0 else "minecraft:grass_block"
        if x == z == 0 and y <= self.top:
            return "minecraft:dirt"
        return "minecraft:air"

    def player(self):
        data = dict(
            block_position=dict(x=0, y=self.y, z=0), position=dict(x=.5, y=self.y, z=.5),
            velocity=dict(x=0., y=0., z=0.), dimension="minecraft:overworld", game_mode="survival",
            biome="minecraft:plains", is_dead=False, is_on_ground=True, is_pathing=False,
            path_calculating=False, on_fire=False, eyes_in_water=False, health=20., food_level=20,
            screen="none", fall_distance=0.,
        )
        data.update(self.player_changes)
        return data

    def dispatch(self, route, params):
        self.calls.append((route, params))
        if route == "get_combat_snapshot":
            if self.failure:
                raise self.failure
            data = dict(player=self.player(), entities=self.entities, count=len(self.entities),
                        skipped_count=0, tick=len(self.calls), radius=12, snapshot_version=1,
                        )
            data.update(self.frame_changes)
            return data
        if route == "get_view":
            radius = params["radius"]
            voxels = []
            for x in range(-radius, radius + 1):
                for y in range(self.y - radius, self.y + radius + 1):
                    for z in range(-radius, radius + 1):
                        block = self.block((x, y, z))
                        if block not in recovery.AIR:
                            voxels.append(dict(x=x, y=y, z=z, id=block,
                                               loaded=block != "minecraft:void_air"))
            return {"voxels": voxels}
        if route == "get_block":
            cell = tuple(params[k] for k in "xyz")
            block = self.block(cell)
            return {"id": block, "loaded": block != "minecraft:void_air", "state": {}}
        if route == "dig_block":
            target = tuple(params[k] for k in "xyz")
            assert target == (0, self.y - 1, 0)
            assert self.block(target) in recovery.PILLAR
            assert self.block((0, self.y - 2, 0)) in recovery.PILLAR | recovery.GROUND
            assert params["max_ticks"] == 60
            self.blocks[target] = "minecraft:air"
            self.y -= self.drop
            self.after_dig()
            return dict(started=self.ack, **dict(zip("xyz", target)))
        if route == "cancel":
            return {"cancelled": self.cancelled}
        pytest.fail(f"unexpected command {route}")

    @property
    def digs(self):
        return [params for route, params in self.calls if route == "dig_block"]


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(recovery.time, "sleep", lambda _: None)
    monkeypatch.setattr(recovery, "emit_diagnostic", lambda *args, **kwargs: None)
    return World()


def test_descends_only_to_adjacent_ground_not_buried_column_bottom(world):
    world.blocks[(1, world.ground + 1, 0)] = "minecraft:short_grass"
    assert recovery.recover(world, stalled=True)
    assert world.y == world.ground + 1 and len(world.digs) == 11
    assert all(p["y"] > world.ground for p in world.digs)
    assert world.block((0, world.ground, 0)) == "minecraft:dirt"
    assert all(route in {"get_block", "get_view", "get_combat_snapshot", "dig_block", "cancel"}
               for route, _ in world.calls)
    assert sum(route == "cancel" for route, _ in world.calls) == 11
    assert sum(route == "get_block" for route, _ in world.calls) < 150


def test_stall_admission_is_explicit(world):
    assert not recovery.recover(world)
    assert not world.calls


@pytest.mark.parametrize("change", [
    {"dimension": "minecraft:the_nether"}, {"game_mode": "creative"}, {"health": 15.},
    {"food_level": 13}, {"on_fire": True}, {"eyes_in_water": True}, {"is_pathing": True},
    {"path_calculating": True}, {"is_on_ground": False}, {"screen": "InventoryMenu"},
    {"position": {"x": .1, "y": 76, "z": .5}}, {"biome": "minecraft:forest"},
])
def test_unsafe_or_unverified_player_never_digs(world, change):
    world.player_changes = change
    assert not recovery.recover(world, stalled=True)
    assert not world.digs


@pytest.mark.parametrize("home", [None, (0, 65, 0), (True, 0, 0), (float("nan"), 0, 0)])
def test_requires_verified_distance_from_home(world, home):
    world._protected_home_anchor = home
    assert not recovery.recover(world, stalled=True)
    assert not world.digs


@pytest.mark.parametrize("cell,block", [
    ((0, 74, 0), "minecraft:stone"), ((1, 73, 0), "minecraft:cobblestone"),
    ((2, 72, 2), "minecraft:oak_planks"), ((1, 70, 0), "minecraft:lava"),
    ((1, 64, 0), "minecraft:void_air"), ((2, 63, 2), "minecraft:air"),
    ((0, 77, 0), "minecraft:stone"), ((0, 65, 0), "minecraft:air"),
])
def test_pillar_must_be_isolated_plain_and_supported(world, cell, block):
    world.blocks[cell] = block
    assert not recovery.recover(world, stalled=True)
    assert not world.digs


def test_players_and_incomplete_combat_frames_prevent_dig(world):
    world.entities = [dict(id=1, type="minecraft:player", distance=3.,
                           position=dict(x=3., y=76., z=0.), velocity=dict(x=0., y=0., z=0.))]
    assert not recovery.recover(world, stalled=True)
    assert not world.digs
    world.entities = []
    world.frame_changes = {"skipped_count": 1}
    assert not recovery.recover(world, stalled=True)
    assert not world.digs


@pytest.mark.parametrize("issue", ["ack", "cancel", "no_drop", "large_drop", "later_support", "later_threat"])
def test_uncertain_step_stops_without_another_dispatch(world, issue):
    if issue == "ack":
        world.ack = False
    if issue == "cancel":
        world.cancelled = False
    if issue == "no_drop":
        world.drop = 0
    if issue == "large_drop":
        world.drop = 2
    if issue == "later_support":
        world.after_dig = lambda: world.blocks.update({(0, world.y - 2, 0): "minecraft:air"})
    if issue == "later_threat":
        world.after_dig = lambda: world.player_changes.update(on_fire=True)
    assert recovery.recover(world, stalled=True) is None
    assert len(world.digs) == 1
    if issue == "cancel":
        assert world._pearl_recovery_pending
        calls = len(world.calls)
        assert recovery.recover(world, stalled=True) is None
        assert len(world.calls) == calls


@pytest.mark.parametrize("interrupt", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_survival_interruptions_propagate_despite_failed_cancel(world, monkeypatch, interrupt):
    original = world.dispatch

    def dispatch(route, params):
        if route == "dig_block":
            raise interrupt("stop")
        if route == "cancel":
            raise TimeoutError("cancel unavailable")
        return original(route, params)

    monkeypatch.setattr(world, "dispatch", dispatch)
    with pytest.raises(interrupt):
        recovery.recover(world, stalled=True)


def test_cobble_requires_verified_tool_before_any_dig(world, monkeypatch):
    from baritone_client.common.tunnel_miner import MineAbort, TunnelMiner

    world.blocks[(0, world.y - 1, 0)] = "minecraft:cobblestone"

    def unavailable(*args, **kwargs):
        raise MineAbort("no durable pickaxe")

    monkeypatch.setattr(TunnelMiner, "equip", unavailable)
    assert not recovery.recover(world, stalled=True)
    assert not world.digs


def test_height_bound_and_already_grounded_are_not_excavation(world):
    for height in (0, recovery.MAX_STEPS + 1):
        other = World(height)
        assert not recovery.recover(other, stalled=True)
        assert not other.digs


def test_maximum_height_gets_final_ground_verification_and_small_ground_variations(world):
    other = World(recovery.MAX_STEPS)
    other.blocks.update({(-1, 64, 1): "minecraft:air", (-1, 63, 1): "minecraft:grass_block",
                         (-2, 65, -2): "minecraft:grass_block"})
    assert recovery.recover(other, stalled=True)
    assert other.y == other.ground + 1 and len(other.digs) == recovery.MAX_STEPS


def test_partial_descent_reports_exact_refusal_and_step_count(world, monkeypatch):
    events = []
    monkeypatch.setattr(recovery, "emit_diagnostic", lambda event, **fields: events.append((event, fields)))
    world.after_dig = lambda: world.blocks.update({(0, world.y - 2, 0): "minecraft:air"})
    assert not recovery.recover(world, stalled=True)
    assert events == [("pearl_recovery", dict(success=None, reason="missing single-step support",
                                             steps=1, position=(0, 75, 0)))]


@pytest.mark.parametrize("fault", [None, "unloaded", "active", "no_exit", "player"])
def test_off_center_walking_surface_is_not_a_pillar(fault, world, monkeypatch):
    other = World(height=0)
    other._protected_home_anchor = (20, 65, 0)
    other.player_changes.update(position=dict(x=.1, y=65, z=.5), biome="minecraft:forest",
                                is_using_item=False, has_gui=False)
    if fault == "unloaded":
        other.blocks[(0, 64, 0)] = "minecraft:void_air"
    if fault == "active":
        other.player_changes.update(is_pathing=True)
    if fault == "no_exit":
        for x, z in recovery.SIDES:
            other.blocks[(x, 64, z)] = "minecraft:air"
    if fault == "player":
        other.entities = [dict(id=2, type="minecraft:player", distance=1.,
                               position=dict(x=1., y=65., z=.5), velocity=dict(x=0., y=0., z=0.))]
    events = []
    monkeypatch.setattr(recovery, "emit_diagnostic", lambda event, **fields: events.append(fields))
    assert recovery.recover(other, stalled=True) is (None if fault else False)
    assert not other.digs
    if not fault:
        assert events[-1]["reason"] == "walking_surface"
