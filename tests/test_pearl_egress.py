"""Offline checks for a stranded hunter below the outer wall."""

import pytest

from baritone_client.common import pearl_egress as egress
from baritone_client.common.tasks import PlayerDeathDetected


HOME = (0, 73, 0)
WALL = (-30, -34, 26, 18, 72)


class Pocket:
    def __init__(self):
        self.transport = self
        self.cell = (-8, 21, -34)
        self.state = dict(health=20, food_level=18, game_mode="survival", dimension="minecraft:overworld",
                          has_gui=False, is_using_item=False, eyes_in_water=False, on_fire=False, is_dead=False, is_pathing=False,
                          is_on_ground=True, path_calculating=False)
        self.settings = {k: ("true" if v == "false" else "false") for k, v in egress.SETTINGS.items()}
        self.settings["maxFallHeightNoWater"] = "3"
        self.original = self.settings.copy()
        self.complete = self.loaded = True
        self.moves = []
        self.blocked = False
        self.rejected = None

    def live(self, cell):
        return dict(self.state, block_position=dict(zip("xyz", cell)))

    def dispatch(self, command, args):
        if command == "get_state":
            return self.live(self.cell)
        if command == "settings":
            if "get" in args:
                return dict(key=args["get"], value=self.settings[args["get"]])
            if self.rejected != args["set"]:
                self.settings[args["set"]] = args["value"]
            return {}
        if command == "find_blocks":
            center = args["center"]
            return dict(center=center, dimension=self.state["dimension"], complete=self.complete,
                        found=[dict(x=center["x"] + dx, y=74, z=center["z"] + dz, block="minecraft:grass_block")
                               for dx in range(-5, 6) for dz in range(-5, 6)])
        if command == "get_block":
            block = "minecraft:grass_block" if args["y"] == 74 else "minecraft:air"
            return dict(loaded=self.loaded, id="minecraft:lava" if self.blocked else block)
        pytest.fail(command)

    def navigate(self, client, *goal, route_guard, timeout, **kwargs):
        self.moves.append(goal)
        assert self.settings == egress.SETTINGS
        assert goal[2] < WALL[1] - 6 and goal[1] in (29, 58, 69, 75) and timeout <= 150
        assert route_guard(self.live(self.cell))
        assert route_guard(self.live(goal))
        assert not route_guard(self.live((-8, 65, -35)))
        assert not route_guard(self.live((-8, 19, -34)))
        assert not route_guard(dict(self.live(goal), eyes_in_water=True))
        assert not route_guard(dict(self.live(goal), dimension="minecraft:the_nether"))
        self.cell = goal
        return True


@pytest.fixture
def world(monkeypatch):
    from baritone_client.common import pearl_ascent
    monkeypatch.setattr(pearl_ascent, "next_leg", lambda c, start, anchor, bounds, goal: (goal[0], 69, goal[2]))
    w = Pocket()
    monkeypatch.setattr(egress.navigation, "recovery_goto", w.navigate)
    monkeypatch.setattr(egress, "emit_diagnostic", lambda *a, **kw: None)
    monkeypatch.setattr(egress.time, "sleep", lambda _: None)
    return w


def test_ascent_and_reentry_after_observed_landing(world):
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert world.cell[1] == 29
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert world.cell[1] == 69
    assert egress.recover_to_surface(world, HOME, WALL)
    assert world.settings == world.original
    assert egress.recover_to_surface(world, HOME, WALL)
    assert len(world.moves) == 3


def test_can_resume_partway_outside_wall(world):
    world.cell = (-8, 65, -45)
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert world.cell[1] == 69
    assert egress.recover_to_surface(world, HOME, WALL)


@pytest.mark.parametrize("fault", ["pending", "wall", "partial", "wet", "unloaded", "protected", "settings",
                                    "wrong_dimension", "moving", "starving"])
def test_no_route_without_safe_observations(world, fault):
    if fault == "pending":
        world._pearl_recovery_pending = True
    elif fault == "partial":
        world.complete = False
    elif fault == "wet":
        world.blocked = True
    elif fault == "unloaded":
        world.loaded = False
    elif fault == "protected":
        world.cell = (0, 67, 0)
    elif fault == "settings":
        world.rejected = "allowBreak"
    elif fault == "wrong_dimension":
        world.state["dimension"] = "minecraft:the_nether"
    elif fault == "moving":
        world.state["is_pathing"] = True
    elif fault == "starving":
        world.state["food_level"] = 5
    assert not egress.recover_to_surface(world, HOME, None if fault == "wall" else WALL)
    assert not world.moves and world.settings == world.original


