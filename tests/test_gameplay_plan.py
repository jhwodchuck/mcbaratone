"""Prove choices across observations, re-admission and published decisions."""
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import adaptive_scheduler as adaptive
from baritone_client.automator import gameplay_plan as plan, goal_reservations
from baritone_client.automator.blaze_resupply import pending, request_resupply
from baritone_client.automator.local_opportunity import LocalOpportunity, OpportunityKind as Kind
from baritone_client.automator.objective import ObjStatus
from baritone_client.automator.phase_executor import PhaseExecutor, PhaseHandler
from baritone_client.automator.resource_manager import ResourceManager
from baritone_client.automator.scheduler_diagnostics import _local_ranking
from baritone_client.automator.stall_recovery import rearm_any_abandoned_objectives
from baritone_client.automator.state_manager import Phase
from baritone_client.common import TaskResult
from baritone_client.world_identity import WorldIdentity
from tests.test_adaptive_scheduler import _post_food_planner, _signals, _state


NETHER, END = Phase.NETHER_AND_BLAZE, Phase.WORLD_UNLOCK
BREAD, RODS = "minecraft:bread", "minecraft:blaze_rod"


def test_remaining_eyes_credit_powder_round_up_partial_rods_and_leave_gateway_pearls():
    assert plan.eye_needs(3, 8, 2, 1) == plan.EyeNeeds(9, 3, 4, 3)
    assert plan.eye_needs(12, 0, 0, 0) == plan.EyeNeeds(0, 2, 0, 0)
    assert plan.eye_needs(12, 2, 0, 0) == plan.EyeNeeds(0, 0, 0, 0)


def test_provider_search_accounts_for_usable_inputs_and_rejects_housework():
    producers = plan.providers("gold")
    assert {Kind.GOLD_TRIP, Kind.FURNACE_BANK, Kind.MINING_PREP,
            Kind.IRON_REFILL, Kind.PACK_UPKEEP} <= producers
    assert Kind.HOUSE_UPKEEP not in producers
    assert {Kind.FARM_PLOT, Kind.CHARCOAL_SUPPLY, Kind.FURNACE_BANK} <= plan.providers("meals")
    assert Kind.IRON_REFILL not in plan.providers("meals")
    assert plan.providers("absent") == frozenset()


def test_unproductive_provider_gives_alternative_a_turn_but_is_never_permanently_banned():
    goal = plan.TurnPlan(NETHER, "meals", allowed=plan.providers("meals"))
    bake = LocalOpportunity(Kind.FOOD_PRODUCTION, 150, "bread")
    grow = LocalOpportunity(Kind.CROP_FARM, 120, "wheat")
    offers = [LocalOpportunity(Kind.HOUSE_UPKEEP, 500, "walls"), bake, grow]
    history = {}
    for _ in range(2):
        assert plan.select_provider(goal, offers, history) == bake
        plan.remember_action(history, goal, adaptive.OpportunityResult(bake, True, "unchanged", 7, 7), 2.0)
    assert plan.select_provider(goal, offers, history) == grow
    assert plan.select_provider(goal, [bake], history) == bake
    assert [item["result"] for item in _local_ranking([bake, grow], grow)] == ["selected", "provider_backoff"]
    plan.remember_action(history, goal, adaptive.OpportunityResult(bake, True, "more", 7, 8), 2.0)
    assert plan.select_provider(goal, offers, history) == bake
    assert plan.select_provider(goal, [bake, replace(grow, score=bake.score)], history).kind == grow.kind


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    state = _state()
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_args, **_kwargs: {}))
    scheduler = adaptive.AdaptiveScheduler(client, ResourceManager(client), state)
    world = SimpleNamespace(state=state, scheduler=scheduler, planner=_post_food_planner(),
                            signals=_signals(inventory={BREAD: 48}), events=[])
    monkeypatch.setattr(scheduler, "observe", lambda: world.signals)
    monkeypatch.setattr(adaptive, "nether_ward_hold_reason", lambda *_: "")
    monkeypatch.setattr(observability, "emit_event", lambda event, **fields:
                        world.events.append(fields) if event == "scheduler_decision" else None)
    return world


def test_abandoned_prerequisite_reaches_paced_rearm_even_when_village_is_runnable(session):
    planner = session.planner
    objective = next(o for o in planner.objectives if o.phase is NETHER)
    objective.status = ObjStatus.ABANDONED
    assert Phase.VILLAGER_INFRA in {o.phase for o in planner.runnable()}
    decision = session.scheduler.next_step(planner)
    assert not decision.role_hold and not decision.objective and not decision.local_work
    assert session.events[-1]["goal_step"] == "rearm"
    assert NETHER.name in rearm_any_abandoned_objectives(planner, session.state.custom_data, now=500)
    assert session.scheduler.next_step(planner).objective.phase is NETHER


