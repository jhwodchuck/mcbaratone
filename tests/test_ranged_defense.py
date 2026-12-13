"""Evade-only threats are shot instead of fled, when that is safe."""

from types import SimpleNamespace

import pytest

import baritone_client.common.combat as combat
import baritone_client.common.combat_ranged as combat_ranged
import baritone_client.common.kill_drops as kill_drops
import baritone_client.common.ranged_defense as ranged
from baritone_client.common.defense import DefenseRuntime

STATE = {"health": 20.0, "armor_count": 4, "block_position": {"x": 0, "y": 64, "z": 0}}


def _threat(kind="skeleton", distance=12.0, see=True, entity_id=7):
    entity = {"id": entity_id, "type": f"minecraft:{kind}", "distance": distance,
              "position": {"x": distance, "y": 64, "z": 0}, "can_see_player": see}
    return SimpleNamespace(entity_type=kind, distance=distance, entity=entity)


@pytest.mark.parametrize("threat,others,state,reason", [
    (_threat(), [], STATE, ""),
    (_threat("hoglin"), [], STATE, "not a bow target"),
    (_threat(distance=3.9), [], STATE, "out of bow range"),
    (_threat(distance=ranged.MAX_RANGE + 0.1), [], STATE, "out of bow range"),
    (_threat("creeper", 9.9), [], STATE, "out of bow range"),
    (_threat("creeper", 10.0), [], STATE, ""),
    (_threat(see=False), [], STATE, "no line of sight"),
    (_threat(see=None), [], STATE, "no line of sight"),
    (_threat(), [], dict(STATE, health=13.9), "health too low"),
    (_threat(), [], dict(STATE, armor_count=3), "armour incomplete"),
    (_threat(), [_threat("zombie", 6.0), _threat("zombie", 9.0)], STATE, "too many hostiles"),
    (_threat(), [_threat("zombie", 6.0), _threat("arrow", 2.0), _threat("zombie", 17.0)], STATE, ""),
])
def test_shooting_needs_range_sight_health_armour_and_a_small_crowd(threat, others, state, reason):
    assert ranged.shot_allowed(threat, [threat, *others], state) == reason


@pytest.fixture
def bow(monkeypatch):
    fired, collected = [], []
    world = SimpleNamespace(ready=True, alive=True, fired=fired, collected=collected)
    monkeypatch.setattr(combat_ranged, "ranged_loadout_ready", lambda _c: world.ready)
    monkeypatch.setattr(combat_ranged, "fire_best_ranged_attack",
                        lambda _c, target: fired.append(target["id"]) or True)
    monkeypatch.setattr(combat_ranged, "ranged_attack_in_flight", lambda _c: False)
    monkeypatch.setattr(combat, "get_nearby_entities", lambda *_a, **_k: (
        [{"id": 7, "health": 12.0}] if world.alive else [{"id": 8, "health": 20.0}]))
    monkeypatch.setattr(kill_drops, "collect_kill_drops",
                        lambda _c, spot: collected.append(spot) or 1)
    return world


def _shoot(client, threat=None):
    threat = threat or _threat()
    return ranged.shoot_instead_of_evading(
        client, SimpleNamespace(primary=threat), [threat], STATE, sleep=lambda _s: None)


def test_a_safe_shot_spends_the_tick_and_a_kill_collects_drops(bow):
    client = SimpleNamespace()
    assert _shoot(client) and bow.fired == [7] and bow.collected == []
    bow.alive = False
    assert _shoot(client) and bow.fired == [7, 7]
    assert bow.collected == [{"x": 12.0, "y": 64, "z": 0}]


def test_no_bow_or_a_refused_shot_falls_back_to_evading(bow, monkeypatch):
    bow.ready = False
    assert not _shoot(SimpleNamespace()) and bow.fired == []
    bow.ready = True
    monkeypatch.setattr(combat_ranged, "fire_best_ranged_attack", lambda *_a: False)
    assert not _shoot(SimpleNamespace())


def test_each_target_gets_a_bounded_number_of_arrows(bow):
    client = SimpleNamespace()
    for _ in range(ranged.MAX_ARROWS_PER_TARGET):
        assert _shoot(client)
    assert not _shoot(client)
    assert _shoot(client, _threat(entity_id=9))
    assert len(bow.fired) == ranged.MAX_ARROWS_PER_TARGET + 1


def test_unsafe_target_is_never_shot(bow):
    assert not _shoot(SimpleNamespace(), _threat(see=False))
    assert bow.fired == []


def _defend(monkeypatch, shoot_result):
    fled, shots = [], []
    monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *_a: False)
    monkeypatch.setattr(combat, "run_away", lambda _c, threat: fled.append(threat["id"]) or True)
    monkeypatch.setattr(ranged, "shoot_instead_of_evading",
                        lambda _c, decision, _a, _s: shots.append(decision.mode.value) or shoot_result)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a: {}),
                             _mcbaratone_defense_runtime=DefenseRuntime())
    skeleton = dict(_threat(distance=8.0).entity, velocity={"x": 0, "y": 0, "z": 0})
    assert combat.defend_or_flee(client, observed_snapshot={"player": dict(STATE), "entities": [skeleton]})
    return fled, shots


def test_defence_shoots_before_it_flees(monkeypatch):
    assert _defend(monkeypatch, True) == ([], ["evade"])


def test_defence_still_flees_when_it_cannot_shoot(monkeypatch):
    assert _defend(monkeypatch, False) == ([7], ["evade"])
