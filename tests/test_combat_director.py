from types import SimpleNamespace

import pytest

from baritone_client.common import (
    combat, combat_director, combat_melee, ranged_defense, tactical_guard, tactical_positioning,
)
from baritone_client.common.combat_director import TacticalStrategy
from baritone_client.common.defense import AttackStyle, DefenseDecision, DefenseMode, ThreatAssessment


@pytest.mark.parametrize(
    ("mode", "shielded", "expected"),
    [
        (DefenseMode.CLEAR, False, TacticalStrategy.WATCH),
        (DefenseMode.ALERT, False, TacticalStrategy.WATCH),
        (DefenseMode.RECOVER, False, TacticalStrategy.RECOVER),
        (DefenseMode.ENGAGE, False, TacticalStrategy.MELEE),
        (DefenseMode.ENGAGE, True, TacticalStrategy.SHIELDED_APPROACH),
        (DefenseMode.EVADE, False, TacticalStrategy.ESCAPE),
    ],
)
def test_canonical_strategy(mode, shielded, expected):
    assert combat_director.strategy_for(
        DefenseDecision(mode, "test"), shielded_blaze=shielded,
    ) is expected


def _skeleton():
    target = {"id": 3, "uuid": "skeleton-3", "can_see_player": True}
    return ThreatAssessment(target, "skeleton", 8, 0, 10, AttackStyle.RANGED, True)


def _player(health=20, *, grounded=True, on_fire=False, eyes_in_water=False):
    dimension = "minecraft:overworld"
    return {
        "health": health, "is_on_ground": grounded, "on_fire": on_fire,
        "eyes_in_water": eyes_in_water, "dimension": dimension, "entity_id": 1,
        "entity_uuid": "player-1", "world_identity": {
            "version": 1, "scope": "singleplayer", "seed": 42, "dimension_context": dimension,
        },
    }


def _snapshot(player, enemy, *, skipped=0):
    return {
        "snapshot_version": 1, "tick": 10, "count": 1, "skipped_count": skipped,
        "player": player, "entities": [enemy.entity],
    }


def test_positioning_is_bounded_per_observed_attacker(monkeypatch):
    client = SimpleNamespace()
    enemy = _skeleton()
    decision = DefenseDecision(DefenseMode.EVADE, "test", enemy)
    state = _player()
    snapshot = _snapshot(state, enemy)
    choices = []
    events = []
    monkeypatch.setattr(ranged_defense, "try_ranged_defense", lambda *_: choices.append("ranged") or False)
    monkeypatch.setattr(tactical_positioning, "cover", lambda *_: choices.append("cover") or True)
    monkeypatch.setattr(tactical_guard, "_choose_guard", lambda *_: enemy)
    monkeypatch.setattr(tactical_guard, "try_shield_guard", lambda *_: choices.append("shield_guard") or False)
    monkeypatch.setattr(combat_director, "record_combat_action", lambda _, action, **fields: events.append((action, fields)))

    def choose():
        return combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)

    assert choose()
    assert not choose()
    assert not choose()
    assert choices == ["ranged", "cover", "ranged", "shield_guard", "ranged"]
    assert [(event[1]["strategy"], event[1]["outcome"]) for event in events[:6]] == [
        ("ranged", "selected"), ("ranged", "attempted"), ("ranged", "declined"),
        ("cover", "selected"), ("cover", "attempted"), ("cover", "handled"),
    ]
    combat_director.observe_threats(client, [])
    assert choose()
    assert choices[-2:] == ["ranged", "cover"]


@pytest.mark.parametrize(
    ("state", "changes"),
    [(_player(11), {}), (_player(float("nan")), {}), (_player(), {"skipped_count": 1}),
     (_player(), {"snapshot_version": 0}), (_player(), {"count": 2}),
     (_player(grounded=False), {}), (_player(on_fire=True), {}),
     (_player(eyes_in_water=True), {}),
     ({**_player(), "world_identity": None}, {}),
     (_player(), {"player": {**_player(), "entity_uuid": "different-player"}})],
)
def test_positioning_is_skipped_without_valid_survival_evidence(monkeypatch, state, changes):
    client = SimpleNamespace()
    enemy = _skeleton()
    decision = DefenseDecision(DefenseMode.EVADE, "test", enemy)
    snapshot = {**_snapshot(state, enemy), **changes}
    monkeypatch.setattr(ranged_defense, "try_ranged_defense", lambda *_: False)
    monkeypatch.setattr(combat_director, "record_combat_action", lambda *_a, **_kw: None)

    def unexpected(*_args):
        pytest.fail("positioning requires complete observations and safe health")

    monkeypatch.setattr(tactical_positioning, "cover", unexpected)
    monkeypatch.setattr(tactical_guard, "try_shield_guard", unexpected)
    assert not combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)


