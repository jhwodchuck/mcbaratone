from types import SimpleNamespace

import pytest

from baritone_client.automator.automator import EndGameAutomator
from baritone_client.automator.blaze_resupply import pending, request_resupply
from baritone_client.automator.phases import end_game
from baritone_client.automator.state_manager import Phase, StateManager
from baritone_client.common.tasks import PacingHoldRequired, PlayerDeathDetected
from baritone_client.world_identity import WorldIdentity


def controller_session(client, tmp_path, seed=10):
    controller = EndGameAutomator(client, checkpoint_dir=tmp_path, world_seed_override=seed)
    identity = controller._get_current_world_identity()
    controller.state.bind_world_identity(identity)
    return controller.state


@pytest.mark.parametrize("change", [
    None, "address", "missing_address", "reported_seed", "bound_seed", "bound_address",
    "no_override", "stale", "error", "changed_name",
])
def test_dedicated_portal_requires_live_config_and_matching_server(tmp_path, change):
    data = {"server_address": "play.example", "world_name": "test"}
    snapshot = {"dimension": "minecraft:overworld", "world_identity": data}
    reads = []

    def dispatch(route, payload):
        if route == "get_state":
            return snapshot
        assert route == "get_block"
        reads.append(payload)
        return {"loaded": True, "id": "minecraft:end_portal"}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    state = controller_session(client, tmp_path, None if change == "no_override" else 10)
    if change == "stale":
        state = StateManager(tmp_path)
    state.bind_world_identity(WorldIdentity(
        seed=11 if change == "bound_seed" else 10, world_name="test",
        server_address="other.example" if change == "bound_address" else "play.example",
    ))
    state.custom_data.update(stronghold_coords=[110, 220], end_portal=[111, 35, 221])
    state.record_phase_payload(Phase.WORLD_UNLOCK, {"eyes_ready": 12, "stronghold_coords": [110, 220]})
    if change == "address":
        data["server_address"] = "other.example"
    if change == "missing_address":
        data.pop("server_address")
    if change == "reported_seed":
        data["seed"] = 11
    if change == "changed_name":
        data["world_name"] = "different"
    if change == "error":
        snapshot["status"] = "error"
    assert end_game.verified_active_portal(client, state, snapshot) is (change is None)
    assert len(reads) == int(change is None)


@pytest.mark.parametrize("initial", [
    {"server_address": "initial.example"}, {"server_address": "other.example", "seed": 11}, {},
])
def test_later_checkpoint_cannot_pin_another_server(tmp_path, initial):
    snapshot = {"dimension": "minecraft:the_end", "world_identity": initial}
    client = SimpleNamespace(transport=SimpleNamespace(
        dispatch=lambda *_: snapshot, host="other.example",
    ))
    controller = EndGameAutomator(client, checkpoint_dir=tmp_path, world_seed_override=10)
    controller._get_current_world_identity()
    snapshot["world_identity"] = {"server_address": "other.example"}
    controller.state.bind_world_identity(controller._get_current_world_identity())
    assert end_game.WorldUnlockHandler._strong_end_world(controller.state, snapshot) is None


def player_in(dimension, *, health=20):
    def dispatch(route, payload):
        assert route == "get_state"
        return {"dimension": dimension, "health": health, "block_position": {"x": 0, "y": 65, "z": 0}}

    return SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))


def resources():
    return SimpleNamespace(
        refresh_inventory=lambda: None,
        get_summary=lambda: {"inventory": {}},
    )


@pytest.mark.parametrize("dimension", ["the_end", "minecraft:the_end"])
def test_end_resume_skips_entry_but_runs_the_live_end_actions(monkeypatch, tmp_path, dimension):
    handler = end_game.WorldUnlockHandler()
    state = StateManager(tmp_path)
    client = player_in(dimension)
    calls = []
    request_resupply(state, 6)

    def record(step):
        def run(*args, **kwargs):
            calls.append(step)
            return True

        return run

    for step in (
        "_craft_eyes", "_locate_stronghold", "_activate_portal", "_enter_end",
        "_loot_end_city", "_acquire_shulkers", "_grab_elytra", "_return_overworld",
    ):
        monkeypatch.setattr(handler, step, record(step))
    monkeypatch.setattr(end_game, "fight_ender_dragon", record("fight_ender_dragon"))

    assert handler.execute(client, resources(), state).success

    assert calls == [
        "fight_ender_dragon", "_loot_end_city", "_acquire_shulkers",
        "_grab_elytra", "_return_overworld",
    ]
    assert state.custom_data["milestones"] == {"end_entered": True, "dragon_defeated": True}
    assert state.get_phase_payload(Phase.WORLD_UNLOCK)["end_entered"] is True
    assert not pending(state)


