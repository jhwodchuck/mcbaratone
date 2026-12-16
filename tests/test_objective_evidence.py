from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from baritone_client.automator import automator as automator_module
from baritone_client.automator.automator import EndGameAutomator

from baritone_client.automator.end_readiness import record_readiness
from baritone_client.automator.objective import Objective, ObjectivePlanner
from baritone_client.automator.progress_control import (
    baseline_objective_evidence,
    objective_evidence_fingerprint,
)
from baritone_client.automator.state_manager import Phase
from baritone_client.common import inventory as field_inventory
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from baritone_client.inventory_evidence import inventory_counts, valid_inventory


def test_readiness_tracks_current_score_without_crediting_recovered_stock():
    state = SimpleNamespace(custom_data={})

    def record(iron, rods, now, completed=()):
        return record_readiness(
            state,
            {"minecraft:iron_ingot": iron, "minecraft:blaze_rod": rods},
            completed=completed,
            known_portal=False,
            now=now,
        )

    assert record(22, 1, 1)["score"] == 0
    assert record(24, 1, 2)["last_progress_at"] == 2
    lost = record(22, 0, 3)
    assert lost["score"] == 0 and lost["last_progress_at"] == 2
    recovered = record(24, 1, 4, completed=(Phase.BASE_CONSTRUCTION,))
    assert recovered["score"] == 1 and recovered["last_progress_at"] == 2
    gained = record(24, 2, 5)
    assert gained["score"] == 1 and gained["last_progress_at"] == 5


def test_legacy_readiness_uses_baseline_that_predates_latest_loss():
    state = SimpleNamespace(custom_data={"end_readiness": {
        "supplies": {"iron": 22},
        "baseline": {"supplies": {"iron": 24}},
        "last_progress_at": 10,
    }})
    result = record_readiness(
        state, {"minecraft:iron_ingot": 24}, completed=(), known_portal=False, now=20
    )
    assert result["score"] == 1
    assert result["last_progress_at"] == 10


class Inventory:
    def __init__(self):
        self.payload = {"inventory": {}}

    def dispatch(self, command, args, timeout):
        assert command == "get_inventory"
        return self.payload


def expedition(phase):
    objective = Objective(phase)
    planner = ObjectivePlanner([objective])
    inventory = Inventory()
    state = SimpleNamespace(
        custom_data={}, inventory_observations={"minecraft:blaze_rod": 64}
    )
    controller = SimpleNamespace(state=state, client=SimpleNamespace(transport=inventory))
    return planner, objective, controller, inventory


def finish(planner, objective, controller, baselined):
    return planner.record_evidence(
        objective, objective_evidence_fingerprint(controller, objective, baselined)
    )


def test_nether_churn_cannot_reset_planner_streak_after_reload():
    planner, objective, controller, inventory = expedition(Phase.NETHER_AND_BLAZE)
    objective.last_evidence = "legacy-global-fingerprint"
    inventory.payload = {"inventory": {"minecraft:iron_ingot": 22}}
    baselined = baseline_objective_evidence(controller, objective)
    inventory.payload["inventory"]["minecraft:iron_ingot"] = 24
    controller.state.custom_data["structures"] = {"shed": "built"}
    assert not finish(planner, objective, controller, baselined)
    assert objective.no_progress_streak == 1

    baselined = baseline_objective_evidence(controller, objective)
    inventory.payload["inventory"]["minecraft:blaze_rod"] = 2
    assert finish(planner, objective, controller, baselined)
    assert objective.no_progress_streak == 0

    restored_objective = Objective(objective.phase)
    restored_planner = ObjectivePlanner([restored_objective])
    restored_planner.restore([], planner.runtime_state())
    controller.state.custom_data = deepcopy(controller.state.custom_data)
    inventory.payload["inventory"] = {"minecraft:iron_ingot": 22}
    baselined = baseline_objective_evidence(controller, restored_objective)
    inventory.payload["inventory"].update({"minecraft:iron_ingot": 24, "minecraft:blaze_rod": 2})
    assert not finish(restored_planner, restored_objective, controller, baselined)
    assert restored_objective.no_progress_streak == 1