@pytest.mark.parametrize("result", [False, None])
def test_positioning_requires_fresh_fallback_only_after_uncertain_action(monkeypatch, result):
    client = SimpleNamespace()
    enemy = _skeleton()
    decision = DefenseDecision(DefenseMode.EVADE, "test", enemy)
    state = _player()
    snapshot = _snapshot(state, enemy)
    attempted = []
    events = []
    monkeypatch.setattr(combat_director, "record_combat_action", lambda _, action, **fields: events.append(fields))
    monkeypatch.setattr(ranged_defense, "try_ranged_defense", lambda *_: False)
    monkeypatch.setattr(tactical_positioning, "cover", lambda *_: attempted.append("cover") or result)
    monkeypatch.setattr(tactical_guard, "_choose_guard", lambda *_: enemy)
    monkeypatch.setattr(tactical_guard, "try_shield_guard", lambda *_: attempted.append("guard") or True)

    assert combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)
    if result is None:
        assert attempted == ["cover"]
        assert events[-1]["outcome"] == "unverified"
        fresh = {**snapshot, "tick": 11}
        assert combat_director.try_evade_alternatives(client, decision, [enemy], state, fresh)
    else:
        assert any(event["strategy"] == "cover" and event["outcome"] == "declined" for event in events)
    assert attempted == ["cover", "guard"]


def test_defensive_blaze_intent_reaches_melee_executor(monkeypatch):
    client = SimpleNamespace(transport=SimpleNamespace())
    calls = []
    monkeypatch.setattr(combat_melee, "execute_safe_combat", lambda *args, **kwargs: calls.append(kwargs) or True)
    blaze = {"id": 44, "type": "minecraft:blaze"}

    assert combat._fight_defensive_target(client, blaze, shielded_blaze=True, no_retreat=True)
    assert combat._fight_defensive_target(client, blaze, no_retreat=True)
    assert calls == [{"shielded_blaze": True}, {}]



def test_unverified_shot_defers_stale_cover(monkeypatch):
    client = SimpleNamespace()
    enemy = _skeleton()
    decision = DefenseDecision(DefenseMode.EVADE, "test", enemy)
    state = _player()
    snapshot = _snapshot(state, enemy)
    outcomes = []
    monkeypatch.setattr(ranged_defense, "try_ranged_defense", lambda *_: None)
    monkeypatch.setattr(combat_director, "record_combat_action", lambda _, action, **fields: outcomes.append(fields["outcome"]))
    cover_attempts = []
    monkeypatch.setattr(tactical_positioning, "cover", lambda *_: cover_attempts.append(True) or True)

    assert combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)
    assert outcomes == ["selected", "attempted", "unverified"]
    assert not cover_attempts
    assert combat_director.try_evade_alternatives(client, decision, [enemy], state, {**snapshot, "tick": 11})
    assert cover_attempts == [True]


@pytest.mark.parametrize("primary_is_contact", [True, False])
def test_contact_threats_bypass_optional_tactics(monkeypatch, primary_is_contact):
    skeleton = _skeleton()
    zombie = ThreatAssessment(
        {"id": 4, "type": "minecraft:zombie", "can_see_player": True},
        "zombie", 2.8, 0, 9, AttackStyle.MELEE, False,
    )
    primary = zombie if primary_is_contact else skeleton
    decision = DefenseDecision(DefenseMode.EVADE, "test", primary)
    state = _player()
    snapshot = {**_snapshot(state, skeleton), "count": 2, "entities": [skeleton.entity, zombie.entity]}
    client = SimpleNamespace()

    def unexpected(*_args):
        pytest.fail("contact threats should bypass optional tactics")

    monkeypatch.setattr(ranged_defense, "try_ranged_defense", unexpected)
    monkeypatch.setattr(tactical_positioning, "cover", unexpected)
    monkeypatch.setattr(tactical_guard, "try_shield_guard", unexpected)
    assert not combat_director.try_evade_alternatives(
        client, decision, [skeleton, zombie], state, snapshot,
    )


def test_guard_window_can_open_later_in_the_same_encounter(monkeypatch):
    client = SimpleNamespace()
    enemy = _skeleton()
    decision = DefenseDecision(DefenseMode.EVADE, "test", enemy)
    state = _player()
    snapshot = _snapshot(state, enemy)
    windows = iter([None, enemy])
    guards = []
    monkeypatch.setattr(ranged_defense, "try_ranged_defense", lambda *_: False)
    monkeypatch.setattr(tactical_positioning, "cover", lambda *_: False)
    monkeypatch.setattr(tactical_guard, "_choose_guard", lambda *_: next(windows))
    monkeypatch.setattr(tactical_guard, "try_shield_guard", lambda *_: guards.append(True) or True)
    monkeypatch.setattr(combat_director, "record_combat_action", lambda *_a, **_kw: None)

    assert not combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)
    assert combat_director.try_evade_alternatives(
        client, decision, [enemy], state, {**snapshot, "tick": 11},
    )
    assert guards == [True]
