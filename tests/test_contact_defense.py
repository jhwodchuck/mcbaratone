"""Regression for a close attacker left unanswered during escape planning."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.common import combat, combat_melee, contact_defense as policy
from baritone_client.common.tasks import PlayerDeathDetected
from tests.test_airborne_threat_confirmation import snapshot


@pytest.fixture
def fight(monkeypatch):
    frame = snapshot(grounded=True, creeper_changes={
        "uuid": "lower", "distance": 5.5, "position": dict(x=0, y=74.5, z=0),
        "velocity": dict(x=0, y=-.2, z=0),
    })
    frame["player"].update(health=12, is_pathing=False, path_calculating=False, on_fire=False, armor_count=4,
                           eyes_in_water=False, attack_cooldown=1, is_using_item=False, is_blocking=False)
    mob = dict(id=8, uuid="close", type="minecraft:spider", distance=1.8, health=6,
               can_see_player=True, is_aggressive=True, velocity=dict(x=0, y=0, z=0),
               position=dict(x=1.8, y=80, z=0))
    frame["entities"].append(mob)
    frame["count"] = 2
    threats = combat.assess_threats(deepcopy(frame["entities"]), frame["player"])
    primary = next(t for t in threats if t.entity_type == "creeper")
    calls = []
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda r, p: calls.append(r)))
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *a, **k: frame)
    monkeypatch.setattr(combat_melee, "execute_melee_strike",
                        lambda c, target, state: calls.append(target["id"]) or {"attacked": True})
    monkeypatch.setattr(policy, "emit_diagnostic", lambda name, **kw: calls.append(kw["outcome"]))
    return SimpleNamespace(frame=frame, client=client, calls=calls, mob=mob, bomb=frame["entities"][0],
                           run=lambda: policy.counter_before_relocation(client, primary, threats))


def test_failed_escape_counters_only_the_attacker_once(fight, monkeypatch):
    monkeypatch.setattr(combat, "run_away", lambda *a: False)
    monkeypatch.setattr(combat, "_relocate_away_from", lambda *a: pytest.fail("relocation"))
    monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *a: False)
    combat._defense_runtime(fight.client).record_evade_result(42, False)
    assert combat.defend_or_flee(fight.client)
    assert fight.calls[-2:] == [8, "swing"]
    assert fight.calls.count(8) == 1


@pytest.mark.parametrize("field, change", [
    ("bomb", {"can_see_player": True}), ("bomb", {"is_aggressive": True}),
    ("bomb", {"target_id": 99}), ("bomb", {"velocity": dict(x=0, y=.3, z=0)}),
    ("bomb", {"position": dict(x=5.5, y=80, z=0)}), ("bomb", {"uuid": "changed"}),
    ("mob", {"type": "minecraft:creeper"}), ("mob", {"uuid": "changed"}),
    ("mob", {"can_see_player": False}), ("mob", {"health": 0}),
    ("mob", {"distance": 3.5}), ("frame", {"skipped_count": 1}),
    ("frame", {"complete": False}), ("player", {"is_blocking": True}),
    ("player", {"attack_cooldown": .5}), ("player", {"on_fire": True}), ("player", {"path_calculating": True}),
])
def test_only_verified_contact_may_delay_relocation(fight, field, change):
    (fight.frame["player"] if field == "player" else getattr(fight, field)).update(change)
    assert not fight.run()
    assert fight.calls == ["unverified"]


def test_death_wins(fight):
    fight.frame["player"]["is_dead"] = True
    with pytest.raises(PlayerDeathDetected):
        fight.run()


@pytest.mark.parametrize("kind", ["spider", "zombie"])
def test_first_swing_then_shield_against_lone_contact(fight, monkeypatch, kind):
    fight.mob["type"] = "minecraft:" + kind
    fight.frame.update(entities=[fight.mob], count=1)
    monkeypatch.setattr(combat_melee.time, "sleep", lambda *_: None)

    def shield(*args):
        fight.calls.append("shield")
        fight.mob["health"] = 0
        return False

    monkeypatch.setattr(combat_melee, "_prepare_combat_shield", shield)
    assert combat.safe_combat(fight.client, 8, purpose="hostile_defense", target_metadata=fight.mob)
    assert [v for v in fight.calls if v in (8, "shield")][:2] == [8, "shield"]


def test_one_counter_per_encounter(fight):
    assert fight.run()
    assert not fight.run()
    assert fight.calls == [8, "swing", "already_used"]
    combat._defense_runtime(fight.client).transition(combat.DefenseMode.CLEAR, "clear")
    assert fight.run()


@pytest.mark.parametrize("error", [RuntimeError("target disappeared"), PlayerDeathDetected("dead")])
def test_strike_error(fight, monkeypatch, error):
    def fail(*args):
        raise error

    monkeypatch.setattr(combat_melee, "execute_melee_strike", fail)
    if isinstance(error, PlayerDeathDetected):
        with pytest.raises(PlayerDeathDetected):
            fight.run()
    else:
        assert not fight.run()
        assert fight.calls == ["strike_error"]


@pytest.mark.parametrize("other, stationary, expected", [
    ("zombie", True, True), ("spider", True, True), ("zombie", False, False),
    ("skeleton", True, False), ("creeper", True, False),
])
def test_swarm_opening_only_when_cornered(fight, other, stationary, expected):
    from baritone_client.common.combat_intent import CombatIntent, combat_intent
    from baritone_client.common.stationary_defense import fight_without_pursuit

    fight.bomb.update(type="minecraft:" + other, is_aggressive=True, can_see_player=True,
                      distance=2, position=dict(x=2, y=80, z=0))
    with combat_intent(fight.client, CombatIntent.for_target(8, purpose="hostile_defense")):
        def ready(client, target):
            return policy.strike_first(client, fight.frame, target)

        if stationary:
            assert fight_without_pursuit(fight.client, ready, fight.mob) is expected
        else:
            assert ready(fight.client, fight.mob) is expected


@pytest.mark.parametrize("wrapped", [True, False])
def test_already_selected_sword_needs_only_one_read(wrapped):
    item = dict(id="minecraft:stone_sword", count=1, damage=7, max_damage=131, slot=3)
    data = dict(snapshot_valid=True, inventory=[item], selected_slot=3)
    calls = []

    def dispatch(route, payload):
        calls.append(route)
        return {"data": data} if wrapped else data

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert combat.equip_best_weapon(client, "minecraft:zombie")
    assert calls == ["get_inventory"]
    data["snapshot_valid"] = False
    assert not combat.equip_best_weapon(client, "minecraft:zombie")
    data["snapshot_valid"] = True
    data["selected_slot"] = 1
    assert not combat.equip_best_weapon(client, "minecraft:zombie")
    assert "select_slot" in calls


@pytest.mark.parametrize("failure", ["status", "complete", "duplicate", "count"])
@pytest.mark.parametrize("bad_read", [1, 2, 3])
def test_invalid_selection_evidence_fails_closed(failure, bad_read):
    reads = []

    def dispatch(route, payload):
        if route != "get_inventory":
            return {}
        reads.append(route)
        sword = dict(id="minecraft:stone_sword", count=1, damage=7, max_damage=131, slot=3)
        data = dict(snapshot_valid=True, inventory=[sword], selected_slot=3 if len(reads) == 3 else 1)
        if len(reads) == bad_read:
            if failure == "duplicate":
                data["inventory"].append(dict(id="minecraft:dirt", count=1, slot=3))
            elif failure == "count":
                sword["count"] = True
            elif failure == "status":
                return dict(data=data, status="error")
            else:
                data["complete"] = False
        return data

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert not combat.equip_best_weapon(client)
    assert len(reads) == bad_read
