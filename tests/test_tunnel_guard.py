"""Offline regressions for combat in a mined corridor."""

from types import SimpleNamespace

import pytest

from baritone_client.common import combat, combat_melee, combat_ranged, tunnel_guard, tunnel_work
from baritone_client.common.tasks import PlayerDeathDetected
from baritone_client.common.tunnel_travel_defense import CorridorStepDefense


def mob(kind, distance, **extra):
    return dict(id=12, type=f"minecraft:{kind}", health=20, distance=distance,
                can_see_player=True, position=dict(x=distance, y=32, z=0),
                velocity=dict(x=0, y=0, z=0), **extra)


@pytest.fixture
def case(monkeypatch):
    player = dict(entity_id=1, health=20, armor_count=4, food_level=20,
                  is_dead=False, on_fire=False, eyes_in_water=False, dimension="minecraft:overworld", is_on_ground=True,
                  position=dict(x=0, y=32, z=0), block_position=dict(x=0, y=32, z=0),
                  velocity=dict(x=0, y=0, z=0), fall_distance=0)
    frame = dict(snapshot_version=1, tick=3, count=1, skipped_count=0, radius=16,
                 entities=[mob("skeleton", 6)], player=player)
    calls, events = [], []
    replies = {
        "settings": dict(value="false"),
        "get_inventory": dict(inventory=[], offhand=[
            dict(id="minecraft:shield", count=1, damage=5, max_damage=336)]),
        "look_at": dict(yaw=-90, pitch=0),
        "use_item": dict(holding=True, hand="OFF_HAND", active_hand="OFF_HAND",
                         held_item="minecraft:shield", is_using_item=True),
    }

    def dispatch(route, payload):
        calls.append((route, payload))
        response = replies.get(route, {})
        if isinstance(response, Exception):
            raise response
        return response

    def escape(client, threat):
        calls.append(("escape", threat))
        client._last_escape_failure_reason = "no_safe_endpoint"
        return False

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *a, **kw: frame)
    monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *_: False)
    monkeypatch.setattr(combat, "equip_best_weapon", lambda *_: True)
    monkeypatch.setattr(combat, "goto", lambda *a, **kw: pytest.fail("left the tunnel"))
    monkeypatch.setattr(combat, "run_away", escape)
    monkeypatch.setattr(combat, "_relocate_away_from", lambda *a: calls.append(("relocate", {})) or True)
    monkeypatch.setattr(combat.time, "sleep", lambda *_: None)
    monkeypatch.setattr(combat.combat_telemetry, "emit_event",
                        lambda event, **fields: events.append(dict(event=event, **fields)))
    return SimpleNamespace(client=client, calls=calls, events=events, replies=replies, frame=frame,
                           routes=lambda: [name for name, _ in calls])


@pytest.mark.parametrize("change", [
    {}, {"is_aggressive": True}, {"target_id": 1}, {"distance": 7, "position": dict(x=7, y=32, z=0)},
    {"velocity": dict(x=-0.2, y=0, z=0)}, {"is_aggressive": None}, {"type": "minecraft:skeleton"},
])
def test_distant_drowned_cannot_pull_foreground_defense_off_route(case, change):
    target = mob("drowned", 9.9, is_aggressive=False)
    target.update(change)
    case.frame["entities"] = [target]
    guard = CorridorStepDefense(case.client, (0, 32, 0), (1, 32, 0),
                                lambda cell: "minecraft:stone" if cell[1] == 31 else "minecraft:air")
    assert guard() is bool(change)
    assert guard.abort_reason is None
    assert ("escape" in case.routes()) is bool(change)
    assert ("cancel" in case.routes()) is bool(change)
    if not change:
        assert case.client._mcbaratone_defense_runtime.mode is combat.DefenseMode.ALERT
        assert guard.pending is None
    assert "attack_entity" not in case.routes()
    assert not tunnel_guard.active(case.client)


@pytest.mark.parametrize("idle", [True, False])
def test_ambient_defense_cannot_follow_a_target_out_of_reach(case, monkeypatch, idle):
    target = mob("drowned", 3)
    case.frame["entities"] = [target]
    attacks = []

    def strike(*_):
        attacks.append(target["id"])
        target.update(mob("drowned", 9, is_aggressive=not idle))
        return {"attacked": True}

    monkeypatch.setattr(combat_melee, "execute_melee_strike", strike)
    monkeypatch.setattr(combat_melee, "_prepare_combat_shield", lambda *_: False)
    with tunnel_work.working(SimpleNamespace(transport=case.client.transport)):
        assert combat.defend_or_flee(case.client) is not idle
    assert attacks == [12]
    assert ("escape" in case.routes()) is not idle


