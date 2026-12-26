from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from baritone_client.automator.systems import SafetySystem
from baritone_client.common import combat, navigation, nether_travel


def test_navigation_callback_excludes_ambient_and_nested_defense(monkeypatch):
    transport = SimpleNamespace()
    foreground = SimpleNamespace(transport=transport)
    other = SimpleNamespace(transport=transport)
    safety = SafetySystem(other, None)
    calls = []
    monkeypatch.setattr(combat, "defend_or_flee", lambda client: calls.append(client))

    with ThreadPoolExecutor(max_workers=1) as worker:
        def callback():
            worker.submit(safety.try_defend).result(timeout=2)
            assert navigation.run_navigation_defense(other, lambda: calls.append(other)) is False
            assert not calls
            return True

        assert navigation.run_navigation_defense(foreground, callback) is True
        worker.submit(safety.try_defend).result(timeout=2)

    assert calls == [other]


def test_navigation_callback_failure_releases_shared_defense_guard():
    transport = SimpleNamespace()
    foreground = SimpleNamespace(transport=transport)
    other = SimpleNamespace(transport=transport)

    def fail():
        raise RuntimeError("defense callback failed")

    with pytest.raises(RuntimeError, match="defense callback failed"):
        navigation.run_navigation_defense(foreground, fail)

    assert not navigation.navigation_defense_active(foreground)
    assert navigation.run_navigation_defense(other, lambda: True) is True


def test_navigation_callback_defers_during_ambient_defense(monkeypatch):
    transport = SimpleNamespace()
    foreground = SimpleNamespace(transport=transport)
    safety = SafetySystem(SimpleNamespace(transport=transport), None)
    calls = []

    def callback():
        calls.append("navigation")
        return True

    with ThreadPoolExecutor(max_workers=1) as worker:
        def ambient(_client):
            result = worker.submit(navigation.run_navigation_defense, foreground, callback).result(timeout=2)
            calls.append(result)

        monkeypatch.setattr(combat, "defend_or_flee", ambient)
        safety.try_defend()

    assert calls == [None]
    assert navigation.run_navigation_defense(foreground, callback) is True


@pytest.mark.parametrize("route", ["goto", "goto_xz", "nether"])
def test_arrival_waits_for_fresh_frame_and_defense_callback(monkeypatch, route):
    calls = []

    def dispatch(command, _payload):
        if command == "get_state":
            calls.append("state")
            return {
                "block_position": {"x": 1, "y": 64, "z": 0},
                "health": 20, "food_level": 20,
                "is_pathing": False, "dimension": "the_nether",
            }
        if command == "cancel":
            assert "callback" in calls
            return {"cancelled": True}
        return {}

    attempts = iter((False, True))

    def defense(_client, callback):
        calls.append("defense")
        return callback() if next(attempts) else None

    def callback():
        calls.append("callback")
        return False

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(navigation.time, "sleep", lambda _: None)
    monkeypatch.setattr(navigation, "run_navigation_defense", defense)
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)

    if route == "goto":
        assert navigation.goto(client, 1, 64, 0, on_defense=callback)
    elif route == "goto_xz":
        assert navigation.goto_xz(client, 1, 0, on_defense=callback)
    else:
        assert nether_travel.execute_nether_travel(
            client, (1, 64, 0), radius=0, timeout=1, on_defense=callback,
            defense_check_interval=0.1, require_nether=True,
        )

    first_defense = calls.index("defense")
    assert calls[first_defense:first_defense + 4] == ["defense", "state", "defense", "callback"]


@pytest.mark.parametrize("second_defense, custom", [(False, None), (True, None), (False, "same"), (False, "replaced")])
def test_fortress_owns_cancellation_recheck_and_single_retry(monkeypatch, second_defense, custom):
    calls = []
    player = dict(dimension="the_nether", block_position=dict(x=0, y=64, z=0),
                  health=20, food_level=20, is_on_ground=True, is_dead=False,
                  is_pathing=False, path_calculating=False, on_fire=False, eyes_in_water=False,
                  world_seed=18, snapshot_tick=123, entity_uuid="fixture-player", navigation={"goal_id": 1})

    def dispatch(command, payload):
        calls.append(command)
        # Probe from a separate thread and facade sharing the physical transport.
        assert worker.submit(navigation.run_navigation_defense, other, lambda: True).result(timeout=2) is None
        if command == "get_state":
            if custom == "replaced" and calls.count("get_state") == 2:
                return dict(player, navigation={"goal_id": 2})
            return player if calls.count("goto") == 1 else dict(
                player, block_position=target, snapshot_tick=125, navigation={"goal_id": 2},
            )
        if command == "get_combat_snapshot":
            return dict(player=dict(player, snapshot_tick=124), entities=[], count=0, skipped_count=0,
                        radius=16, snapshot_version=1, tick=124)
        if command == "goto":
            assert payload == dict(target, radius=8)
            return {**payload, "accepted": True, "applied": True,
                    "goal_id": calls.count("goto"), "applied_tick": 122 + calls.count("goto")}
        assert command == "cancel"
        return {"cancelled": True}

    target = dict(x=190, y=64, z=0)
    transport = SimpleNamespace(dispatch=dispatch)
    client = SimpleNamespace(transport=transport)
    other = SimpleNamespace(transport=transport)
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)
    defenses = iter((True, second_defense))
    monkeypatch.setattr(combat, "defend_or_flee", lambda *_args, **_kwargs: next(defenses))

    def travel():
        return nether_travel.execute_nether_travel(
            client, (190, 64, 0), radius=8, timeout=10, on_defense=(lambda: True) if custom else None,
            defense_check_interval=0.1, require_nether=True,
        )

    with ThreadPoolExecutor(max_workers=1) as worker:
        if second_defense or custom:
            with pytest.raises(nether_travel.FortressDefenseInterrupted, match="retry unavailable"):
                travel()
        else:
            assert travel()
        assert worker.submit(navigation.run_navigation_defense, other, lambda: True).result(timeout=2)
    if custom:
        tail = ["cancel"] if custom == "same" else []
        assert calls == ["goto", "get_state", "get_state", *tail]
    else:
        tail = ["get_state", "cancel"] if second_defense else ["cancel"]
        assert calls == ["goto", "get_state", "get_combat_snapshot", "cancel", "goto", "get_state", *tail]


