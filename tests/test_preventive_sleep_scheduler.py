from dataclasses import replace
from types import SimpleNamespace

import pytest

from baritone_client.automator import adaptive_scheduler as adaptive, gameplay_plan, scheduler_diagnostics
from baritone_client.automator.local_opportunity import LocalOpportunity, OpportunityKind as Kind
from baritone_client.automator.objective import ObjectivePlanner, default_objectives
from baritone_client.automator.state_manager import Phase


@pytest.fixture
def turn(monkeypatch):
    scheduler = adaptive.AdaptiveScheduler(SimpleNamespace(), None, SimpleNamespace(custom_data={}))
    signals = adaptive.GameSignals(observed=True, dimension="minecraft:overworld", entities_observed=True,
                                   food=20, health=20, inventory={"minecraft:bread": 32})
    monkeypatch.setattr(scheduler, "observe", lambda: signals)
    monkeypatch.setattr(adaptive, "nether_ward_hold_reason", lambda *_: "gold needed")
    planner = ObjectivePlanner(default_objectives())
    planner.restore([Phase.BRIDGE_CHECK, Phase.SPAWN_BOOTSTRAP, Phase.INITIAL_GATHERING,
                     Phase.BOOT_SEQUENCE, Phase.BASE_CONSTRUCTION, Phase.FOOD_AND_IRON])
    events = []
    monkeypatch.setattr(scheduler_diagnostics.observability, "emit_event",
                        lambda event, **data: events.append(data) if event == "scheduler_decision" else None)
    return scheduler, planner, events


@pytest.mark.parametrize("success", [True, False])
def test_prevention_during_gold_hold_records_actual_result(turn, monkeypatch, success):
    scheduler, planner, events = turn
    monkeypatch.setattr(adaptive.storm_rest, "sleep_due", lambda *_: "thunderstorm")
    detail = "sleep observed" if success else "bed obstructed"
    monkeypatch.setattr(adaptive.storm_rest, "run_sleep", lambda *_: (success, detail, 0, int(success)))
    decision = scheduler.next_step(planner)
    assert decision.opportunity_result.opportunity.kind is Kind.PREVENTIVE_SLEEP
    assert decision.opportunity_result.success is success
    assert scheduler._runtime()["opportunities"]["preventive_sleep"]["detail"] == detail
    assert "productive_work" not in scheduler.state.custom_data
    assert events[-1]["selected"] == "preventive_sleep"
    assert events[-1]["goal_step"] == "gold"
    assert events[-1]["gates"]["gold_trip"]["reason"] == "urgent_work_first"


@pytest.mark.parametrize("urgent", [Kind.SELF_DEFENSE, Kind.FOOD_RECOVERY])
def test_urgent_survival_keeps_priority(turn, monkeypatch, urgent):
    scheduler, planner, _ = turn
    monkeypatch.setattr(adaptive, "select_specialty_opportunity", lambda **_: LocalOpportunity(urgent, 320, "urgent"))
    monkeypatch.setattr(adaptive.storm_rest, "sleep_due", lambda *_: "" if urgent is Kind.SELF_DEFENSE else "night")
    assert scheduler.select_local_opportunity(scheduler.observe(), planner.completed_phases()).kind is urgent


def test_safe_sleep_precedes_phantom_evasion(turn, monkeypatch):
    scheduler, planner, _ = turn
    signals = replace(scheduler.observe(), nearby_hostiles=1)
    monkeypatch.setattr(adaptive, "select_specialty_opportunity",
                        lambda **_: LocalOpportunity(Kind.SELF_DEFENSE, 320, "phantom"))
    monkeypatch.setattr(adaptive.storm_rest, "sleep_due", lambda *_: "phantoms without ground threats")
    assert scheduler.select_local_opportunity(signals, planner.completed_phases()).kind is Kind.PREVENTIVE_SLEEP


def test_sleep_does_not_consume_optional_departure_work(turn, monkeypatch):
    scheduler, planner, _ = turn
    monkeypatch.setattr(adaptive.storm_rest, "sleep_due", lambda *_: "night")
    plan = gameplay_plan.TurnPlan(Phase.NETHER_AND_BLAZE, "make_room", allowed=frozenset({Kind.PACK_UPKEEP}))
    job = scheduler.select_local_opportunity(scheduler.observe(), planner.completed_phases(), plan=plan)
    assert job.kind is Kind.PREVENTIVE_SLEEP and plan.allows(job)
    gameplay_plan.remember_action(scheduler._runtime(), plan, adaptive.OpportunityResult(job, True, "slept"), 7)
    assert "optional_before_phase" not in scheduler._runtime()


@pytest.mark.parametrize("kind", [Kind.GOLD_TRIP, Kind.IRON_REFILL, Kind.IRON_MINE])
def test_phantom_hold_is_paced_without_charging_a_trip(turn, monkeypatch, kind):
    scheduler, planner, events = turn
    monkeypatch.setattr(scheduler, "select_local_opportunity", lambda *a, **kw: LocalOpportunity(kind, 175, "mine"))
    monkeypatch.setattr(adaptive.storm_rest, "defer_mining", lambda *_: True)
    monkeypatch.setattr(scheduler, "run_local_opportunity", lambda *_: pytest.fail("departed"))
    decision = scheduler.next_step(planner)
    assert decision.role_hold and "phantoms" in decision.summary
    assert "phantoms" in events[-1]["hold_reason"]
    if kind is not Kind.IRON_MINE:
        assert events[-1]["gates"][kind.value]["reason"] == "sleep_or_phantoms"
    assert kind.value not in scheduler._runtime().get("opportunities", {})


def test_idle_gold_hold_runs_real_sleep_policy_without_phantoms(turn, monkeypatch):
    scheduler, planner, events = turn
    rest = adaptive.storm_rest
    scheduler.state.custom_data["home_respawn"] = {"bed": [0, 64, 0]}
    sleeping = iter([True, True, True, True, False])
    used = []

    def dispatch(route, data):
        if route == "get_state":
            return {"dimension": "minecraft:overworld", "health": 20, "is_dead": False,
                    "block_position": {"x": 1, "y": 64, "z": 1},
                    "is_thundering": True, "can_sleep_here": True,
                    "is_sleeping": next(sleeping, False) if used else False}
        if route == "get_block":
            return {"id": "minecraft:red_bed"}
        if route == "interact_block":
            used.append(data)
        return {}

    scheduler.client.transport = SimpleNamespace(dispatch=dispatch)
    monkeypatch.setattr(rest, "_ground_threat", lambda _: False)
    monkeypatch.setattr(rest, "_walk_to_bed", lambda *_: True)
    monkeypatch.setattr(rest, "phantoms_near", lambda _: 0)
    monkeypatch.setattr(rest.time, "sleep", lambda _: None)
    decision = scheduler.next_step(planner)
    assert events[-1]["goal_step"] == "gold"
    assert decision.opportunity_result.success and len(used) == 1
    assert scheduler.state.custom_data["last_verified_sleep"] > 0
    assert not rest.sleep_due(scheduler.client, scheduler.state)
