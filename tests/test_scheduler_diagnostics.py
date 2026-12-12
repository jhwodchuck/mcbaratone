"""Explain local competition and persisted retry gates without re-observing the world."""

from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import adaptive_scheduler as scheduler
from baritone_client.automator import armor_upkeep, food_opportunity, iron_stockpile
from baritone_client.automator.objective import ObjectivePlanner
from baritone_client.automator.state_manager import Phase


@pytest.fixture
def turn(monkeypatch):
    records = []
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    monkeypatch.setattr(scheduler.time, "time", lambda: 5000.0)
    monkeypatch.setattr(observability, "emit_event",
                        lambda name, **fields: records.append(fields) if name == "scheduler_decision" else None)
    planner = ObjectivePlanner()
    planner.restore([Phase.BRIDGE_CHECK, Phase.SPAWN_BOOTSTRAP, Phase.INITIAL_GATHERING,
                     Phase.BOOT_SEQUENCE, Phase.BASE_CONSTRUCTION, Phase.FOOD_AND_IRON])
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: pytest.fail("extra bridge read")))
    state = SimpleNamespace(custom_data={})
    subject = scheduler.AdaptiveScheduler(client, None, state)
    inventory = {"minecraft:wheat": 2, "minecraft:carrot": 10}
    monkeypatch.setattr(subject, "observe", lambda: scheduler.GameSignals(
        observed=True, entities_observed=True, dimension="minecraft:overworld", health=20, food=20,
        inventory=inventory))
    monkeypatch.setattr(subject, "run_local_opportunity",
                        lambda offer: scheduler.OpportunityResult(offer, True, "synthetic"))
    monkeypatch.setattr(scheduler, "borrowed_specialty_roles", lambda *_a, **_k: ())
    monkeypatch.setattr(scheduler, "select_profile_specialty_opportunities", lambda **_k: [])
    monkeypatch.setattr(scheduler.house_upkeep, "select_house_upkeep_opportunity", lambda *_a: None)
    monkeypatch.setattr(scheduler.pack_upkeep, "select_pack_opportunity", lambda *_a: None)
    monkeypatch.setattr(armor_upkeep, "select_armor_opportunity", lambda *_a: None)
    monkeypatch.setattr(iron_stockpile, "select_mining_job", lambda *_a: None)
    monkeypatch.setattr(scheduler, "nether_ward_hold_reason", lambda *_a: "")
    return subject, planner, inventory, records


def test_food_beats_an_actual_gold_offer_before_the_job_runs(turn, monkeypatch):
    subject, planner, _, records = turn
    offer = scheduler.LocalOpportunity(scheduler.OpportunityKind.GOLD_TRIP,
                                       iron_stockpile.GOLD_TRIP_SCORE, iron_stockpile.GOLD_TRIP_REASON)
    monkeypatch.setattr(iron_stockpile, "select_mining_job", lambda *_a: offer)

    def run(winner):
        assert len(records) == 1
        return scheduler.OpportunityResult(winner, True, "synthetic")

    monkeypatch.setattr(subject, "run_local_opportunity", run)
    assert subject.next_step(planner).local_work
    event, = records
    assert event["selected"] == "food_production"
    assert [(r["job"], r["score"], r["result"]) for r in event["candidates"]] == [
        ("food_production", food_opportunity.BALANCED_FOOD_SCORE, "selected"),
        ("gold_trip", iron_stockpile.GOLD_TRIP_SCORE, "lower_score"),
    ]
    assert event["candidates"][1]["reason"] == iron_stockpile.GOLD_TRIP_REASON
    assert event["candidates"][1]["kind"] == "gold_trip"
    assert (event["reserve_before"], event["reserve_target"], event["wheat_before"], event["carrots_before"]) == (
        6, 32, 2, 10)


def test_restart_preserves_both_mining_clocks_and_food_backoff(turn):
    subject, planner, inventory, records = turn
    subject.state.custom_data.update(
        iron_stockpile={"gold_next": 5800, "next_trip": 5400, "gold_retry": 5500},
        adaptive_scheduler={"opportunities": {"food_production": {"last_attempt": 4980},
                                               "armor_upkeep": {"last_attempt": 4990}}},
        productive_work={"by_kind": {"food_production": {"no_progress_streak": 2}}},
    )
    assert subject.next_step(planner).role_hold
    event, = records
    assert event["decision"] == "hold" and event["selected"] is None
    assert event["held_phase"] == "NETHER_AND_BLAZE"
    assert event["nether_ward_gate"] == "not_evaluated"
    assert "prepared food reserve" in event["hold_reason"]
    assert event["candidates"][0]["result"] == "held"
    assert event["gates"]["gold_trip"] == {
        "policy_score": 175, "gold_next": 5800, "gold_retry": 5500,
        "not_before": 5800, "reason": "cooldown",
    }
    assert event["gates"]["iron_refill"]["not_before"] == 5400
    assert event["cooldown_until"]["armor_upkeep"] == 5110
    assert event["gates"]["balanced_food"]["not_before"] == 5220
    assert event["gates"]["balanced_food"]["reason"] == "cooldown"
    inventory["minecraft:bread"] = 32
    decision = subject.next_step(planner)
    selected = records[-1]
    assert selected["decision"] == "phase" and selected["selected"] == decision.objective.phase.name
    assert selected["candidates"][0]["score"] == decision.score
    assert selected["gates"]["balanced_food"]["reason"] == "reserve_met"
    assert selected["gates"]["gold_trip"]["reason"] == "cooldown"
    assert selected["nether_ward_gate"] == "no_hold"


def test_retains_only_top_five_offers_and_explains_ties(turn, monkeypatch):
    subject, planner, _, records = turn
    offers = [scheduler.LocalOpportunity(scheduler.OpportunityKind.WOOD_FARM, n, f"offer {i}")
              for i, n in enumerate([220, 220, 91, 85, 76, 62])]
    monkeypatch.setattr(scheduler, "select_profile_specialty_opportunities", lambda **_k: offers)
    assert subject.next_step(planner).opportunity_result.opportunity is offers[0]
    event, = records
    assert event["candidate_count"] == 7
    assert len(event["candidates"]) == 5
    assert event["candidates"][1]["result"] == "tie_later_offer"


def test_emergency_short_circuit_and_unavailable_telemetry(turn, monkeypatch):
    subject, planner, _, records = turn
    offer = scheduler.LocalOpportunity(scheduler.OpportunityKind.SELF_DEFENSE, 300, "nearby threat")
    monkeypatch.setattr(scheduler, "select_specialty_opportunity", lambda **_k: offer)
    assert subject.next_step(planner).local_work
    assert records[0]["candidate_count"] == 1
    assert records[0]["gates"]["gold_trip"]["reason"] == "urgent_work_first"
    monkeypatch.setattr(observability, "emit_event", lambda *_a, **_k: 1 / 0)
    assert subject.next_step(planner).opportunity_result.opportunity is offer
