"""A grounded partial stair overrun never counts as a verified arrival."""

import pytest

from baritone_client.common import navigation, tunnel_miner, tunnel_waypoint
from tests.test_tunnel_miner import _open_spine, make_miner, world

STAIRS = [(0, 70, 0), (-1, 69, 0), (-2, 68, 0), (-2, 68, 1)]


def lip():
    return dict(
        position=dict(x=-1.12, y=69.0, z=0.49), velocity=dict(x=0, y=-0.0784, z=0),
        is_on_ground=True, fall_distance=0, path_calculating=False, on_fire=False, eyes_in_water=False,
    )


def simulate(world, monkeypatch, *, recentered=False, returning=False, refuse=False):
    _open_spine(world, STAIRS)
    calls, events, visits = [], [], []
    spine = STAIRS[::-1] if returning else STAIRS
    miner = make_miner(world, spine=spine)
    monkeypatch.setattr(miner, "_record_passage", lambda live, _: visits.append(live["cell"]))
    monkeypatch.setattr(tunnel_waypoint.observability, "emit_diagnostic",
                        lambda kind, **fields: events.append((kind, fields)))

    def walk(client, *target, **kwargs):
        assert world.allow_break == "false"
        calls.append((target, kwargs["on_defense"]))
        if target == STAIRS[1] and (len(calls) == 1 or not recentered):
            world.pos = (-2, 69, 0)
            world.state_extra = lip()
            return False
        if refuse:
            return True  # an acknowledgement cannot prove actual arrival
        x, y, z = target
        world.state_extra = dict(lip(), position=dict(x=x + 0.5, y=y, z=z + 0.5))
        return world.goto(client, *target, **kwargs)

    monkeypatch.setattr(navigation, "goto", walk)
    return miner, calls, events, visits


@pytest.mark.parametrize("recentered", [True, False])
@pytest.mark.parametrize("returning", [True, False])
def test_exact_recovery_during_both_travel_directions(world, monkeypatch, recentered, returning):
    miner, calls, events, visits = simulate(world, monkeypatch, recentered=recentered, returning=returning)
    if returning:
        assert miner.retreat()
    else:
        miner.descend(STAIRS)
    assert [target for target, _ in calls] == [STAIRS[1], *STAIRS[1:]]
    assert len(set(guard for _, guard in calls)) == len(calls)
    assert visits == (STAIRS[1:] if recentered else STAIRS[2:])
    assert world.pos == STAIRS[-1] and not world.dug and world.allow_break == "true"
    assert events[0] == ("tunnel_waypoint", dict(
        reason="stair_lip", outcome="recenter", returning=returning,
        position=(-1.12, 69.0, 0.49), target=STAIRS[1], beyond=STAIRS[2],
    ))
    assert events[-1][1]["outcome"] == "verified"


def test_false_arrival_cannot_skip_a_step_or_retry_forever(world, monkeypatch):
    miner, calls, events, visits = simulate(world, monkeypatch, refuse=True)
    with pytest.raises(tunnel_miner.MineAbort, match="blocked while recovering"):
        miner.descend(STAIRS)
    assert len(calls) == 3 and not visits and events[-1][1]["outcome"] == "missed"


@pytest.mark.parametrize("cell", [(-2, 67, 0), (-2, 68, 0), (-2, 70, 0)])
def test_missing_floor_or_obstructed_stairs_prevent_extra_goal(world, monkeypatch, cell):
    miner, calls, events, visits = simulate(world, monkeypatch)
    world.blocks[cell] = "minecraft:void_air"
    with pytest.raises(tunnel_miner.MineAbort):
        miner.descend(STAIRS)
    assert len(calls) == 1 and not visits and events[-1][1]["outcome"] == "aborted"


