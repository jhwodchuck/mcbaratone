from types import SimpleNamespace

import pytest

from baritone_client.common import combat, combat_interruption, navigation, nether_travel


def _state(x=8, **changes):
    return {
        "world_identity": {"server_address": "test.invalid"},
        "world_time": 400,
        "entity_uuid": "player",
        "entity_id": 2,
        "dimension": "minecraft:the_nether",
        "block_position": {"x": x, "y": 64, "z": 0},
        "health": 20,
        "food_level": 20,
        "is_dead": False,
        "is_pathing": False,
        "path_calculating": False,
        "is_on_ground": True,
        "eyes_in_water": False,
        "on_fire": False,
        "navigation": {"goal_id": 6},
        **changes,
    }


def _snapshot(state):
    return {"snapshot_version": 1, "tick": 901, "radius": 16, "count": 0,
            "skipped_count": 0, "entities": [], "player": state}


@pytest.mark.parametrize("kind", ["goto", "nether_goto"])
def test_interrupted_arrival_reissues_exact_goal_and_checks_fresh_state(monkeypatch, kind):
    calls = []
    events = []
    checks = iter([True, False, False])
    before = [_state(), _state()] if kind != "nether_goto" else [_state()]
    resumed = {"navigation": {"goal_id": 7}}
    frames = iter(before + [_state(30, world_time=411, **resumed),
                            _state(world_time=412, **resumed), _state()])

    def dispatch(route, payload, **_kwargs):
        calls.append((route, dict(payload)))
        if route == "get_state":
            return next(frames)
        if route == "get_combat_snapshot":
            return _snapshot(_state(12, world_time=410))
        if route == "goto":
            return {**payload, "radius": payload.get("radius", 0), "applied": True,
                    "accepted": True, "goal_id": 7, "applied_tick": 901}
        return {"cancelled": True}

    monkeypatch.setattr(combat, "defend_or_flee", lambda *_args, **_kwargs: next(checks))
    monkeypatch.setattr(combat, "survival_tick", lambda *_args: False)
    monkeypatch.setattr(navigation.time, "sleep", lambda _: None)
    monkeypatch.setattr(combat_interruption, "emit_diagnostic", lambda _, **fields: events.append(fields))
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    if kind == "goto":
        result = navigation.goto(client, 8, 64, 0, radius=1)
    else:
        result = nether_travel.execute_nether_travel(
            client, (8, 64, 0), radius=1, timeout=2,
            on_defense=None, defense_check_interval=0.1, require_nether=True,
        )

    assert result is True
    goals = [call for call in calls if call[0] in ("goto", "chat")]
    assert len(goals) == 2 and goals[0] == goals[1]
    assert [event["outcome"] for event in events] == ["interrupted", "resumed"]
    assert len({event["interruption_id"] for event in events}) == 1
    assert [route for route, _ in calls].count("get_combat_snapshot") == 1


@pytest.mark.parametrize("changes", [
    {"dimension": "minecraft:overworld"}, {"world_identity": {}},
    {"entity_id": 3}, {"world_time": 390}, {"health": 10},
    {"is_pathing": True}, {"block_position": {"x": 40, "y": 64, "z": 0}},
])
def test_resume_fails_closed_on_changed_or_unsafe_observation(changes):
    def dispatch(_route, _payload):
        assert _route == "get_combat_snapshot"
        return _snapshot(_state(**{"world_time": 410, **changes}))

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    interruption = combat_interruption.RouteInterruption(client, "goto", {"x": 8, "y": 64, "z": 0})
    assert not interruption.recover(
        _state(), permitted=True, within_deadline=lambda: True,
        verify=navigation._verified_navigation_state, route_safe=lambda _: True,
    )


@pytest.mark.parametrize("generation, dimension, cancel", [
    (7, "minecraft:the_nether", True), (8, "minecraft:the_nether", False),
    (7, "minecraft:overworld", False),
])
def test_unacknowledged_replan_cancels_only_its_possible_generation(generation, dimension, cancel):
    calls = []

    def dispatch(route, _payload):
        calls.append(route)
        if route == "get_combat_snapshot":
            return _snapshot(_state(world_time=410))
        if route == "get_state":
            return _state(dimension=dimension, navigation={"goal_id": generation})
        return {}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    interruption = combat_interruption.RouteInterruption(client, "goto", {"x": 8, "y": 64, "z": 0})
    assert not interruption.recover(
        _state(), permitted=True, within_deadline=lambda: True,
        verify=navigation._verified_navigation_state, route_safe=lambda _: True,
    )
    assert ("cancel" in calls) is cancel
