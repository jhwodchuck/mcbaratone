"""Repeated missing evidence must not replay an identical expedition every turn."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from baritone_client.automator import adaptive_scheduler as adaptive
from baritone_client.automator import progress_control, verification_backoff as backoff
from baritone_client.automator.local_opportunity import LocalOpportunity, OpportunityKind
from baritone_client.automator.phase_executor import PhaseExecutor, PhaseHandler
from baritone_client.automator.phase_verifier import VerificationResult
from baritone_client.automator.state_manager import Phase, StateManager
from baritone_client.common import TaskResult
from tests.test_adaptive_scheduler import _post_food_planner, _signals, _state


NETHER = Phase.NETHER_AND_BLAZE
MISS = VerificationResult(False, "portal blocks missing", ("T1206", "T1207"))


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    state = _state()
    scheduler = adaptive.AdaptiveScheduler(SimpleNamespace(), None, state)
    world = SimpleNamespace(state=state, scheduler=scheduler, planner=_post_food_planner(),
                            signals=_signals(inventory={"minecraft:blaze_rod": 6}), now=100, events=[])
    monkeypatch.setattr(scheduler, "observe", lambda: world.signals)
    monkeypatch.setattr(backoff, "time", SimpleNamespace(time=lambda: world.now))
    monkeypatch.setattr(backoff, "emit_diagnostic", lambda event, **data: world.events.append((event, data)))
    return world


def _repeat(world):
    assert not backoff.record(world.state, NETHER, MISS)
    assert backoff.record(world.state, NETHER, MISS)


def test_unchanged_verification_paces_rearmed_phase_after_reload(world, tmp_path):
    from baritone_client.automator.automator import EndGameAutomator

    world.state = StateManager(checkpoint_dir=tmp_path)
    world.state.set_phase(NETHER)
    _repeat(world)
    world.resources = SimpleNamespace(refresh_inventory=lambda: None, cached_inventory={})
    world._get_current_world_identity = lambda: None
    EndGameAutomator._persist_objective_progress(world)
    EndGameAutomator._save_checkpoint(world)
    world.scheduler.state = world.state = StateManager(checkpoint_dir=tmp_path)
    assert world.state.load_checkpoint()
    assert world.state.custom_data[backoff.KEY][NETHER.name]["repeats"] == 2
    assert world.events[-1][1]["delay_s"] == 30
    decision = world.scheduler.next_step(world.planner)
    assert decision.role_hold and "portal blocks missing" in decision.summary
    world.now += 30
    assert world.scheduler.next_step(world.planner).objective.phase is NETHER
    for delay in (60, 120, 240, 300, 300):
        assert backoff.record(world.state, NETHER, MISS)
        assert world.events[-1][1]["delay_s"] == delay
        world.now += delay


def test_changed_reason_or_gate_and_verified_success_reset_the_counter(world):
    _repeat(world)
    for changed in (replace(MISS, reason="missing rods"), replace(MISS, gate_ids=("different",))):
        assert not backoff.record(world.state, NETHER, changed)
        assert backoff.record(world.state, NETHER, changed)
    assert not backoff.record(world.state, NETHER, VerificationResult(True, "ok"))
    assert not backoff.record(world.state, NETHER, MISS)
    assert world.scheduler.next_step(world.planner).objective.phase is NETHER


def test_durable_new_evidence_releases_hold(world, monkeypatch):
    _repeat(world)
    world.executor = SimpleNamespace(interruption_reason=None)
    obj = next(o for o in world.planner.objectives if o.phase is NETHER)
    obj.last_evidence = "before"
    monkeypatch.setattr(progress_control, "objective_evidence_fingerprint", lambda *_: "after")
    progress_control.record_attempt_evidence(world, obj, False, False)
    assert world.events[-1][1]["reason"] == "progress"
    assert world.scheduler.next_step(world.planner).objective.phase is NETHER


@pytest.mark.parametrize("urgent", [True, False])
def test_recovery_then_maintenance_run_instead_of_repeating_phase(world, monkeypatch, urgent):
    _repeat(world)
    food = LocalOpportunity(OpportunityKind.FOOD_RECOVERY, 320, "hunger")
    upkeep = LocalOpportunity(OpportunityKind.FURNACE_BANK, 100, "collect")
    monkeypatch.setattr(adaptive, "select_specialty_opportunity", lambda **kw: food if urgent else None)
    monkeypatch.setattr(adaptive.local_upkeep, "rearm_work", lambda *_, client: upkeep)
    monkeypatch.setattr(world.scheduler, "run_local_opportunity",
                        lambda job: adaptive.OpportunityResult(job, True, "done"))
    decision = world.scheduler.next_step(world.planner)
    assert decision.opportunity_result.opportunity == (food if urgent else upkeep)


def test_hold_never_strands_a_player_in_the_nether(world):
    _repeat(world)
    world.signals = replace(world.signals, dimension="minecraft:the_nether")
    assert world.scheduler.next_step(world.planner).objective.phase is NETHER


def test_executor_stops_inline_retries_after_second_identical_verifier_failure(tmp_path, monkeypatch):
    attempts = []

    class Handler(PhaseHandler):
        def get_name(self):
            return "test"

        def execute(self, *_):
            attempts.append(True)
            return TaskResult.ok("claimed")

    state = StateManager(checkpoint_dir=tmp_path)
    executor = PhaseExecutor(SimpleNamespace(), SimpleNamespace(refresh_inventory=lambda: None), state,
                             verifier=SimpleNamespace(verify=lambda *_: MISS), screenshot_enabled=False)
    monkeypatch.setattr(executor, "_prepare_retry", lambda *_: True)
    executor.register_handler(Phase.FOOD_AND_IRON, Handler())
    assert not executor.execute_phase(Phase.FOOD_AND_IRON)
    assert len(attempts) == 2
    assert state.custom_data[backoff.KEY]["FOOD_AND_IRON"]["repeats"] == 2
