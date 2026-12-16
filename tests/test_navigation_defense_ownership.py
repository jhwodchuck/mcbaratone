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
