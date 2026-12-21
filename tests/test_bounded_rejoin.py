"""A displacement may never turn into an unrestricted walk through caves."""

import pytest

from baritone_client.common import navigation, tunnel_return
from baritone_client.common.tunnel_miner import MineAbort
from tests.test_tunnel_miner import make_miner, world

GOAL = (0, 70, 0)


@pytest.mark.parametrize("fault", ["drop", "distance", "hole", "water", "shift", "busy", "deadline", "midair"])
def test_no_navigation_without_a_bounded_supported_walk(world, monkeypatch, fault):
    miner = make_miner(world)
    world.state_extra = dict(is_on_ground=True, path_calculating=False)
    start = (0, 70, 5)
    if fault == "drop":
        start = (0, 65, 2)
    if fault == "distance":
        start = (0, 70, 6)
    if fault == "hole":
        world.blocks.pop((0, 69, 3))
    if fault == "water":
        world.blocks[0, 70, 3] = "minecraft:water"
    if fault == "busy":
        world.state_extra["path_calculating"] = True
    if fault == "midair":
        world.state_extra["is_on_ground"] = False
    world.pos = start if fault != "shift" else (0, 70, 4)
    monkeypatch.setattr(navigation, "goto", lambda *_a, **_k: pytest.fail("unsafe goal"))
    with pytest.raises(MineAbort):
        tunnel_return.rejoin_after_defense(miner, start, GOAL, 0 if fault == "deadline" else None)
    assert not world.dug


@pytest.mark.parametrize("displaced", [True, False])
def test_defensive_rejoin_one_cell_at_a_time_without_recursion(world, monkeypatch, displaced):
    world.pos = (0, 70, 5)
    world.state_extra = dict(is_on_ground=True, path_calculating=False)
    miner = make_miner(world)
    calls = []

    def walk(client, *goal, **kw):
        guard = kw["on_defense"]
        assert world.allow_break == "false" and guard.origin == world.pos
        assert guard.target == goal and kw["timeout"] <= 8
        calls.append(goal)
        if displaced:
            world.pos = (1, 70, 4)
            return False
        return world.goto(client, *goal, **kw)

    monkeypatch.setattr(navigation, "goto", walk)
    if displaced:
        with pytest.raises(MineAbort, match="could not rejoin"):
            tunnel_return.rejoin_after_defense(miner, world.pos, GOAL, miner.deadline)
        assert calls == [(0, 70, 4)]
    else:
        tunnel_return.rejoin_after_defense(miner, world.pos, GOAL, miner.deadline)
        assert world.pos == GOAL and calls == [(0, 70, z) for z in range(4, -1, -1)]
    assert not miner._joining and not world.dug and world.allow_break == "true"
