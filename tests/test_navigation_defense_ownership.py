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


@pytest.mark.parametrize("second_defense", [True, False])
def test_fortress_owns_cancellation_recheck_and_single_retry(monkeypatch, second_defense):
    calls = []
    player = dict(dimension="the_nether", block_position=dict(x=0, y=64, z=0),
                  health=20, food_level=20, is_on_ground=True, is_dead=False,
                  is_pathing=False, path_calculating=False, on_fire=False)

    def dispatch(command, payload):
        calls.append(command)
        # Probe from a separate thread and facade sharing the physical transport.
        assert worker.submit(navigation.run_navigation_defense, other, lambda: True).result(timeout=2) is None
        if command == "get_state":
            return player if calls.count("goto") == 1 else dict(player, block_position=target)
        if command == "get_combat_snapshot":
            return dict(player=player, entities=[], count=0, skipped_count=0,
                        radius=16, snapshot_version=1, tick=123)
        if command == "goto":
            assert payload == dict(target, radius=8)
            return {"accepted": True}
        assert command == "cancel"
        return {"cancelled": True}

    target = dict(x=190, y=64, z=0)
    transport = SimpleNamespace(dispatch=dispatch)
    client = SimpleNamespace(transport=transport)
    other = SimpleNamespace(transport=transport)
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)
    defenses = iter((True, second_defense))

    def travel():
        return nether_travel.execute_nether_travel(
            client, (190, 64, 0), radius=8, timeout=10, on_defense=lambda: next(defenses),
            defense_check_interval=0.1, require_nether=True,
        )

    with ThreadPoolExecutor(max_workers=1) as worker:
        if second_defense:
            with pytest.raises(nether_travel.FortressDefenseInterrupted, match="retry unavailable"):
                travel()
        else:
            assert travel()
        assert worker.submit(navigation.run_navigation_defense, other, lambda: True).result(timeout=2)
    assert calls == ["goto", "get_state", "cancel", "get_combat_snapshot", "goto", "get_state", "cancel"]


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


def _post_fight_client(players, entities_after=None):
    """Snapshots report each queued player in turn; the last one repeats."""
    calls = []
    queue = list(players)

    def dispatch(command, payload):
        calls.append(command)
        if command == "cancel":
            return {"cancelled": True}
        if command == "goto":
            return {"accepted": True}
        assert command == "get_combat_snapshot"
        player = queue.pop(0) if len(queue) > 1 else queue[0]
        entities = list(entities_after or []) if len(calls) > 3 else []
        return dict(player=player, entities=entities, count=len(entities), skipped_count=0,
                    radius=16, snapshot_version=1, tick=123)

    return SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch)), calls


_CALM = dict(dimension="the_nether", block_position=dict(x=0, y=64, z=0),
             health=20, food_level=20, is_on_ground=True, is_dead=False,
             is_pathing=False, path_calculating=False, on_fire=False)


def test_a_won_fight_waits_for_regeneration_then_resumes_the_hunt(monkeypatch):
    """Live A1 2026-12-16: five hunts dropped after defence with nothing left nearby."""
    eaten = []
    monkeypatch.setattr(combat, "eat_until_hunger", lambda _c, minimum_food: eaten.append(minimum_food) or True)
    monkeypatch.setattr(nether_travel.time, "sleep", lambda _s: None)
    hurt = dict(_CALM, health=9)
    client, calls = _post_fight_client([hurt, hurt, _CALM])
    nether_travel._resume_after_defense(client, dict(x=5, y=64, z=0, radius=8), 1e18, False)
    assert eaten and eaten[0] == 18
    assert calls.count("get_combat_snapshot") == 3 and calls[-1] == "goto"


def test_recovery_wait_is_bounded(monkeypatch):
    monkeypatch.setattr(combat, "eat_until_hunger", lambda *_a, **_k: True)
    clock = {"now": 1000.0}
    monkeypatch.setattr(nether_travel.time, "time", lambda: clock["now"])
    monkeypatch.setattr(nether_travel.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))
    client, calls = _post_fight_client([dict(_CALM, health=9)])
    with pytest.raises(nether_travel.FortressDefenseInterrupted, match="unsafe or expired"):
        nether_travel._resume_after_defense(client, dict(x=5, y=64, z=0, radius=8), 1e18, False)
    assert "goto" not in calls
    assert clock["now"] - 1000.0 <= nether_travel.RECOVER_SECONDS + nether_travel._RECOVER_POLL


@pytest.mark.parametrize("change", [dict(on_fire=True), dict(is_on_ground=False)])
def test_recovery_never_waits_out_fire_or_falls(monkeypatch, change):
    monkeypatch.setattr(combat, "eat_until_hunger", lambda *_a, **_k: pytest.fail("must not wait"))
    client, calls = _post_fight_client([dict(_CALM, health=9, **change)])
    with pytest.raises(nether_travel.FortressDefenseInterrupted, match="unsafe or expired"):
        nether_travel._resume_after_defense(client, dict(x=5, y=64, z=0, radius=8), 1e18, False)
    assert "goto" not in calls


def test_a_threat_during_recovery_ends_the_wait(monkeypatch):
    monkeypatch.setattr(combat, "eat_until_hunger", lambda *_a, **_k: True)
    monkeypatch.setattr(nether_travel.time, "sleep", lambda _s: None)
    import baritone_client.common.defense as defense
    monkeypatch.setattr(defense, "assess_threats", lambda entities, _state: list(entities))
    blaze = {"type": "minecraft:blaze", "distance": 6.0}
    client, calls = _post_fight_client([dict(_CALM, health=9)], entities_after=[blaze])
    with pytest.raises(nether_travel.FortressDefenseInterrupted, match="unsafe or expired"):
        nether_travel._resume_after_defense(client, dict(x=5, y=64, z=0, radius=8), 1e18, False)
    assert "goto" not in calls
