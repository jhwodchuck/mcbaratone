"""A background tick between corridor checks must not flee a hidden idle creeper."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.automator.systems import SafetySystem
from baritone_client.common import combat, tunnel_work
from baritone_client.common.tasks import PlayerDeathDetected
from tests.test_airborne_threat_confirmation import snapshot


@pytest.fixture
def case(monkeypatch):
    initial = snapshot(creeper_changes={"distance": 10, "position": dict(x=10, y=80.4, z=0)})
    initial["player"].update(on_fire=False, eyes_in_water=False, is_pathing=True, armor_count=4)
    initial["player"]["velocity"].update(x=0.2, y=0.42)
    fresh = deepcopy(initial)
    fresh["tick"] += 2
    calls = []
    frames = iter([initial, fresh])

    def dispatch(route, payload):
        calls.append(route)
        if route == "get_combat_snapshot":
            assert payload == {"radius": 16}
            return next(frames)
        return {}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *_: False)
    monkeypatch.setattr(combat, "run_away", lambda *_: calls.append("escape") or False)
    monkeypatch.setattr(combat, "_relocate_away_from", lambda *_: calls.append("relocate") or True)
    monkeypatch.setattr(combat.time, "sleep", lambda *_: None)
    return client, initial, fresh, calls


@pytest.mark.parametrize("landing", [False, True])
def test_background_safety_keeps_the_walk_and_rechecks_without_stopping(case, landing):
    client, initial, fresh, calls = case
    if landing:
        fresh["player"].update(is_on_ground=True, velocity=dict(x=0.1, y=-0.0784, z=0), fall_distance=0)
    safety = SafetySystem(client, None)
    runtime = combat._defense_runtime(client)
    runtime.record_evade_result(42, False)  # another failed escape would relocate
    with tunnel_work.working(SimpleNamespace(transport=client.transport)), ThreadPoolExecutor(1) as worker:
        worker.submit(safety.try_defend).result(timeout=2)
    assert calls == ["get_combat_snapshot", "get_combat_snapshot"]
    assert runtime.mode is combat.DefenseMode.ALERT
    assert "confirmed hidden creeper" in runtime.last_reason
    assert runtime.consecutive_evade_failures == 1


def test_outside_mining_keeps_normal_escape_and_relocation(case):
    client, _, _, calls = case
    combat._defense_runtime(client).record_evade_result(42, False)
    assert combat.defend_or_flee(client)
    assert calls.count("get_combat_snapshot") == 1
    assert calls[-2:] == ["escape", "relocate"]


@pytest.mark.parametrize("changes", [
    {"is_aggressive": True}, {"is_attacking": True}, {"hostile": True}, {"angry_at_player": True},
    {"target_id": 9}, {"target_uuid": "other"}, {"target_type": "player"},
    {"can_see_player": True}, {"can_see_player": None}, {"is_aggressive": None},
    {"velocity": dict(x=-0.1, y=0, z=0)}, {"distance": 7, "position": dict(x=7, y=80.4, z=0)},
    {"position": dict(x=6, y=80.4, z=0)}, {"type": "other:creeper"},
])
def test_unqualified_initial_threat_never_delays_escape(case, changes):
    client, initial, _, calls = case
    initial["entities"][0].update(changes)
    with tunnel_work.working(client):
        assert combat.defend_or_flee(client)
    assert calls.count("get_combat_snapshot") == 1
    assert "escape" in calls


@pytest.mark.parametrize("field,changes", [
    ("frame", {"tick": 1}), ("frame", {"tick": 20}), ("frame", {"count": 2}),
    ("frame", {"skipped_count": 1}), ("frame", {"serialization_errors": ["bad"]}),
    ("frame", {"radius": 8}), ("frame", {"success": False}),
    ("player", {"entity_id": 7}), ("player", {"health": 19}), ("player", {"fall_distance": 3}),
    ("player", {"dimension": "minecraft:the_nether"}), ("player", {"on_fire": True}),
    ("mob", {"id": 11}), ("mob", {"uuid": "other"}), ("mob", {"is_aggressive": True}),
    ("mob", {"target_id": 8}), ("mob", {"can_see_player": True}),
    ("mob", {"position": dict(x=9.7, y=80.4, z=0), "distance": 9.7}),
    ("mob", {"velocity": dict(x=-0.15, y=0, z=0)}),
])
def test_stale_damaged_or_changed_second_frame_preserves_evasion(case, field, changes):
    client, _, fresh, calls = case
    {"frame": fresh, "player": fresh["player"], "mob": fresh["entities"][0]}[field].update(changes)
    with tunnel_work.working(client):
        assert combat.defend_or_flee(client)
    assert calls.count("get_combat_snapshot") == 2
    assert "escape" in calls


def test_new_threat_on_recheck_keeps_defense_active(case):
    client, _, fresh, calls = case
    fresh["entities"].append(dict(fresh["entities"][0], id=10, can_see_player=True, distance=4))
    fresh["count"] = 2
    with tunnel_work.working(client):
        assert combat.defend_or_flee(client)
    assert "escape" in calls


def test_death_observed_on_recheck_is_propagated(case):
    client, _, fresh, calls = case
    fresh["player"]["is_dead"] = True
    with tunnel_work.working(client), pytest.raises(PlayerDeathDetected):
        combat.defend_or_flee(client)
    assert "escape" not in calls
