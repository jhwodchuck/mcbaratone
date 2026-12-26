"""A concurrent escape can end on a previous, still supported corridor step."""

import pytest

from baritone_client.common import combat, navigation, tunnel_miner, tunnel_waypoint
from tests.test_tunnel_miner import _open_spine, make_miner, world
from tests.test_tunnel_travel_defense import snapshot, creeper


def point(x, y, z):
    return dict(x=x, y=y, z=z)


def frame(cell, tick):
    x, y, z = cell
    return dict(snapshot(
        position=point(x + .5, y, z + .5), block_position=point(*cell),
        velocity=point(0, -.0784, 0), is_on_ground=True, fall_distance=0,
        is_pathing=False, path_calculating=False, game_mode="survival",
        eyes_in_water=False, on_fire=False, has_gui=False, is_using_item=False,
    ), tick=tick, radius=16)


def prepare(world, monkeypatch, fault=None):
    route = [(x, 70 - x // 2, 0) for x in range(14)]
    miner = make_miner(world, spine=route)
    _open_spine(world, route)
    goals, events = [], []
    refused, stopped = route[3], route[2]
    if fault == "unknown":
        refused = stopped = (5, 68, -1)
    if fault == "ahead":
        refused = stopped = route[13]
    first = frame(refused, 30)
    fresh = frame(stopped, 31)
    if fault == "old_entity":
        first.update(count=1, entities=[{}])
    if fault == "error":
        fresh.update(status="failed")
    if fault == "stale_tick":
        fresh.update(tick=30)
    if fault == "incomplete":
        fresh.update(skipped_count=1)
    if fault == "threat":
        fresh.update(count=1, entities=[creeper(can_see_player=True, distance=3)])
    if fault == "changed":
        fresh = frame(route[4], 31)
    if fault == "unsafe":
        fresh["player"]["health"] = 8
    if fault == "falling":
        fresh["player"]["is_on_ground"] = False
    if fault == "moving":
        fresh["player"]["velocity"]["x"] = .25
    if fault == "gui":
        fresh["player"]["has_gui"] = True
    if fault == "dimension":
        fresh["player"]["dimension"] = "minecraft:the_nether"
    if fault == "fire":
        fresh["player"]["on_fire"] = True
    stale_cancel = dict(cancel_status="stopped", stop_state=frame(stopped, 30)["player"])
    world._last_navigation_cancel = stale_cancel
    src = world.transport.dispatch

    def dispatch(name, args):
        if name == "get_combat_snapshot":
            return fresh
        return src(name, args)

    def walk(client, *goal, **kwargs):
        assert world.allow_break == "false"
        assert kwargs["on_defense"].origin == world.pos
        goals.append(goal)
        if goal != route[10] or goals.count(goal) > 1 and fault != "repeat":
            return world.goto(client, *goal, **kwargs)
        world.pos = refused
        assert kwargs["on_defense"]()
        world.pos = stopped
        if fault != "stale_cancel":
            client._last_navigation_cancel = dict(stale_cancel)
        if fault == "cancel":
            client._last_navigation_cancel["cancel_status"] = "unknown"
        client._last_navigation_outcome = "defense_abort"
        client._last_navigation_survival_abort = fault == "survival"
        if fault == "broken":
            x, y, z = stopped
            world.blocks[x, y - 1, z] = "minecraft:air"
        if fault == "deadline":
            miner.deadline = 0
        return False

    monkeypatch.setattr(world.transport, "dispatch", dispatch)
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *a, **kw: first)
    monkeypatch.setattr(navigation, "goto", walk)
    monkeypatch.setattr(tunnel_waypoint.observability, "emit_diagnostic",
                        lambda event, **kw: events.append(kw))
    monkeypatch.setattr(miner, "_record_passage", lambda *_: None)
    return miner, route, goals, events


@pytest.mark.parametrize("returning", [False, True])
def test_off_hop_on_old_step_rechecks_every_step_in_order(world, monkeypatch, returning):
    miner, route, goals, events = prepare(world, monkeypatch)
    miner._hop(route[1:], returning=returning, return_deadline=miner.deadline if returning else None)
    assert goals == route[1:11] + route[3:]
    assert world.pos == route[-1] and miner.trail == route
    assert not world.dug and world.allow_break == "true"
    assert any(e.get("reason") == "earlier_waypoint" and e["target"] == route[3] for e in events)


@pytest.mark.parametrize("fault", [
    "unknown", "ahead", "old_entity", "error", "stale_tick", "incomplete", "threat", "changed",
    "unsafe", "falling", "moving", "gui", "dimension", "fire", "stale_cancel", "cancel",
    "survival", "broken", "deadline", "repeat",
])
def test_only_one_verified_rewind_per_route(world, monkeypatch, fault):
    miner, route, goals, events = prepare(world, monkeypatch, fault)
    with pytest.raises(tunnel_miner.MineAbort, match="incomplete or unsafe"):
        miner.descend(route)
    assert goals == route[1:11] + (route[3:11] if fault == "repeat" else [])
    assert not world.dug and world.allow_break == "true"


@pytest.mark.parametrize("offset,allowed", [(18, True), (35, True), (40, True), (41, False)])
def test_only_recent_prior_steps_are_replayed(world, monkeypatch, offset, allowed):
    cells = [(x, 70, 0) for x in range(-20, 23)]
    guard = tunnel_waypoint.CorridorStepDefense(world, cells[-2], cells[-1], lambda _: None)
    guard.displaced = frame(cells[0], 20)
    world._last_navigation_outcome = "defense_abort"
    world._last_navigation_cancel = dict(cancel_status="stopped", stop_state=frame(cells[0], 21)["player"])
    world.allow_break = "false"
    src = world.transport.dispatch
    monkeypatch.setattr(world.transport, "dispatch", lambda name, args:
                        frame(cells[0], 22) if name == "get_combat_snapshot" else src(name, args))
    result = tunnel_waypoint.rewind_step(make_miner(world), cells, offset + 1, guard, None, False, None)
    assert result == (0 if allowed else None)
