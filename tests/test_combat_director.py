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
    return ThreatAssessment({"id": 3}, "skeleton", 8, 0, 10, AttackStyle.RANGED, True)


def _snapshot(player, enemy, *, skipped=0):
    return {
        "snapshot_version": 1, "tick": 10, "count": 1, "skipped_count": skipped,
        "player": player, "entities": [enemy.entity],
    }


def test_positioning_is_bounded_per_observed_attacker(monkeypatch):
    client = SimpleNamespace()
    enemy = _skeleton()
    decision = DefenseDecision(DefenseMode.EVADE, "test", enemy)
    state = {"health": 20}
    snapshot = _snapshot(state, enemy)
    choices = []
    events = []
    monkeypatch.setattr(ranged_defense, "try_ranged_defense", lambda *_: choices.append("ranged") or False)
    monkeypatch.setattr(tactical_positioning, "cover", lambda *_: choices.append("cover") or True)
    monkeypatch.setattr(tactical_guard, "try_shield_guard", lambda *_: choices.append("shield_guard") or False)
    monkeypatch.setattr(combat_director, "record_combat_action", lambda _, action, **fields: events.append((action, fields)))

    def choose():
        return combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)

    assert choose()
    assert choose()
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
    ("health", "changes"),
    [(11, {}), (float("nan"), {}), (20, {"skipped_count": 1}),
     (20, {"snapshot_version": 0}), (20, {"count": 2})],
)
def test_positioning_is_skipped_without_valid_survival_evidence(monkeypatch, health, changes):
    client = SimpleNamespace()
    enemy = _skeleton()
    decision = DefenseDecision(DefenseMode.EVADE, "test", enemy)
    state = {"health": health}
    snapshot = {**_snapshot(state, enemy), **changes}
    monkeypatch.setattr(ranged_defense, "try_ranged_defense", lambda *_: False)
    monkeypatch.setattr(combat_director, "record_combat_action", lambda *_a, **_kw: None)

    def unexpected(*_args):
        pytest.fail("positioning requires complete observations and safe health")

    monkeypatch.setattr(tactical_positioning, "cover", unexpected)
    monkeypatch.setattr(tactical_guard, "try_shield_guard", unexpected)
    assert not combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)


def test_positioning_decline_defers_fallback_until_next_observation(monkeypatch):
    client = SimpleNamespace()
    enemy = _skeleton()
    decision = DefenseDecision(DefenseMode.EVADE, "test", enemy)
    state = {"health": 20}
    snapshot = _snapshot(state, enemy)
    attempted = []
    events = []
    monkeypatch.setattr(combat_director, "record_combat_action", lambda _, action, **fields: events.append(fields))
    monkeypatch.setattr(ranged_defense, "try_ranged_defense", lambda *_: False)
    monkeypatch.setattr(tactical_positioning, "cover", lambda *_: attempted.append("cover") or False)
    monkeypatch.setattr(tactical_guard, "try_shield_guard", lambda *_: attempted.append("guard") or True)

    assert combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)
    assert attempted == ["cover"]
    assert events[-1]["outcome"] == "unverified"
    assert combat_director.try_evade_alternatives(client, decision, [enemy], state, snapshot)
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
    state = {"health": 20}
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