@pytest.mark.parametrize("distance", [4.5, 6, 9])
def test_skeleton_no_safe_endpoint_faces_and_verifies_the_shield(case, distance):
    case.frame["entities"] = [mob("skeleton", distance)]
    with tunnel_work.working(case.client):
        assert combat.defend_or_flee(case.client)
    assert case.routes().index("escape") < case.routes().index("look_at")
    assert ("look_at", {"x": distance, "y": 33, "z": 0}) in case.calls
    assert ("use_item", {"hand": "OFF_HAND", "duration_ms": 900}) in case.calls
    assert any(e.get("action") == "shield_hold" and e.get("outcome") == "started"
               and e.get("reason") == "tunnel_no_safe_endpoint" for e in case.events)
    assert case.client._mcbaratone_defense_runtime.consecutive_evade_failures == 1


@pytest.mark.parametrize("owner", [12, None])
def test_incoming_arrow_faces_its_source_without_losing_relocation(case, owner):
    arrow = mob("arrow", 4, owner_id=owner)
    arrow.update(id=88, velocity=dict(x=-1, y=0, z=0))
    case.frame.update(entities=[arrow, mob("skeleton", 7)], count=2)
    with tunnel_work.working(case.client):
        assert combat.defend_or_flee(case.client)
        assert combat.defend_or_flee(case.client)
    assert ("look_at", dict(x=7 if owner else 4, y=33, z=0)) in case.calls
    assert case.routes().count("use_item") == 2
    assert case.routes().count("escape") == 2
    assert "relocate" in case.routes()
    assert "attack_entity" not in case.routes()


@pytest.mark.parametrize("route,reply,outcome", [
    ("get_inventory", {}, "shield_unavailable"),
    ("look_at", {"error": "declined"}, "aim_unverified"),
    ("use_item", {"holding": True}, "unverified"),
    ("use_item", RuntimeError("timeout"), "bridge_error"),
])
def test_ambiguous_shield_pulse_is_not_success(case, route, reply, outcome):
    case.replies[route] = reply
    with tunnel_work.working(case.client):
        assert combat.defend_or_flee(case.client)
    assert any(e.get("action") == "shield_hold" and e.get("outcome") == outcome for e in case.events)
    assert case.routes().count("use_item") == int(route == "use_item")


def test_death_interrupts_shield_hold(case):
    case.replies["use_item"] = PlayerDeathDetected("death during use")
    with tunnel_work.working(case.client), pytest.raises(PlayerDeathDetected):
        combat.defend_or_flee(case.client)


def test_escape_still_takes_priority(case, monkeypatch):
    monkeypatch.setattr(combat, "run_away", lambda *_: case.calls.append(("escaped", {})) or True)
    with tunnel_work.working(case.client):
        assert combat.defend_or_flee(case.client)
    assert "escaped" in case.routes()
    assert "use_item" not in case.routes()


def test_safety_refusal_cannot_be_bypassed_by_melee_bow_loop(case, monkeypatch):
    case.frame["entities"] = [mob("skeleton", 9)]
    case.frame["player"]["health"] = 10
    monkeypatch.setattr(combat_ranged, "fire_best_ranged_attack",
                        lambda *_: pytest.fail("low-health shot bypassed policy"))
    with tunnel_work.working(case.client):
        assert combat.defend_or_flee(case.client)
    assert "use_item" in case.routes()


def test_no_shield_pulse_outside_mining(case):
    arrow = mob("arrow", 4)
    arrow["velocity"]["x"] = -1
    case.frame["entities"] = [arrow]
    assert combat.defend_or_flee(case.client)
    assert "escape" in case.routes()
    assert "use_item" not in case.routes()


def test_safe_bounded_shot_stays_available(case, monkeypatch):
    from baritone_client.common import ranged_defense

    monkeypatch.setattr(combat_ranged, "ranged_loadout_ready", lambda *_: True)
    monkeypatch.setattr(combat_ranged, "fire_best_ranged_attack",
                        lambda *_: case.calls.append(("shot", {})) or True)
    monkeypatch.setattr(ranged_defense, "_await_hit", lambda *_: False)
    with tunnel_work.working(case.client):
        assert combat.defend_or_flee(case.client)
    assert case.routes().count("shot") == 1
    assert "escape" not in case.routes()
    assert "use_item" not in case.routes()