@pytest.mark.parametrize("fault", ["stalled", "unverified", "changed", "death", "moving"])
def test_no_credit_or_mutation_retry_on_uncertain_route(world, monkeypatch, fault):
    def move(client, *goal, **kwargs):
        world.moves.append(goal)
        if fault == "death":
            raise PlayerDeathDetected("dead")
        if fault != "unverified":
            world.cell = goal
        world.blocked = fault == "changed"
        world.state["is_pathing"] = fault == "moving"
        return fault != "stalled"

    monkeypatch.setattr(egress.navigation, "recovery_goto", move)
    if fault == "death":
        with pytest.raises(PlayerDeathDetected):
            egress.recover_to_surface(world, HOME, WALL)
    else:
        assert not egress.recover_to_surface(world, HOME, WALL)
    assert len(world.moves) == 1
    if fault == "moving":
        assert world._home_route_owed
    else:
        assert world.settings == world.original


def test_depart_fence_only_from_depth_and_never_reenter(world):
    world._drowning_hazards = ((-8, 44, -28),)
    allowed = egress._exit_guard(world, world.cell)
    assert allowed(world.cell)
    assert not allowed((-8, 24, -30))
    assert not allowed((-8, 37, -38))
    assert allowed((-8, 28, -47))
    assert not allowed((-8, 28, -43))
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert world.cell[2] < -44
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert world.cell[1] == 69
    assert egress.recover_to_surface(world, HOME, WALL)


def test_interrupted_at_inner_ceiling_can_exit_horizontally(world):
    world.cell = (-8, 58, -34)
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert world.cell[1] == 58 and world.cell[2] < -40
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert world.cell[1] == 69
    assert egress.recover_to_surface(world, HOME, WALL)


@pytest.mark.parametrize("key", ["has_gui", "is_using_item"])
def test_no_excavation_during_interaction(world, key):
    world.state[key] = True
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert not world.moves


@pytest.mark.parametrize("height,block,expected", [
    (6, "oak_leaves", True), (2, "oak_leaves", False),
    (7, "stone", False), (6, "water", False), (4, "oak_log", False),
])
def test_canopy_requires_clear_standing_space(world, monkeypatch, height, block, expected):
    original = egress.pearl_recovery._block

    def read(client, pos):
        if pos[1] == 75 + height:
            return "minecraft:" + block
        return original(client, pos)

    monkeypatch.setattr(egress.pearl_recovery, "_block", read)
    assert egress._stand(world, (-8, 75, -48)) is expected


def test_climbing_rejects_descent_and_sideways_detour(world, monkeypatch):
    world.cell = (-8, 44, -48)

    def navigate(client, *goal, route_guard, **kwargs):
        assert route_guard(world.live(world.cell))
        assert not route_guard(world.live((-8, 43, -48)))
        assert not route_guard(world.live((-12, 45, -48)))
        return False

    monkeypatch.setattr(egress.navigation, "recovery_goto", navigate)
    assert not egress.recover_to_surface(world, HOME, WALL)


def test_level_side_leg_is_walked_under_the_climb_guard(world, monkeypatch):
    from baritone_client.common import pearl_ascent
    world.cell = (-8, 44, -48)
    side = (-8, 44, -51)
    monkeypatch.setattr(pearl_ascent, "next_leg", lambda *a: side)
    seen = []

    def navigate(client, *goal, route_guard, **kwargs):
        seen.append(goal)
        assert route_guard(world.live(world.cell)) and route_guard(world.live(side))
        assert not route_guard(world.live((-8, 43, -50)))
        assert not route_guard(world.live((-8, 44, -55)))
        world.cell = goal
        return True

    monkeypatch.setattr(egress.navigation, "recovery_goto", navigate)
    assert not egress.recover_to_surface(world, HOME, WALL)
    assert seen == [side] and world.cell == side