def test_end_resume_rechecks_dragon_before_looting(monkeypatch, tmp_path):
    handler = end_game.WorldUnlockHandler()
    state = StateManager(tmp_path)
    state.custom_data["milestones"] = {"dragon_defeated": True}
    client = player_in("minecraft:the_end")
    attempts = []
    monkeypatch.setattr(end_game, "fight_ender_dragon", lambda c: attempts.append(c) or False)
    monkeypatch.setattr(handler, "_loot_end_city", lambda *_: pytest.fail("loot before verification"))

    result = handler.execute(client, resources(), state)

    assert not result.success
    assert "Kill Ender Dragon" in result.reason
    assert attempts == [client]


@pytest.mark.parametrize("changed", [
    None, "unloaded", "wrong-block", "world", "eyes", "block-error", "block-status", "deactivated", "gear",
])
def test_active_loaded_portal_can_skip_eye_provisioning(monkeypatch, tmp_path, changed):
    handler = end_game.WorldUnlockHandler()
    state = StateManager(tmp_path)
    state.bind_world_identity(WorldIdentity(seed=10, world_name="offline fixture", server_address="host"))
    state.custom_data["stronghold_coords"] = [110, 220]
    state.custom_data["end_portal"] = [111, 35, 221]
    state.record_phase_payload(Phase.WORLD_UNLOCK, {
        "eyes_ready": 0 if changed == "eyes" else 12, "stronghold_coords": [110, 220],
    })
    inventory = {"minecraft:ender_pearl": 1}
    calls = []
    portal_reads = []
    snapshot = {
        "dimension": "minecraft:overworld", "health": 20,
        "world_identity": {"seed": 11 if changed == "world" else 10, "world_name": "offline fixture"},
    }

    def dispatch(route, payload):
        if route == "get_state":
            return snapshot
        assert route == "get_block"
        assert payload == {"x": 111, "y": 35, "z": 221}
        portal_reads.append(payload)
        active = changed != "wrong-block" and (changed != "deactivated" or len(portal_reads) == 1)
        response = {"data": {
            "id": "minecraft:end_portal" if active else "minecraft:air", "loaded": changed != "unloaded",
        }}
        if changed == "block-error":
            response["error"] = "failed read"
        if changed == "block-status":
            response["data"]["status"] = "error"
        return response

    def withdraw(_, requirements, **kwargs):
        calls.append(requirements)
        inventory["minecraft:ender_pearl"] = requirements["minecraft:ender_pearl"]
        return 1

    def enter(_, *, portal):
        assert portal == [111, 35, 221]
        calls.append("enter")
        snapshot["dimension"] = "minecraft:the_end"
        return True

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(end_game, "count_item", lambda _, item: inventory.get(item, 0))
    monkeypatch.setattr(end_game, "withdraw_required_from_catalog", withdraw)
    monkeypatch.setattr(handler, "_ensure_end_fight_readiness", lambda *_: calls.append("gear") or changed != "gear")
    monkeypatch.setattr(end_game, "enter_end_portal", enter)
    monkeypatch.setattr(end_game, "fight_ender_dragon", lambda _: False)

    should_craft = changed in ("unloaded", "wrong-block", "world", "eyes", "block-error", "block-status")
    if should_craft:
        monkeypatch.setattr(handler, "_craft_eyes", lambda *a, **kw: calls.append(kw) or False)
    else:
        request_resupply(state, 6)
        monkeypatch.setattr(end_game, "service_resupply", lambda *a: pytest.fail("stale resupply"))

    result = handler.execute(client, resources(), state)

    assert not result.success
    if should_craft:
        assert "Craft Eyes of Ender" in result.reason
        assert calls == [{"queue_resupply": True}]
    elif changed in ("deactivated", "gear"):
        assert "Enter The End" in result.reason
        assert calls == [{"minecraft:ender_pearl": 2}, "gear"]
    else:
        assert "Kill Ender Dragon" in result.reason
        assert calls == [{"minecraft:ender_pearl": 2}, "gear", "enter"]
        assert len(portal_reads) == 2
        assert not pending(state)


def test_stale_dimension_on_failed_response_does_not_start_preparation(tmp_path):
    def dispatch(route, payload):
        assert route == "get_state"
        return {"status": "error", "dimension": "minecraft:overworld", "health": 20}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    result = end_game.WorldUnlockHandler().execute(client, resources(), StateManager(tmp_path))

    assert not result.success
    assert "dimension unavailable" in result.reason