def test_full_pack_gets_one_eligible_tidy_across_scheduler_restart(session, monkeypatch):
    session.signals = replace(session.signals, free_pack_slots=0)
    pack = LocalOpportunity(Kind.PACK_UPKEEP, 189, "full", target_item="pack_space")
    monkeypatch.setattr(adaptive.pack_upkeep, "select_pack_opportunity", lambda *_: pack)
    monkeypatch.setattr(session.scheduler, "run_local_opportunity",
                        lambda job: adaptive.OpportunityResult(job, False, "no room"))
    assert session.scheduler.next_step(session.planner).opportunity_result.opportunity == pack
    assert session.events[-1]["goal_step"] == "make_room"
    new = adaptive.AdaptiveScheduler(session.scheduler.client, None, _state(session.state.custom_data))
    monkeypatch.setattr(new, "observe", lambda: session.signals)
    assert new.next_step(session.planner).objective.phase is NETHER
    assert session.events[-1]["seconds_since_progress"] >= 0


def test_persisted_supply_request_uses_ward_gate_only_while_blaze_input_is_short(session, monkeypatch):
    session.planner.restore([*session.planner.completed_phases(), NETHER])
    request_resupply(session.state, 3)
    monkeypatch.setattr(adaptive, "nether_ward_hold_reason", lambda *_: "gold needed")
    monkeypatch.setattr(adaptive.local_upkeep, "ward_work", lambda *_: None)
    decision = session.scheduler.next_step(session.planner)
    assert decision.role_hold and decision.reasons == ("gold needed",)
    assert session.events[-1]["goal"] == END.name and session.events[-1]["goal_step"] == "gold"
    session.signals = replace(session.signals, inventory={BREAD: 48, RODS: 6})
    assert session.scheduler.next_step(session.planner).objective.phase is END
    assert session.events[-1]["goal_step"] == "acquire_pearls"


@pytest.mark.parametrize("dimension", ["minecraft:the_end", "minecraft:the_nether"])
def test_remote_recovery_takes_priority_over_pack_space_and_missing_inventory(session, dimension):
    if dimension.endswith("the_end"):
        session.planner.restore([*session.planner.completed_phases(), NETHER])
    session.signals = replace(session.signals, dimension=dimension, inventory={},
                              inventory_observed=False, free_pack_slots=0)
    assert session.scheduler.next_step(session.planner).objective is not None
    assert session.events[-1]["goal_step"] == "resume_in_dimension"


def test_failed_refresh_cannot_authorize_departure_or_record_new_readiness(session, monkeypatch):
    scheduler = session.scheduler
    stale = {BREAD: 48, RODS: 6}
    resources = ResourceManager(scheduler.client)
    resources.cached_inventory = stale

    def dispatch(route, *args, **kwargs):
        if route == "get_state":
            return {"dimension": "minecraft:overworld", "food_level": 20, "health": 20}
        if route == "get_inventory":
            return {"data": {"status": "error", "inventory": stale}}
        return {}

    monkeypatch.setattr(scheduler.client.transport, "dispatch", dispatch)
    monkeypatch.setattr(adaptive, "find_nearby_block", lambda *_args, **_kwargs: None)
    session.signals = adaptive.collect_game_signals(scheduler.client, resources, session.state)
    assert resources.cached_inventory == stale and not resources.inventory_observed
    assert not session.signals.inventory_observed and not session.signals.inventory
    assert scheduler.next_step(session.planner).role_hold
    assert "end_readiness" not in session.state.custom_data
    assert session.events[-1]["goal_step"] == "observe"
    assert session.events[-1]["blaze_rods"] is None


@pytest.mark.parametrize("role", ["nether_supply", "end_runner"])
def test_assigned_expeditions_also_protect_their_loadout(session, monkeypatch, role):
    monkeypatch.setenv("MC_FLEET_ROLE", role)
    monkeypatch.setattr(session.scheduler, "select_local_opportunity", lambda *_args, **_kwargs: None)
    assert session.scheduler.next_step(session.planner).objective.phase is NETHER
    assert goal_reservations.retain_counts(session.state)[RODS] == 6


@pytest.mark.parametrize("phase", [NETHER, END])
def test_expedition_failure_returns_to_scheduler_before_another_departure(phase):
    class Rejected(PhaseHandler):
        calls = 0

        def execute(self, client, resources, state):
            self.calls += 1
            return TaskResult.fail("gear no longer ready")

        def get_name(self):
            return "expedition"

    handler = Rejected()
    state = SimpleNamespace(record_phase_payload=lambda *_: None, update_progress=lambda *_, **__: None)
    executor = PhaseExecutor(SimpleNamespace(), SimpleNamespace(refresh_inventory=lambda: {}),
                             state, max_retries=3, retry_delay=0, screenshot_enabled=False)
    executor.register_handler(phase, handler)
    assert not executor.execute_phase(phase)
    assert handler.calls == 1 and executor.interruption_reason is None