def test_nether_progress_requires_local_portal_and_fresh_inventory():
    planner, objective, controller, inventory = expedition(Phase.NETHER_AND_BLAZE)
    inventory.payload = {"snapshot_valid": False, "inventory": {"minecraft:blaze_rod": 64}}
    baselined = baseline_objective_evidence(controller, objective)
    controller.state.custom_data["locations"] = {"nether_portal": [
        {"dimension": "overworld", "tags": ["active", "shared", "observed"]}
    ]}
    inventory.payload = {"inventory": {"minecraft:blaze_rod": 6}}
    assert not finish(planner, objective, controller, baselined)

    baselined = baseline_objective_evidence(controller, objective)
    controller.state.custom_data["locations"]["nether_portal"].append(
        {"dimension": "overworld", "tags": ["active", "entry", "observed"]}
    )
    assert finish(planner, objective, controller, baselined)


def test_world_unlock_credits_eyes_and_end_entry_only_once():
    planner, objective, controller, inventory = expedition(Phase.WORLD_UNLOCK)
    inventory.payload["inventory"] = {"minecraft:ender_pearl": 2, "minecraft:blaze_powder": 2}
    baselined = baseline_objective_evidence(controller, objective)
    inventory.payload["inventory"] = {"minecraft:ender_eye": 2}
    assert finish(planner, objective, controller, baselined)

    baselined = baseline_objective_evidence(controller, objective)
    inventory.payload["inventory"] = {}
    controller.state.custom_data["milestones"] = {"end_entered": True}
    assert finish(planner, objective, controller, baselined)

    baselined = baseline_objective_evidence(controller, objective)
    inventory.payload["inventory"] = {"minecraft:ender_eye": 2}
    controller.state.custom_data["milestones"]["nether_entered"] = True
    assert not finish(planner, objective, controller, baselined)


@pytest.mark.parametrize("failure", [{"error": "timed out"}, {"status": "error"}])
def test_nested_error_never_reuses_stale_counts(monkeypatch, failure):
    payload = {"data": {"inventory": {"minecraft:blaze_rod": 6}, **failure}}
    assert not valid_inventory(payload)
    assert inventory_counts(payload) == {}

    planner, objective, controller, inventory = expedition(Phase.NETHER_AND_BLAZE)
    baselined = baseline_objective_evidence(controller, objective)
    inventory.payload = payload
    assert not finish(planner, objective, controller, baselined)

    dispatch = Mock(side_effect=[payload, {"inventory": {"minecraft:blaze_rod": 1}}])
    monkeypatch.setattr(field_inventory.time, "sleep", lambda _seconds: None)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert field_inventory.get_inventory(client) == {"minecraft:blaze_rod": 1}
    assert dispatch.call_count == 2


@pytest.mark.parametrize("recovery", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_inventory_reads_propagate_recovery_without_retrying(recovery):
    _, objective, controller, inventory = expedition(Phase.NETHER_AND_BLAZE)
    inventory.dispatch = Mock(side_effect=recovery("interrupted snapshot"))
    with pytest.raises(recovery):
        field_inventory.get_inventory(controller.client)
    with pytest.raises(recovery):
        baseline_objective_evidence(controller, objective)
    with pytest.raises(recovery):
        objective_evidence_fingerprint(controller, objective, True)
    assert inventory.dispatch.call_count == 3


@pytest.mark.parametrize("recovery", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_recovery_during_activation_returns_to_admission_without_charging_attempt(
    monkeypatch, recovery
):
    planner, objective, controller, inventory = expedition(Phase.NETHER_AND_BLAZE)
    bot = EndGameAutomator(controller.client)
    bot.planner = planner
    bot.systems = []
    bot.stop = Mock()
    bot.executor.execute_phase = Mock()
    bot.scheduler.next_step = Mock(return_value=SimpleNamespace(
        local_work=False, objective=objective, summary="test selection",
    ))
    bot.resources.initialize_recipes = Mock()
    monkeypatch.setattr(
        automator_module, "recover_survival_before_objective", lambda *_args: True
    )
    monkeypatch.setattr(automator_module.time, "sleep", lambda _seconds: None)

    def read(route, _args, **_kwargs):
        if route == "get_state":
            return {}
        assert route == "get_inventory"
        raise recovery("interrupted snapshot")

    inventory.dispatch = Mock(side_effect=read)

    def recovery_gate():
        if bot._handle_death_recovery.call_count > 1:
            bot._running = False
            return True
        return False

    bot._handle_death_recovery = Mock(side_effect=recovery_gate)
    assert bot.run(resume=False) is False
    assert objective.attempts == 0
    assert objective.interruptions == 0
    assert bot._handle_death_recovery.call_count == 2
    bot.executor.execute_phase.assert_not_called()