@pytest.mark.parametrize("changed", [
    None, "world", "position", "landmark", "exploring", "duplicate", "missing", "gap", "airborne", "too_far",
    "integrated", "integrated_seed", "integrated_name", "integrated_address", "integrated_missing",
    "stale_city", "city_world_changed", "no_city", "dedicated", "dedicated_changed", "dedicated_stale",
])
def test_outer_resume_requires_same_world_position_and_live_gateway(monkeypatch, tmp_path, changed):
    handler = end_game.WorldUnlockHandler()
    state = StateManager(tmp_path)
    snapshot = {
        "dimension": "minecraft:the_end", "health": 20,
        "world_identity": {"seed": 10, "world_name": "offline fixture"},
        "block_position": {"x": 0, "y": 65, "z": 0},
    }
    identity = WorldIdentity.from_state(snapshot)
    state.bind_world_identity(identity)
    gateway = {"x": 1008, "y": 65, "z": 0, "block": "minecraft:end_gateway"}
    calls = []

    def dispatch(route, payload):
        if route == "get_state":
            return snapshot
        assert route == "find_blocks"
        if "minecraft:purpur_block" in payload["blocks"]:
            return {"found": [
                {"x": snapshot["block_position"]["x"] + 24 + n % 5, "y": 65, "z": n // 5,
                 "block": "minecraft:purpur_block"} for n in range(19 if changed == "stale_city" else 20)
            ]}
        if "minecraft:end_stone" in payload["blocks"]:
            return {"found": [
                {"x": 1200 + (0 if changed == "duplicate" else n % 5), "y": 64, "z": n // 5,
                 "block": "minecraft:end_stone"} for n in range(20)
            ]}
        return {"found": [] if changed == "landmark" else [gateway]}

    def traverse(_):
        calls.append("traverse")
        snapshot["block_position"] = {"x": 1000, "y": 65, "z": 0}
        return (80, 65, 0)

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(end_game, "fight_ender_dragon", lambda _: calls.append("fight") or True)
    monkeypatch.setattr(end_game, "traverse_end_gateway", traverse)
    monkeypatch.setattr(end_game, "find_end_city", lambda _: None)

    dedicated = str(changed).startswith("dedicated")
    integrated = str(changed).startswith("integrated")
    if integrated:
        client.transport.host = "localhost"
        client.transport.port = 5511
    if dedicated:
        snapshot["world_identity"] = {"server_address": "play.example"}
    if dedicated or integrated:
        state = controller_session(client, tmp_path, None if integrated else 10)
        identity = state.bound_world_identity

    first = handler.execute(client, resources(), state)

    assert not first.success
    assert "Loot End City" in first.reason
    assert calls == ["fight", "traverse"]
    assert state.custom_data["outer_end_gateway"] == [1000, 65, 0]
    if integrated:
        assert identity.server_address == "localhost:5511"
        state = controller_session(client, tmp_path, None)
    elif dedicated and changed != "dedicated_stale":
        state = controller_session(client, tmp_path)
    else:
        state = StateManager(tmp_path)
    if changed == "integrated_name":
        snapshot["world_identity"]["world_name"] = "other"
    if changed == "integrated_address":
        snapshot["world_identity"]["server_address"] = "other.example"
    if changed == "integrated_missing":
        del snapshot["world_identity"]["world_name"]
    if changed == "dedicated_changed":
        snapshot["world_identity"]["server_address"] = "different.example"
    assert state.load_checkpoint(current_world_identity=identity, allow_legacy_without_identity=False)

    if changed in ("world", "integrated_seed"):
        snapshot["world_identity"]["seed"] = 11
    if changed == "position":
        snapshot["block_position"] = {"x": 0, "y": 65, "z": 0}
    if changed in ("exploring", "duplicate", "airborne", "too_far"):
        snapshot["is_on_ground"] = changed != "airborne"
        snapshot["block_position"]["x"] = 5100 if changed == "too_far" else 1200
    if changed == "missing":
        del snapshot["block_position"]
    if changed == "gap":
        snapshot["block_position"]["x"] = 400

    def search(_, timeout, max_distance):
        assert timeout == 180 and 0 < max_distance <= 512
        if changed == "city_world_changed":
            snapshot["world_identity"]["seed"] = 11
        if changed == "no_city":
            return None
        return (snapshot["block_position"]["x"] + 24, 65, 0)

    monkeypatch.setattr(end_game, "fight_ender_dragon", lambda _: calls.append("fight") or False)
    monkeypatch.setattr(end_game, "find_end_city", search)
    monkeypatch.setattr(end_game, "goto", lambda *_a, **_kw: calls.append("city") or True)
    for step in ("_acquire_shulkers", "_grab_elytra", "_return_overworld"):
        monkeypatch.setattr(handler, step, lambda *_: True)

    retry = handler.execute(client, resources(), state)

    if changed in (None, "exploring", "dedicated", "integrated"):
        assert retry.success
        assert calls == ["fight", "traverse", "city"]
    elif changed == "position":
        assert not retry.success
        assert "Kill Ender Dragon" in retry.reason
        assert calls == ["fight", "traverse", "fight"]
    else:
        assert not retry.success
        if changed in ("stale_city", "city_world_changed", "no_city"):
            assert "Loot End City" in retry.reason
        else:
            assert "resume" in retry.reason
        assert calls == ["fight", "traverse"]
        assert "end_city" not in state.custom_data


