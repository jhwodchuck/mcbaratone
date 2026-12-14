"""Hostiles that stay put out of reach stop holding the bot (live A1 2026-12-14)."""

from types import SimpleNamespace

from baritone_client.common import combat, standoff
from baritone_client.common.defense import AttackStyle, DefenseDecision, DefenseMode, ThreatAssessment

ME = {"x": -398.5, "y": 67.0, "z": -15.8}
HOLD = standoff.STANDOFF_SECONDS


def _zombie(uid, x=-400.3, y=65.0, z=-22.0, distance=6.5):
    entity = {"uuid": uid, "type": "minecraft:zombie", "position": {"x": x, "y": y, "z": z}}
    return ThreatAssessment(entity, "zombie", distance, 0.0, 50.0, AttackStyle.MELEE, False)


def _state(health=20.0):
    return {"health": health, "position": dict(ME)}


def _evade(threat):
    return DefenseDecision(DefenseMode.EVADE, "multiple threats inside defense radius", threat)


def _client():
    return SimpleNamespace()


def test_a_still_hostile_out_of_reach_is_watched_after_the_hold():
    client, pool = _client(), [_zombie("a"), _zombie("b", z=-22.7), _zombie("c", x=-399.3, z=-21.7)]
    for now in (0.0, 60.0, HOLD - 1):
        decision = standoff.hold_standoff_alert(client, _evade(pool[0]), _state(), pool, now=now)
        assert decision.mode is DefenseMode.EVADE
    decision = standoff.hold_standoff_alert(client, _evade(pool[0]), _state(), pool, now=HOLD)
    assert decision.mode is DefenseMode.ALERT and "standing off" in decision.reason


def test_bobbing_in_place_still_counts_as_still_but_walking_does_not():
    client = _client()
    standoff.observe(client, [_zombie("a")], _state(), now=0.0)
    assert standoff.observe(client, [_zombie("a", x=-399.0)], _state(), now=HOLD) == {"a"}
    standoff.observe(client, [_zombie("a", x=-395.0)], _state(), now=HOLD + 1)  # it moved off
    assert standoff.observe(client, [_zombie("a", x=-395.0)], _state(), now=HOLD + 2) == set()


def test_a_hostile_that_comes_close_counts_again_at_once():
    client = _client()
    standoff.observe(client, [_zombie("a")], _state(), now=0.0)
    assert standoff.observe(client, [_zombie("a", distance=standoff.CLOSE)], _state(), now=HOLD) == set()


def test_losing_health_ends_every_standoff():
    client = _client()
    standoff.observe(client, [_zombie("a")], _state(20.0), now=0.0)
    assert standoff.observe(client, [_zombie("a")], _state(20.0), now=HOLD) == {"a"}
    assert standoff.observe(client, [_zombie("a")], _state(19.0), now=HOLD + 1) == set()
    assert standoff.observe(client, [_zombie("a")], _state(20.0), now=HOLD + 2) == set()  # healing is no reset


def test_one_active_hostile_keeps_the_defence_going():
    client, still = _client(), _zombie("a")
    standoff.observe(client, [still], _state(), now=0.0)
    newcomer = _zombie("b", x=-390.0)
    decision = standoff.hold_standoff_alert(client, _evade(newcomer), _state(), [still, newcomer], now=HOLD)
    assert decision.mode is DefenseMode.EVADE


def test_a_hostile_seen_by_only_one_caller_is_not_forgotten_at_once():
    client = _client()
    standoff.observe(client, [_zombie("a")], _state(), now=0.0)
    standoff.observe(client, [], _state(), now=10.0)  # the other caller filtered it out
    assert standoff.observe(client, [_zombie("a")], _state(), now=HOLD) == {"a"}
    standoff.observe(client, [], _state(), now=HOLD + standoff.FORGET_SECONDS + 1)
    assert standoff.observe(client, [_zombie("a")], _state(), now=2 * HOLD) == set()


def test_other_modes_pass_through_untouched():
    client, still = _client(), _zombie("a")
    standoff.observe(client, [still], _state(), now=0.0)
    recover = DefenseDecision(DefenseMode.RECOVER, "recovering", still)
    assert standoff.hold_standoff_alert(client, recover, _state(), [still], now=HOLD) is recover


def test_local_work_stops_counting_a_standing_off_hostile(monkeypatch):
    monkeypatch.setattr(combat, "_threat_can_reach_player", lambda *_a, **_k: True)
    client = _client()
    zombie = {"uuid": "a", "type": "minecraft:zombie", "position": {"x": -400.3, "y": 65.0, "z": -22.0},
              "distance": 6.5}
    state = {"health": 20.0, "position": dict(ME), "block_position": {"x": -399, "y": 67, "z": -16}}
    assert len(standoff.reaching_threats(client, [zombie], state, now=0.0)) == 1
    assert standoff.reaching_threats(client, [zombie], state, now=HOLD) == []


def test_the_defence_tick_uses_the_standoff_hold():
    import inspect

    assert "hold_alerts(client, decision, state, assessments)" in inspect.getsource(combat.defend_or_flee)
