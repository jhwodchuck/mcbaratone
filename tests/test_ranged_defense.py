"""Evade-only threats are shot instead of fled, when that is safe."""

from types import SimpleNamespace

import pytest

import baritone_client.common.combat as combat
import baritone_client.common.combat_ranged as combat_ranged
import baritone_client.common.kill_drops as kill_drops
import baritone_client.common.ranged_defense as ranged
from baritone_client.common.defense import DefenseRuntime
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

STATE = {"health": 20.0, "armor_count": 4, "block_position": {"x": 0, "y": 64, "z": 0}}


def _threat(kind="skeleton", distance=12.0, see=True, entity_id=7):
    entity = {"id": entity_id, "type": f"minecraft:{kind}", "distance": distance, "health": 20.0,
              "position": {"x": distance, "y": 64, "z": 0}, "can_see_player": see}
    return SimpleNamespace(entity_type=kind, distance=distance, entity=entity)


@pytest.mark.parametrize("threat,others,state,reason", [
    (_threat(), [], STATE, ""),
    (_threat("hoglin"), [], STATE, "not a bow target"),
    (_threat(distance=3.9), [], STATE, "out of bow range"),
    (_threat(distance=ranged.MAX_RANGE + 0.1), [], STATE, "out of bow range"),
    (_threat("creeper", 9.9), [], STATE, "out of bow range"),
    (_threat("creeper", 10.0), [], STATE, ""),
    (_threat("blaze", 12.0), [], STATE, ""),
    (_threat("blaze", 4.0), [], STATE, ""),
    (_threat("blaze", 3.9), [], STATE, "out of bow range"),
    (_threat("ghast", 12.0), [], STATE, ""),
    (_threat("ghast", 9.0), [], STATE, "out of bow range"),
    (_threat("ghast", 12.0), [_threat("zombie", 6.0)], STATE, "flying target is not isolated"),
    (_threat("blaze", 12.0), [], dict(STATE, eyes_in_water=True), "underwater"),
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
    world = SimpleNamespace(ready=True, entity={"id": 7, "health": 12.0},
                            fired=fired, collected=collected, outcomes=[])
    monkeypatch.setattr(combat_ranged, "ranged_loadout_ready", lambda _c: world.ready)
    monkeypatch.setattr(combat_ranged, "fire_best_ranged_attack",
                        lambda _c, target: fired.append(target["id"]) or True)
    monkeypatch.setattr(combat_ranged, "ranged_attack_in_flight", lambda _c: False)
    world.transport = SimpleNamespace(dispatch=lambda *_a: {
        "entities": [world.entity] if world.entity else [], "skipped_count": 0,
    })
    monkeypatch.setattr(combat.combat_telemetry, "record_combat_action",
                        lambda _c, _action, **fields: world.outcomes.append(fields["outcome"]))
    monkeypatch.setattr(kill_drops, "collect_kill_drops",
                        lambda _c, spot: collected.append(spot) or 1)
    return world


def _shoot(bow, client, threat=None):
    client.transport = getattr(client, "transport", bow.transport)
    threat = threat or _threat()
    return ranged.shoot_instead_of_evading(
        client, SimpleNamespace(primary=threat), [threat], STATE, sleep=lambda _s: None)


def test_a_safe_shot_spends_the_tick_and_a_kill_collects_drops(bow):
    client = SimpleNamespace()
    assert _shoot(bow, client) and bow.fired == [7] and bow.collected == []
    bow.entity = {"id": 7, "health": 0.0, "position": {"x": 14.0, "y": 64, "z": 0}}
    assert _shoot(bow, client) and bow.fired == [7, 7]
    assert bow.collected == [{"x": 14.0, "y": 64, "z": 0}]
    assert bow.outcomes == ["damage_observed", "target_dead"]


def test_airborne_ranged_threat_never_starts_loot_pursuit(bow):
    bow.entity = {"id": 7, "health": 0}
    assert _shoot(bow, SimpleNamespace(), _threat("blaze", 12.0))
    assert bow.outcomes == ["target_dead"]
    assert bow.collected == []


@pytest.mark.parametrize("entity,outcome", [
    (None, "target_disappeared"),
    ({"id": 7, "health": None}, "unknown"),
    ({"id": 7, "health": float("nan")}, "unknown"),
    ({"id": 7, "health": False}, "unknown"),
    ({"id": 7, "health": 20.0}, "no_damage"),
])
def test_unverified_shots_do_not_collect_loot_and_limit_retries(bow, entity, outcome):
    bow.entity = entity
    client = SimpleNamespace()
    for _ in range(ranged.MAX_SHOTS_WITHOUT_PROGRESS):
        assert _shoot(bow, client)
    assert not _shoot(bow, client)
    assert bow.outcomes == [outcome] * ranged.MAX_SHOTS_WITHOUT_PROGRESS
    assert bow.collected == []


def test_reused_entity_id_cannot_confirm_death(bow):
    threat = _threat()
    threat.entity["uuid"] = "original"
    bow.entity = {"id": 7, "uuid": "replacement", "health": 0}
    assert _shoot(bow, SimpleNamespace(), threat)
    assert bow.outcomes == ["target_disappeared"]
    assert bow.collected == []


@pytest.mark.parametrize("reply", [
    {},
    {"entities": None},
    {"entities": []},
    {"entities": [], "skipped_count": 1},
    {"entities": [{"id": 7, "health": 0}], "skipped_count": 1},
    {"entities": [], "skipped_count": 0, "serialization_errors": [{"id": 7}]},
    {"entities": [None], "skipped_count": 0},
    {"entities": [], "skipped_count": 0, "count": 1},
])
def test_incomplete_post_shot_query_is_unknown(bow, reply):
    bow.transport.dispatch = lambda *_args: reply
    assert _shoot(bow, SimpleNamespace())
    assert bow.outcomes == ["unknown"]
    assert bow.collected == []


def test_failed_post_shot_query_is_unknown(bow):
    def fail_query(command, params):
        assert (command, params) == ("get_entities", {"radius": 48})
        raise OSError("bridge unavailable")

    bow.transport.dispatch = fail_query
    assert _shoot(bow, SimpleNamespace())
    assert bow.outcomes == ["unknown"]
    assert bow.collected == []


@pytest.mark.parametrize("signal", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_post_shot_query_propagates_recovery_signals(bow, signal):
    def fail_query(*_args):
        raise signal("recovery required")

    bow.transport.dispatch = fail_query
    with pytest.raises(signal):
        _shoot(bow, SimpleNamespace())
    assert bow.collected == []


def test_no_bow_or_a_refused_shot_falls_back_to_evading(bow, monkeypatch):
    bow.ready = False
    assert not _shoot(bow, SimpleNamespace()) and bow.fired == []
    bow.ready = True
    monkeypatch.setattr(combat_ranged, "fire_best_ranged_attack", lambda *_a: False)
    assert not _shoot(bow, SimpleNamespace())


def test_ranged_preflight_and_ambiguous_dispatch_are_distinct(bow, monkeypatch):
    client = SimpleNamespace(transport=bow.transport)
    primary = _threat()
    decision = SimpleNamespace(primary=primary)
    args = (client, decision, [primary], STATE)
    bow.ready = False
    assert ranged.try_ranged_defense(*args) is False
    bow.ready = True
    monkeypatch.setattr(combat_ranged, "fire_best_ranged_attack", lambda *_a: False)
    for _ in range(ranged.MAX_SHOTS_WITHOUT_PROGRESS):
        assert ranged.try_ranged_defense(*args) is None
    assert ranged.try_ranged_defense(*args) is False


def test_ranged_prefers_measured_bow_and_preserves_legacy_fallback():
    legacy = {"id": "minecraft:bow", "count": 1, "slot": 0}
    measured = dict(legacy, slot=1, max_damage=384, damage=4)
    arrow = {"id": "minecraft:arrow", "count": 1, "slot": 2}
    choose = combat_ranged._find_ranged_item
    assert choose([legacy, measured, arrow], allow_throwables=False)[0] == measured
    assert choose([legacy, arrow], allow_throwables=False)[0] == legacy


def test_each_target_gets_a_bounded_number_of_arrows(bow):
    client = SimpleNamespace()
    for _ in range(ranged.MAX_ARROWS_PER_TARGET):
        assert _shoot(bow, client)
    assert not _shoot(bow, client)
    assert _shoot(bow, client, _threat(entity_id=9))
    assert len(bow.fired) == ranged.MAX_ARROWS_PER_TARGET + 1


def test_unsafe_target_is_never_shot(bow):
    assert not _shoot(bow, SimpleNamespace(), _threat(see=False))
    assert bow.fired == []


def _defend(monkeypatch, shoot_result):
    fled, shots = [], []
    monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *_a: False)
    monkeypatch.setattr(combat, "run_away", lambda _c, threat: fled.append(threat["id"]) or True)
    monkeypatch.setattr(ranged, "try_ranged_defense",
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


# --- blazes from cover (live A1 2026-12-16) -----------------------------------
# Blazes were evade-only; with no terrain-safe escape in the fortress the bot
# meleed in place and died ten times without a rod.


def test_a_blaze_is_a_bow_target():
    threat = _threat("blaze", 8.0)
    assert ranged.shot_allowed(threat, [threat], STATE) == ""


def _here_client(bow, health=20.0):
    def dispatch(route, _payload):
        if route == "get_state":
            return dict(STATE, health=health)
        return {"entities": [bow.entity] if bow.entity else [], "skipped_count": 0}
    return SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))


def _blaze(distance=10.0, see=True):
    return dict(_threat("blaze", distance, see).entity)


def test_shoot_from_here_kills_a_blaze_without_moving(bow):
    bow.entity = dict(_blaze(), health=10.0)
    client = _here_client(bow)
    kills = iter([dict(_blaze(), health=10.0), dict(_blaze(), health=0.0)])

    def dispatch(route, _payload):
        if route == "get_state":
            return STATE
        bow.entity = next(kills)
        return {"entities": [bow.entity], "skipped_count": 0}

    client.transport.dispatch = dispatch
    assert ranged.shoot_from_here(client, _blaze(), STATE, sleep=lambda _s: None)
    assert bow.fired == [7, 7]
    assert bow.outcomes == ["damage_observed", "target_dead"]


@pytest.mark.parametrize("target, state", [
    (_blaze(distance=3.0), STATE),
    (_blaze(see=False), STATE),
    (_blaze(), dict(STATE, health=13.0)),
    (_blaze(), dict(STATE, armor_count=2)),
    (dict(_threat("hoglin").entity), STATE),
])
def test_shoot_from_here_never_fires_unsafely(bow, target, state):
    assert not ranged.shoot_from_here(_here_client(bow), target, state, sleep=lambda _s: None)
    assert bow.fired == []


def test_shoot_from_here_needs_a_bow(bow):
    bow.ready = False
    assert not ranged.shoot_from_here(_here_client(bow), _blaze(), STATE, sleep=lambda _s: None)
    assert bow.fired == []


def test_shoot_from_here_gives_up_without_progress(bow):
    bow.entity = dict(_blaze(), health=20.0)
    assert not ranged.shoot_from_here(_here_client(bow), dict(_blaze(), health=20.0), STATE,
                                      sleep=lambda _s: None)
    assert len(bow.fired) == ranged.MAX_SHOTS_WITHOUT_PROGRESS


def test_shoot_from_here_stops_when_health_drops(bow):
    bow.entity = dict(_blaze(), health=15.0)
    assert not ranged.shoot_from_here(_here_client(bow, health=10.0), dict(_blaze(), health=20.0),
                                      STATE, sleep=lambda _s: None)
    assert bow.fired == [7]