@pytest.mark.parametrize("loaded", [True, False])
def test_obsolete_resupply_cannot_hide_verified_portal_behind_gold_gate(session, monkeypatch, loaded):
    session.planner.restore([*session.planner.completed_phases(), NETHER])
    state = session.state
    state.custom_data.update(stronghold_coords=[7, 12], end_portal=[8, 35, 12])
    state.bound_world_identity = WorldIdentity(seed=22, world_name="fixture")
    state.get_phase_payload = lambda _: {"eyes_ready": 12, "stronghold_coords": [7, 12]}
    request_resupply(state, 6)

    def dispatch(route, params):
        if route == "get_state":
            return {"dimension": "minecraft:overworld", "world_seed": 22, "world_name": "fixture"}
        if route == "get_block":
            return {"loaded": loaded, "id": "minecraft:end_portal"}
        return {}

    monkeypatch.setattr(session.scheduler.client.transport, "dispatch", dispatch)
    monkeypatch.setattr(adaptive, "nether_ward_hold_reason", lambda *_: "gold needed")
    monkeypatch.setattr(adaptive.local_upkeep, "ward_work", lambda *_: None)
    result = session.scheduler.next_step(session.planner)
    if loaded:
        assert result.objective.phase is END and not pending(state)
    else:
        assert result.role_hold and pending(state)


def test_budget_for_early_optional_work_survives_reload_and_exempts_defense():
    runtime = {}
    phase = Phase.FOOD_AND_IRON

    def choose():
        return plan.plan_turn(phase, _signals(), focused=True, resupply=False, ward_check=None,
                              food_check=None, optional_spent=runtime.get("optional_before_phase") == phase.name)

    optional = LocalOpportunity(Kind.HOUSE_UPKEEP, 230, "home")
    defense = LocalOpportunity(Kind.SELF_DEFENSE, 260, "danger")
    plan.remember_action(runtime, choose(), adaptive.OpportunityResult(defense, True, "safe"), 2)
    assert choose().allows(optional)
    plan.remember_action(runtime, choose(), adaptive.OpportunityResult(optional, False, "deferred"), 45)
    runtime = json.loads(json.dumps(runtime))
    assert not choose().allows(optional) and choose().allows(defense)


def test_progress_age_and_current_goal_survive_compact_history(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    observability.emit_event("scheduler_decision", goal=END.name, goal_step="acquire_pearls",
                             seconds_since_progress=125, blaze_rods=6)
    entry = json.loads((tmp_path / "telemetry" / "job_history.jsonl").read_text())
    assert entry["goal"] == END.name and entry["goal_step"] == "acquire_pearls"
    assert entry["seconds_since_progress"] == 125


@pytest.mark.parametrize("kind", [Kind.ARMOR_UPKEEP, Kind.PACK_UPKEEP])
@pytest.mark.parametrize("success", [True, False])
def test_ready_nether_allows_one_kit_action_even_when_the_offer_persists(session, monkeypatch, kind, success):
    session.signals = replace(session.signals, free_pack_slots=3)
    armor = LocalOpportunity(Kind.ARMOR_UPKEEP, 195, "replace damaged equipment")
    pack = LocalOpportunity(Kind.PACK_UPKEEP, 189, "make space", target_item="pack_space")
    monkeypatch.setattr(adaptive.pack_upkeep, "select_pack_opportunity", lambda *_: pack)
    monkeypatch.setattr(adaptive.armor_upkeep, "select_armor_opportunity",
                        lambda *_: armor if kind is Kind.ARMOR_UPKEEP else None)
    monkeypatch.setattr(session.scheduler, "run_local_opportunity",
                        lambda job: adaptive.OpportunityResult(job, success, "attempted"))
    first = session.scheduler.next_step(session.planner)
    assert first.opportunity_result.opportunity.kind is kind
    resumed = adaptive.AdaptiveScheduler(session.scheduler.client, None, _state(session.state.custom_data))
    monkeypatch.setattr(resumed, "observe", lambda: session.signals)
    assert resumed.next_step(session.planner).objective.phase is NETHER


def test_ordinary_pack_sorting_does_not_consume_departure_turn(session, monkeypatch):
    pack = LocalOpportunity(Kind.PACK_UPKEEP, 189, "rebalance inventory")
    monkeypatch.setattr(adaptive.pack_upkeep, "select_pack_opportunity", lambda *_: pack)
    monkeypatch.setattr(adaptive.armor_upkeep, "select_armor_opportunity", lambda *_: None)
    assert session.scheduler.next_step(session.planner).objective.phase is NETHER
