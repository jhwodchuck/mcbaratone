from types import SimpleNamespace

import pytest

from baritone_client.common import combat_melee, tactical_guard
from baritone_client.common.defense import DefenseDecision, DefenseMode, assess_threats
from baritone_client.common.tasks import PlayerDeathDetected


PLAYER = {
    "health": 20, "armor_count": 4, "is_on_ground": True, "is_using_item": False,
    "position": {"x": 0, "y": 64, "z": 0}, "dimension": "minecraft:overworld",
    "entity_uuid": "player", "entity_id": 1,
    "world_identity": {"dimension_context": "minecraft:overworld", "scope": "multiplayer",
                       "version": 1, "server_address": "example.invalid"},
}
ARROW = {
    "id": 12, "type": "minecraft:arrow", "owner_type": "minecraft:skeleton", "owner_id": 13,
    "position": {"x": 12, "y": 64.9, "z": 0}, "velocity": {"x": -1, "y": 0, "z": 0},
    "distance": 12,
}
HOLD = {
    "holding": True, "hand": "OFF_HAND", "active_hand": "OFF_HAND",
    "held_item": "minecraft:shield", "is_using_item": True,
}


def _snapshot(*entities, tick=10, player=PLAYER, skipped=0):
    return {"player": player, "entities": list(entities), "tick": tick,
            "snapshot_version": 1, "skipped_count": skipped, "count": len(entities)}


@pytest.fixture
def guard(monkeypatch):
    context = SimpleNamespace(
        snapshot=_snapshot(ARROW), after=_snapshot(tick=30), hold=HOLD, calls=[],
        faced={"yaw": 90, "pitch": 0},
    )

    def dispatch(command, params):
        context.calls.append((command, params))
        if command == "get_combat_snapshot":
            return context.after if context.held else context.snapshot
        if isinstance(context.faced, Exception):
            raise context.faced
        return context.faced

    def hold(_client, duration, *, hand):
        context.calls.append(("use_item", (duration, hand)))
        context.held = True
        return context.hold

    def run(entity=ARROW):
        context.held = False
        client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
        assessments = assess_threats([entity], PLAYER)
        decision = DefenseDecision(DefenseMode.EVADE, "threat", assessments[0])
        return tactical_guard.try_shield_guard(
            client, decision, assessments, PLAYER, _snapshot(entity),
        )

    monkeypatch.setattr(tactical_guard, "expedition_shield_status", lambda _: (True, None, 1))
    monkeypatch.setattr(tactical_guard, "dispatch_held_item_use", hold)
    context.run = run
    return context


def test_guard_faces_intercepting_projectile_and_verifies_use(guard):
    assert guard.run() is True
    assert guard.calls == [
        ("get_combat_snapshot", {"radius": 24}),
        ("look_at", {"x": 12, "y": 64.9, "z": 0}),
        ("use_item", (900, "OFF_HAND")),
        ("get_combat_snapshot", {"radius": 24}),
    ]


def test_guard_rejects_projectile_that_misses_player(guard):
    glancing = dict(ARROW, velocity={"x": -1, "y": 0, "z": 0.2})
    assert not guard.run(glancing)
    assert guard.calls == []


def test_guard_rejects_partial_observation(guard):
    guard.snapshot = _snapshot(ARROW, skipped=1)
    assert guard.run() is False
    assert [command for command, _ in guard.calls] == ["get_combat_snapshot"]


def test_guard_handles_one_close_melee_target_but_yields_to_explosive_threat(guard):
    zombie = {"id": 9, "type": "minecraft:zombie", "is_aggressive": True,
              "can_see_player": True, "position": {"x": 2, "y": 64, "z": 0}, "distance": 2}
    guard.snapshot = _snapshot(zombie)
    assert guard.run(zombie)
    creeper = {"id": 8, "type": "minecraft:creeper", "distance": 8}
    guard.after = _snapshot(zombie, creeper, tick=30)
    assert not guard.run(zombie)


def test_guard_falls_back_when_hit_or_wrong_hand(guard):
    guard.after = _snapshot(tick=20, player=dict(PLAYER, health=19))
    assert guard.run() is None
    guard.after = _snapshot(tick=20)
    guard.hold = dict(HOLD, active_hand="MAIN_HAND")
    assert guard.run() is None


@pytest.mark.parametrize("faced", [{"error": "declined"}, OSError("response lost")])
def test_guard_aim_dispatch_with_unverified_result_consumes_the_tick(guard, faced):
    guard.faced = faced
    assert guard.run() is None
    assert [command for command, _ in guard.calls] == ["get_combat_snapshot", "look_at"]


def test_guard_rejects_changed_player_scope_and_same_post_action_tick(guard):
    guard.snapshot = _snapshot(ARROW, player=dict(PLAYER, entity_id=14))
    assert not guard.run()
    assert [command for command, _ in guard.calls] == ["get_combat_snapshot"]
    guard.snapshot = _snapshot(ARROW, tick=30)
    guard.after = _snapshot(tick=30)
    assert not guard.run()


def test_guard_propagates_observed_death(guard):
    guard.after = _snapshot(tick=20, player=dict(PLAYER, health=0))
    with pytest.raises(PlayerDeathDetected):
        guard.run()


def test_shielded_blaze_requires_complete_observation_and_durable_shield(monkeypatch):
    from baritone_client.common import combat_loadout, inventory

    monkeypatch.setattr(inventory, "has_durable_full_armor", lambda *_a, **_k: True)
    shield = [True]
    monkeypatch.setattr(combat_loadout, "expedition_shield_status", lambda _: (shield[0], None, 1))
    blaze = {"id": 7, "type": "minecraft:blaze", "distance": 5}
    extra = {"id": 8, "type": "minecraft:zombie", "distance": 8}
    client = SimpleNamespace()
    check = combat_melee._shielded_blaze_allowed
    assert check(client, _snapshot(blaze), 7)
    assert not check(client, _snapshot(blaze, extra), 7)
    assert not check(client, _snapshot(blaze, player=dict(PLAYER, health=11)), 7)
    assert not check(client, _snapshot(blaze, skipped=1), 7)
    shield[0] = False
    assert not check(client, _snapshot(blaze), 7)


@pytest.mark.parametrize("change", [
    {"complete": False}, {"snapshot_valid": False}, {"success": False},
    {"snapshot_version": True}, {"count": True}, {"entities": [ARROW, ARROW], "count": 2},
])
def test_guard_rejects_ambiguous_snapshots(guard, change):
    guard.snapshot.update(change)
    assert guard.run() is False
    assert [command for command, _ in guard.calls] == ["get_combat_snapshot"]


def test_incomplete_world_identity_cannot_authorize_guard():
    world = dict(PLAYER["world_identity"])
    del world["server_address"]
    assert tactical_guard._player_scope(dict(PLAYER, world_identity=world)) is None