def test_fortress_cannot_replace_or_cancel_an_ambient_goal():
    calls = []
    transport = SimpleNamespace(dispatch=lambda route, _: calls.append(route))
    client = SimpleNamespace(transport=transport)
    other = SimpleNamespace(transport=transport)
    with ThreadPoolExecutor(max_workers=1) as worker:
        def ambient():
            return worker.submit(
                nether_travel.execute_nether_travel, client, (12, 64, 0), radius=4,
                timeout=1, on_defense=None, defense_check_interval=0.1, require_nether=True,
            ).result(timeout=2)

        assert navigation.run_navigation_defense(other, ambient) is False
    assert not calls


_CALM = dict(dimension="the_nether", block_position=dict(x=0, y=64, z=0),
             health=20, food_level=20, is_on_ground=True, is_dead=False,
             is_pathing=False, path_calculating=False, on_fire=False, eyes_in_water=False,
             entity_uuid="fixture-player", entity_id=2, world_seed=18)


def _post_fight_route(monkeypatch, players, entities_after=None):
    """Snapshots report each queued player in turn; the last one repeats."""
    calls = []
    queue = list(players)
    goals = snapshots = 0
    target = dict(x=5, y=64, z=0, radius=8)

    def dispatch(command, payload):
        nonlocal goals, snapshots
        calls.append(command)
        tick = 123 + snapshots
        if command == "cancel":
            return {"cancelled": True}
        if command == "goto":
            goals += 1
            assert payload == target
            return {**payload, "accepted": True, "applied": True,
                    "goal_id": goals, "applied_tick": tick}
        if command == "get_state":
            position = target if goals == 2 else _CALM["block_position"]
            return dict(_CALM, block_position=position, snapshot_tick=tick,
                        navigation={"goal_id": goals})
        assert command == "get_combat_snapshot"
        snapshots += 1
        tick += 1
        state = queue.pop(0) if len(queue) > 1 else queue[0]
        player = dict(state, snapshot_tick=tick, navigation={"goal_id": goals})
        entities = list(entities_after or []) if snapshots > 1 else []
        return dict(player=player, entities=entities, count=len(entities), skipped_count=0,
                    radius=16, snapshot_version=1, tick=tick)

    monkeypatch.setattr(navigation, "run_navigation_defense", lambda *_: goals == 1)
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))

    def travel():
        return nether_travel.execute_nether_travel(
            client, (5, 64, 0), radius=8, timeout=100, on_defense=None,
            defense_check_interval=0.1, require_nether=True,
        )

    return travel, calls


def test_a_won_fight_waits_for_regeneration_then_resumes_the_hunt(monkeypatch):
    eaten = []
    monkeypatch.setattr(combat, "eat_until_hunger", lambda _c, minimum_food: eaten.append(minimum_food) or True)
    monkeypatch.setattr(nether_travel.time, "sleep", lambda _s: None)
    hurt = dict(_CALM, health=9)
    travel, calls = _post_fight_route(monkeypatch, [hurt, hurt, _CALM])
    assert travel()
    assert eaten and eaten[0] == 18
    assert calls.count("get_combat_snapshot") == 3 and calls.count("goto") == 2


def test_recovery_wait_is_bounded(monkeypatch):
    monkeypatch.setattr(combat, "eat_until_hunger", lambda *_a, **_k: True)
    clock = {"now": 1000.0}
    monkeypatch.setattr(nether_travel.time, "time", lambda: clock["now"])
    monkeypatch.setattr(nether_travel.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))
    travel, calls = _post_fight_route(monkeypatch, [dict(_CALM, health=9)])
    with pytest.raises(nether_travel.FortressDefenseInterrupted, match="survival_or_path_state"):
        travel()
    assert calls.count("goto") == 1
    assert clock["now"] - 1000.0 == nether_travel.RECOVER_SECONDS


@pytest.mark.parametrize("change", [dict(on_fire=True), dict(is_on_ground=False)])
def test_recovery_never_waits_out_fire_or_falls(monkeypatch, change):
    monkeypatch.setattr(combat, "eat_until_hunger", lambda *_a, **_k: pytest.fail("must not wait"))
    travel, calls = _post_fight_route(monkeypatch, [dict(_CALM, health=9, **change)])
    with pytest.raises(nether_travel.FortressDefenseInterrupted, match="survival_or_path_state"):
        travel()
    assert calls.count("goto") == 1


def test_a_threat_during_recovery_ends_the_wait(monkeypatch):
    monkeypatch.setattr(combat, "eat_until_hunger", lambda *_a, **_k: True)
    monkeypatch.setattr(nether_travel.time, "sleep", lambda _s: None)
    import baritone_client.common.defense as defense
    monkeypatch.setattr(defense, "assess_threats", lambda entities, _state: list(entities))
    blaze = {"type": "minecraft:blaze", "distance": 6.0}
    travel, calls = _post_fight_route(monkeypatch, [dict(_CALM, health=9)], entities_after=[blaze])
    with pytest.raises(nether_travel.FortressDefenseInterrupted, match="hostile_present"):
        travel()
    assert calls.count("goto") == 1
