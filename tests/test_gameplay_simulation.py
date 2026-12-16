"""Offline scheduler simulations with a fake clock and observed world effects."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from baritone_client.automator import adaptive_scheduler as adaptive
from baritone_client.automator import mining_gates, safety_recovery, work_progress
from baritone_client.automator.adaptive_scheduler import AdaptiveScheduler, GameSignals
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.automator.objective import ObjectivePlanner
from baritone_client.automator.state_manager import Phase
from baritone_client.automator.work_progress import productive_snapshot
from baritone_client.common import piglin_ward


BOOTSTRAPPED = (
    Phase.BRIDGE_CHECK,
    Phase.SPAWN_BOOTSTRAP,
    Phase.INITIAL_GATHERING,
    Phase.BOOT_SEQUENCE,
    Phase.BASE_CONSTRUCTION,
)
POST_FOOD = (*BOOTSTRAPPED, Phase.FOOD_AND_IRON)
BREAD = "minecraft:bread"
GOLD = "minecraft:gold_ingot"
ROD = "minecraft:blaze_rod"


@pytest.fixture
def voyage(monkeypatch, advancing_clock):
    clock = advancing_clock(start=10_000)
    state = SimpleNamespace(
        custom_data={"structures": {"starter_house": {"origin": [0, 64, 0]}}}
    )
    planner = ObjectivePlanner()
    planner.restore(POST_FOOD)

    def dispatch(command, _params):
        if command == "get_inventory":
            return {"status": "ok", "data": {"inventory": [], "armor": []}}
        return {"status": "error", "message": f"{command} is unavailable in this simulation"}

    transport = SimpleNamespace(dispatch=dispatch)
    scheduler = AdaptiveScheduler(SimpleNamespace(transport=transport), SimpleNamespace(), state)
    world = SimpleNamespace(
        clock=clock,
        planner=planner,
        scheduler=scheduler,
        state=state,
        house_calls=[],
        signals=GameSignals(
            observed=True,
            entities_observed=True,
            dimension="minecraft:overworld",
            difficulty="normal",
            health=20.0,
            food=20,
            world_time=1000,
            adult_villagers=3,
            known_farm_location=(8, 64, 8),
            inventory={BREAD: 48, GOLD: 5},
        ),
    )

    def survey_house(*_args, **_kwargs):
        world.house_calls.append(clock.time())
        return True, "survey finished with no blocks repaired", 10, 10

    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    monkeypatch.setattr(adaptive, "time", clock)
    monkeypatch.setattr(adaptive.iron_stockpile, "time", clock)
    monkeypatch.setattr(work_progress, "time", clock)
    monkeypatch.setattr(safety_recovery, "_quiet", {"until": 0, "hostiles": 0, "health": 0})
    monkeypatch.setattr(scheduler, "observe", lambda: world.signals)
    monkeypatch.setattr(adaptive.house_upkeep, "run_house_upkeep", survey_house)
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda *_: world.signals.count(GOLD) < 5)
    monkeypatch.setattr(adaptive.armor_upkeep, "select_armor_opportunity", lambda *_: None)
    return world


def _turn(world):
    return world.scheduler.next_step(world.planner)


def _expect_phase(world, phase):
    decision = _turn(world)
    assert decision.objective is not None, decision.summary
    assert decision.objective.phase is phase, decision.summary
    return decision.objective


@pytest.mark.parametrize("nether_done", [False, True], ids=["nether", "world-unlock"])
def test_expedition_recovers_food_ahead_of_house_and_villagers(voyage, monkeypatch, nether_done):
    goal = Phase.WORLD_UNLOCK if nether_done else Phase.NETHER_AND_BLAZE
    if nether_done:
        voyage.planner.restore((*POST_FOOD, Phase.NETHER_AND_BLAZE))
    completed = voyage.planner.completed_phases()
    voyage.signals = replace(voyage.signals, food=11, inventory={BREAD: 8, GOLD: 5})

    def eat(*_args):
        voyage.signals = replace(voyage.signals, food=20)
        return True, "hunger restored", 11, 20

    def bake(*_args):
        before = voyage.signals.count(BREAD)
        voyage.signals = replace(voyage.signals, inventory={BREAD: 40, GOLD: 5})
        return True, "prepared reserve replenished", before, voyage.signals.count(BREAD)

    monkeypatch.setattr(adaptive.food_opportunity, "run_scheduled_food_recovery", eat)
    monkeypatch.setattr(adaptive.food_opportunity, "run_food_production", bake)

    assert _turn(voyage).opportunity_result.opportunity.kind is OpportunityKind.FOOD_RECOVERY
    assert _turn(voyage).opportunity_result.opportunity.kind is OpportunityKind.FOOD_PRODUCTION
    _expect_phase(voyage, goal)
    assert voyage.house_calls == []
    assert voyage.planner.completed_phases() == completed


def test_balanced_advances_through_hours_of_recurring_optional_work(voyage):
    survey = adaptive.house_upkeep.select_house_upkeep_opportunity(
        voyage.state, voyage.signals, cooldown_ready=True
    )
    assert survey.kind is OpportunityKind.HOUSE_UPKEEP
    # Take one turn every ten simulated minutes while the house stays due
    # and the same villagers and crops remain within sight.
    for turn in range(18):
        phase = Phase.NETHER_AND_BLAZE if turn < 9 else Phase.WORLD_UNLOCK
        objective = _expect_phase(voyage, phase)
        assert Phase.VILLAGER_INFRA not in voyage.planner.completed_phases()
        assert phase not in voyage.planner.completed_phases()
        voyage.planner.mark_active(objective)
        if phase is Phase.NETHER_AND_BLAZE and turn in (2, 5, 8):
            rods = voyage.signals.count(ROD) + 2
            inventory = {**voyage.signals.inventory, ROD: rods}
            voyage.signals = replace(voyage.signals, inventory=inventory)
            voyage.planner.record_evidence(objective, f"returned home with {rods} blaze rods")
            if rods == 6:
                voyage.planner.mark_done(objective)
            else:
                voyage.planner.mark_incremental_yield(objective)
                assert Phase.WORLD_UNLOCK not in {item.phase for item in voyage.planner.runnable()}
        elif turn == 17:
            voyage.planner.record_evidence(objective, "End exit portal verified")
            voyage.planner.mark_done(objective)
        else:
            voyage.planner.mark_pacing_hold(objective, "awaiting verified expedition effects")
        voyage.clock.sleep(600)

    assert voyage.planner.completed_phases() == {
        *POST_FOOD, Phase.NETHER_AND_BLAZE, Phase.WORLD_UNLOCK,
    }
    assert voyage.house_calls == []
    assert not voyage.planner.is_complete()


def test_defense_escape_preempts_objective_without_earning_production(voyage, monkeypatch):
    voyage.signals = replace(voyage.signals, nearby_hostiles=2)

    def flee(*_args):
        voyage.signals = replace(voyage.signals, nearby_hostiles=0, position=(12, 64, 0))
        return True, "escaped", 2, 0

    monkeypatch.setattr(adaptive.storm_rest, "rest_from_phantoms", lambda *_: None)
    monkeypatch.setattr(adaptive, "run_self_defense", flee)
    before = productive_snapshot(voyage.state)
    decision = _turn(voyage)
    assert decision.opportunity_result.opportunity.kind is OpportunityKind.SELF_DEFENSE
    assert decision.opportunity_result.success
    assert productive_snapshot(voyage.state) == before
    assert voyage.planner.completed_phases() == set(POST_FOOD)
    _expect_phase(voyage, Phase.NETHER_AND_BLAZE)


@pytest.mark.parametrize(
    "item,initial,target,kind",
    [
        (BREAD, 8, 40, OpportunityKind.FOOD_PRODUCTION),
        (GOLD, 0, 5, OpportunityKind.GOLD_TRIP),
    ],
)
def test_unchanged_provisioning_is_paced_and_never_unlocks_the_end(
    voyage, monkeypatch, item, initial, target, kind,
):
    voyage.signals = replace(
        voyage.signals, inventory={**voyage.signals.inventory, item: initial}
    )
    attempts = []

    def provision(*_args, **_kwargs):
        attempts.append(voyage.clock.time())
        if len(attempts) == 1:
            return item == BREAD, "returned with the same reserve", initial, initial
        voyage.signals = replace(
            voyage.signals, inventory={**voyage.signals.inventory, item: target}
        )
        return True, "observed reserve increased", initial, target

    if item == BREAD:
        monkeypatch.setattr(adaptive.food_opportunity, "run_food_production", provision)
    else:
        monkeypatch.setattr(mining_gates, "departure_stock", lambda *_: (64, ""))
        monkeypatch.setattr(
            adaptive.iron_stockpile, "_gold_pickaxe_ready", lambda *_args, **_kwargs: True
        )
        monkeypatch.setattr(adaptive.iron_stockpile, "run_supply_trip", provision)

    baseline = productive_snapshot(voyage.state)
    first = _turn(voyage)
    assert first.opportunity_result is not None, first.summary
    assert first.opportunity_result.opportunity.kind is kind, first.summary
    hold = _turn(voyage)
    assert hold.role_hold, hold.summary
    assert len(attempts) == 1
    progress_key = f"adaptive_scheduler.{kind.value}.verified_delta_total"
    assert productive_snapshot(voyage.state).get(progress_key, 0) == baseline.get(progress_key, 0)
    assert voyage.planner.completed_phases() == set(POST_FOOD)

    voyage.clock.sleep(900)
    second = _turn(voyage)
    assert second.opportunity_result is not None, second.summary
    assert second.opportunity_result.opportunity.kind is kind, second.summary
    assert second.opportunity_result.success, second.summary
    assert productive_snapshot(voyage.state)[progress_key] == target - initial
    _expect_phase(voyage, Phase.NETHER_AND_BLAZE)
    assert Phase.WORLD_UNLOCK not in {item.phase for item in voyage.planner.runnable()}
    assert voyage.planner.completed_phases() == set(POST_FOOD)


@pytest.mark.parametrize(
    "role,kind",
    [
        ("wood_supply", OpportunityKind.WOOD_FARM),
        ("village_food", OpportunityKind.FOOD_PRODUCTION),
    ],
)
def test_specialized_roles_keep_their_assignments(voyage, monkeypatch, role, kind):
    monkeypatch.setenv("MC_FLEET_ROLE", role)
    banked = SimpleNamespace(success=True, detail="banked a log", total_logs_banked=1)
    monkeypatch.setattr(adaptive, "run_wood_cycle", lambda *_: banked)
    monkeypatch.setattr(
        adaptive.food_opportunity,
        "run_food_production",
        lambda *_: (True, "bread stored for the team", 0, 5),
    )

    decision = _turn(voyage)
    assert decision.opportunity_result.opportunity.kind is kind
    assert decision.opportunity_result.success
    assert decision.objective is None
    assert voyage.planner.completed_phases() == set(POST_FOOD)


def test_balanced_goal_cannot_bypass_food_and_iron_prerequisite(voyage):
    voyage.planner.restore(BOOTSTRAPPED)
    choice = _turn(voyage)
    assert choice.objective is None or choice.objective.phase is Phase.FOOD_AND_IRON
    assert voyage.planner.completed_phases() == set(BOOTSTRAPPED)