@pytest.mark.parametrize("dimension", [None, "minecraft:the_nether", "custom:the_end"])
def test_end_unlock_refuses_unverified_dimension(tmp_path, dimension):
    state = StateManager(tmp_path)

    result = end_game.WorldUnlockHandler().execute(player_in(dimension), resources(), state)

    assert not result.success
    assert "dimension" in result.reason
    assert "milestones" not in state.custom_data


def test_end_resume_raises_for_dead_player(tmp_path):
    state = StateManager(tmp_path)

    with pytest.raises(PlayerDeathDetected):
        end_game.WorldUnlockHandler().execute(
            player_in("minecraft:the_end", health=0), resources(), state,
        )

    assert "milestones" not in state.custom_data


def test_verified_blaze_shortfall_yields_before_hunting(monkeypatch, tmp_path):
    state = StateManager(tmp_path)
    handler = end_game.WorldUnlockHandler()
    inventory = {"minecraft:ender_eye": 3, "minecraft:blaze_powder": 2}
    calls = []

    def withdraw(client, requirements, **kwargs):
        calls.append(requirements)
        inventory["minecraft:blaze_rod"] = 2
        return 1

    monkeypatch.setattr(end_game, "count_item", lambda _, item: inventory.get(item, 0))
    monkeypatch.setattr(end_game, "withdraw_required_from_catalog", withdraw)
    monkeypatch.setattr(end_game, "request_resupply", lambda *args: calls.append(args))
    monkeypatch.setattr(end_game, "hunt_endermen", lambda *a, **kw: pytest.fail("premature hunt"))
    monkeypatch.setattr(handler, "_ensure_combat_readiness", lambda *a: pytest.fail("premature hunt setup"))

    with pytest.raises(PacingHoldRequired, match="2 more blaze rods"):
        handler.execute(player_in("minecraft:overworld"), resources(), state)

    assert calls == [{"minecraft:ender_pearl": 11, "minecraft:blaze_rod": 4}, (state, 4)]


def test_completed_eyes_still_require_round_trip_gateway_pearls(monkeypatch, tmp_path):
    inventory = {"minecraft:ender_eye": 12, "minecraft:ender_pearl": 1}
    targets = []

    def hunt(_, *, target_count, timeout, state):
        targets.append(target_count)
        inventory["minecraft:ender_pearl"] = target_count
        return target_count

    handler = end_game.WorldUnlockHandler()
    monkeypatch.setattr(end_game, "count_item", lambda _, item: inventory.get(item, 0))
    monkeypatch.setattr(end_game, "withdraw_required_from_catalog", lambda *a, **kw: 0)
    monkeypatch.setattr(handler, "_ensure_combat_readiness", lambda *a: True)
    monkeypatch.setattr(end_game, "hunt_endermen", hunt)
    monkeypatch.setattr(end_game, "ensure_supplies", lambda *a, **kw: pytest.fail("unneeded recipe"))

    assert handler._craft_eyes(SimpleNamespace(), StateManager(tmp_path), resources())
    assert targets == [2]


def test_hunt_claim_needs_fresh_inventory_evidence(monkeypatch, tmp_path):
    handler = end_game.WorldUnlockHandler()
    inventory = {"minecraft:blaze_rod": 6}
    monkeypatch.setattr(end_game, "count_item", lambda _, item: inventory.get(item, 0))
    monkeypatch.setattr(end_game, "withdraw_required_from_catalog", lambda *a, **kw: 0)
    monkeypatch.setattr(handler, "_ensure_combat_readiness", lambda *a: True)
    monkeypatch.setattr(end_game, "hunt_endermen", lambda *a, target_count, **kw: target_count)
    monkeypatch.setattr(end_game, "ensure_supplies", lambda *a, **kw: pytest.fail("unverified pearls"))

    assert not handler._craft_eyes(SimpleNamespace(), StateManager(tmp_path), resources())
