"""Surface staging must prove a two-way staircase before crossing the base."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from baritone_client.common import mine_approach as approach
from baritone_client.common.tasks import PlayerDeathDetected

HOME = (18, 70, 0)
STEP = (0, 64, 0)
RIM = (6, 70, 0)


@pytest.fixture
def walk(monkeypatch):
    client = SimpleNamespace(position=HOME, moves=[], guarded=False)
    client.blocks = {(x, 63+x, 0): "minecraft:polished_andesite" for x in range(7)}

    @contextmanager
    def guard(c):
        c.guarded = True
        try:
            yield
        finally:
            c.guarded = False

    def goto(c, x, y, z, **kwargs):
        assert c.guarded
        c.moves.append((x, y, z))
        check = kwargs["route_guard"]
        def accepted(p):
            return check({"block_position": dict(zip("xyz", p))})
        assert accepted(c.position) and accepted((x, y, z))
        assert not accepted((10, 64, 5))
        c.position = (x, y, z)
        return True

    monkeypatch.setattr(approach.pearl_shelter, "movement_guard", guard)
    monkeypatch.setattr(approach.pearl_shelter, "_view", lambda c, radius: c.blocks)
    monkeypatch.setattr(approach.pearl_shelter, "_block", lambda c, p: c.blocks.get(p, "minecraft:air"))
    monkeypatch.setattr(approach, "_here", lambda c: c.position)
    monkeypatch.setattr(approach.navigation, "goto", goto)
    return client


def test_surface_then_stairs_and_retrace(walk):
    assert approach.approach(walk, HOME, STEP, 90)
    assert walk.moves == [RIM, STEP]
    assert approach.ascend_to_rim(walk, HOME, STEP)
    assert walk.moves[-1] == RIM and not walk.guarded


@pytest.mark.parametrize("cell,block", [
    ((2, 65, 0), "minecraft:air"),
    ((2, 65, 0), "minecraft:lava"),
    ((2, 68, 0), "minecraft:stone"),
    ((6, 70, 0), "minecraft:oak_fence"),
])
def test_missing_or_blocked_stairs_never_launch_direct_descent(walk, cell, block):
    walk.blocks[cell] = block
    assert not approach.approach(walk, HOME, STEP, 90)
    assert not walk.moves and not walk.guarded


def test_lost_step_after_surface_arrival_stops_before_descent(walk, monkeypatch):
    monkeypatch.setattr(approach.pearl_shelter, "_block", lambda c, p: "minecraft:air"
                        if p == (2, 65, 0) else c.blocks.get(p, "minecraft:air"))
    assert not approach.approach(walk, HOME, STEP, 90)
    assert walk.moves == [RIM]


def test_no_retry_after_survival_abort(walk, monkeypatch):
    walk._last_navigation_survival_abort = True
    assert not approach.approach(walk, HOME, STEP, 90)
    assert walk.moves == [RIM]
    def die(*args, **kw):
        raise PlayerDeathDetected("test")
    monkeypatch.setattr(approach.navigation, "goto", die)
    with pytest.raises(PlayerDeathDetected):
        approach.approach(walk, HOME, STEP, 90)
    assert not walk.guarded


def test_approach_outside_view_advances_on_confirmed_level_ground(walk):
    walk.position = (30, 70, 0)
    walk.blocks[(19, 69, 0)] = "minecraft:stone"
    assert approach.approach(walk, HOME, STEP, 90)
    assert walk.moves == [(19, 70, 0), RIM, STEP]


def test_resume_midway_after_defense(walk, monkeypatch):
    from baritone_client.common import defence_walks

    walk.position = (2, 66, 0)
    assert approach.approach(walk, HOME, STEP, 90)
    assert walk.moves == [STEP]
    goto = approach.navigation.goto

    def interrupted(client, *args, **kwargs):
        client.position = (3, 67, 0)
        client._last_navigation_outcome = "defense_abort"
        monkeypatch.setattr(approach.navigation, "goto", goto)
        return False

    monkeypatch.setattr(approach.navigation, "goto", interrupted)
    monkeypatch.setattr(defence_walks, "_settle", lambda *args: True)
    assert approach.ascend_to_rim(walk, HOME, STEP)
    assert walk.moves == [STEP, RIM]


def test_off_stairs_underground_cannot_start_a_surface_walk(walk):
    walk.position = (2, 66, 1)
    assert not approach.ascend_to_rim(walk, HOME, STEP)
    assert not approach.approach(walk, HOME, STEP, 90)
    assert not walk.moves