@pytest.mark.parametrize("change", [
    dict(is_on_ground=False), dict(is_pathing=True), dict(fall_distance=0.8),
    dict(velocity=None), dict(position=None), dict(position=dict(x=-1.4, y=69, z=0.5)),
    dict(position=dict(x=-0.95, y=69, z=0.5)), dict(velocity=dict(x=0.4, y=0, z=0)),
])
def test_only_stable_supported_overlap_qualifies(world, change):
    world.pos = (-2, 69, 0)
    world.state_extra = {**lip(), **change}
    assert not tunnel_waypoint._on_lip(make_miner(world).state(), STAIRS[1], STAIRS[2])


def test_fractional_evidence_logged_even_when_overlap_is_unconfirmed(world, monkeypatch):
    miner, _, events, _ = simulate(world, monkeypatch)
    world.pos = (-2, 69, 0)
    world.state_extra = dict(lip(), is_on_ground=False)
    assert tunnel_waypoint.recover_lip(miner, miner.state(), STAIRS[1], STAIRS[2],
                                       False, None, retry=False) is None
    assert events[0][1]["reason"] == "waypoint_miss"
    assert events[0][1]["position"] == (-1.12, 69.0, 0.49)


def test_airborne_recenter_is_not_an_arrival(world, monkeypatch):
    miner, calls, events, visits = simulate(world, monkeypatch, recentered=True)
    walk = navigation.goto

    def airborne(client, *target, **kwargs):
        ok = walk(client, *target, **kwargs)
        if ok:
            world.state_extra["is_on_ground"] = False
        return ok

    monkeypatch.setattr(navigation, "goto", airborne)
    with pytest.raises(tunnel_miner.MineAbort, match="blocked while recovering"):
        miner.descend(STAIRS)
    assert len(calls) == 2 and not visits and events[-1][1]["outcome"] == "missed"


@pytest.mark.parametrize("failure", [None, "no_floor", "blocked_head", "no_motion", "ore_floor", "lava_floor"])
@pytest.mark.parametrize("terminal", [False, True])
def test_overrun_only_recenters_on_saved_tread(world, monkeypatch, failure, terminal):
    route = STAIRS[:3] if terminal else STAIRS
    _open_spine(world, route)
    for y in range(67, 70):
        world.blocks.pop((-3, y, 0), None)
    if failure == "ore_floor":  # rolled on level, standing on ore (A1 2026-12-15)
        world.blocks[-3, 67, 0] = "minecraft:deepslate_gold_ore"
        failure = None
    if failure == "lava_floor":
        world.blocks[-3, 67, 0] = "minecraft:lava"
    if failure == "no_floor":
        world.blocks.pop((-3, 66, 0))
    if failure == "blocked_head":
        world.blocks[-3, 69, 0] = "minecraft:stone"
    miner = make_miner(world, spine=route)
    goals, visits, events = [], [], []
    monkeypatch.setattr(miner, "_record_passage", lambda live, _: visits.append(live["cell"]))
    monkeypatch.setattr(tunnel_waypoint.observability, "emit_diagnostic",
                        lambda kind, **fields: events.append(fields))

    def walk(client, *target, **kwargs):
        assert world.allow_break == "false" and kwargs["on_defense"]
        goals.append(target)
        if target == STAIRS[2] and (len(goals) == 2 or failure == "no_motion"):
            world.pos = (-3, 68, 0)
            world.state_extra = dict(lip(), position=dict(x=-2.27, y=68, z=0.5))
            return True
        x, y, z = target
        world.state_extra = dict(lip(), position=dict(x=x + 0.5, y=y, z=z + 0.5))
        return world.goto(client, *target, **kwargs)

    monkeypatch.setattr(navigation, "goto", walk)
    if failure:
        with pytest.raises(tunnel_miner.MineAbort):
            miner.descend(route)
        assert goals == STAIRS[1:3] + ([STAIRS[2]] if failure == "no_motion" else [])
        assert visits == [STAIRS[1]]
    else:
        miner.descend(route)
        assert goals == [STAIRS[1], STAIRS[2], *route[2:]]
        assert visits == route[1:]
        assert events[-1]["reason"] == ("recenter_end" if terminal else "recenter_turn")
        assert events[-1]["outcome"] == "verified"
    assert not world.dug and world.allow_break == "true"
