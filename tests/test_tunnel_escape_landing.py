"""A successful escape toward home must not be undone by a downhill rejoin."""

import pytest

from baritone_client.common import navigation, tunnel_waypoint
from tests.test_tunnel_miner import _open_spine, make_miner, world
from tests.test_tunnel_rewind import frame, point
from tests.test_tunnel_travel_defense import creeper


@pytest.mark.parametrize("fault", [
    None, "occluded", "moving", "cancel", "stale", "pathing", "mismatch", "old_tick", "threat", "survival",
    "unsupported", "blocked", "incomplete", "shift", "busy",
])
def test_escape_landing_on_homeward_stairs(world, monkeypatch, fault):
    spine = [(x, 70 - x, 0) for x in range(22)]
    miner = make_miner(world, spine=spine)
    _open_spine(world, spine)
    for x, y, z in spine:
        world.blocks[x, y - 1, z] = "minecraft:stone"
    world.pos = spine[-1]
    landing = spine[5]
    fresh = frame(landing, 101)
    stopped = dict(frame(landing, 100)["player"], snapshot_tick=100)
    cancel = dict(cancel_status="stopped", stop_state=stopped)
    if fault == "stale":
        world._last_navigation_cancel = cancel
    if fault == "old_tick":
        fresh["tick"] = 100
    if fault == "incomplete":
        fresh["skipped_count"] = 1
    if fault in ("occluded", "moving"):
        entity = creeper(position=point(15.1, 65, .5), distance=9.6)
        if fault == "moving":
            entity["velocity"]["x"] = -.3
        fresh.update(entities=[entity], count=1)
    if fault == "threat":
        fresh.update(entities=[creeper(distance=3, can_see_player=True)], count=1)
    if fault == "busy":
        fresh["player"]["is_using_item"] = True
    if fault == "shift":
        fresh = frame(spine[6], 101)
    if fault == "cancel":
        cancel["cancel_status"] = "unknown"
    if fault == "mismatch":
        stopped["block_position"]["x"] += 1
    if fault == "pathing":
        stopped["is_pathing"] = True
    if fault == "unsupported":
        world.blocks[5, 64, 0] = "minecraft:air"
    if fault == "blocked":
        world.blocks[4, 66, 0] = "minecraft:stone"
    events, goals = [], []
    dispatch = world.transport.dispatch

    def walk(client, *goal, **kwargs):
        assert world.allow_break == "false"
        goals.append(goal)
        guard = kwargs["on_defense"]
        assert guard.origin == world.pos
        if goal != spine[-2]:
            return world.goto(client, *goal, **kwargs)
        guard.pending = dict(action="evade", defense_id=1, entity_type="minecraft:creeper", distance_m=9)
        world.pos = landing
        client._last_navigation_cancel = cancel
        client._last_navigation_outcome = "defense_abort"
        client._last_navigation_survival_abort = fault == "survival"
        return False

    monkeypatch.setattr(navigation, "goto", walk)
    monkeypatch.setattr(world.transport, "dispatch", lambda name, args:
                        fresh if name == "get_combat_snapshot" else dispatch(name, args))
    monkeypatch.setattr(tunnel_waypoint.observability, "emit_diagnostic",
                        lambda event, **kw: events.append(kw))
    monkeypatch.setattr(tunnel_waypoint.time, "sleep", lambda _: None)
    safe = fault in (None, "occluded")
    assert miner.retreat() is safe
    assert miner.trail == spine and world.allow_break == "true" and not world.dug
    if not safe:
        assert goals == [spine[-2]] and world.pos == landing
    else:
        assert goals == [spine[-2], *reversed(spine[:5])] and world.pos == spine[0]
        assert any(e.get("reason") == "return_waypoint" and e["target"] == spine[4] for e in events)
