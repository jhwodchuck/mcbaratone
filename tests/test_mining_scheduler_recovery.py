"""Mining preparation should recover room without repeatedly crediting the same slots."""

import json
from types import SimpleNamespace

import pytest

from baritone_client.automator import adaptive_scheduler as scheduler
from baritone_client.automator.local_opportunity import (
    LocalOpportunity, OpportunityKind as Kind, record_opportunity_result,
)
from baritone_client.automator.work_progress import productive_snapshot, record_productive_attempt
from baritone_client.automator.work_retry import prioritize_recovery, retry_cooldown
from tests.test_pack_upkeep import _signals, _state

SPACE = "not enough verified inventory space for iron"
PACK = LocalOpportunity(Kind.PACK_UPKEEP, 189, "unload", target_item="pack_space")
GOLD = LocalOpportunity(Kind.GOLD_TRIP, 175, "gold")
IRON = LocalOpportunity(Kind.IRON_REFILL, 185, "iron")
WALL = LocalOpportunity(Kind.BASE_WALL, 180, "repair")
PREP = LocalOpportunity(Kind.MINING_PREP, 190, "prepare")


def record(runtime, job, start=0, end=0, success=False, reason=SPACE):
    result = scheduler.OpportunityResult(job, success, reason, start, end)
    record_opportunity_result(runtime, result, now=300)


def winner(runtime, *offers, slots=2, **changes):
    offers = list(offers)
    prioritize_recovery(runtime, offers, _signals(free_pack_slots=slots, **changes))
    return max(offers, key=lambda offer: offer.score).kind


@pytest.mark.parametrize("job", [IRON, GOLD])
def test_one_unload_then_due_trip_without_hiding_urgent_work(job):
    runtime = {}
    record(runtime, job)
    assert winner(runtime, PACK, job, PREP) == PREP.kind
    record(runtime, WALL, reason="wall blocked")
    record(runtime, job)
    assert winner(runtime, PACK, job, PREP) == PACK.kind
    assert winner(runtime, job, WALL, slots=10) == job.kind
    assert winner(runtime, PACK, job, PREP, slots=None) == PREP.kind
    assert winner(runtime, PACK, job, PREP, nearby_hostiles=1) == PREP.kind
    kit = LocalOpportunity(Kind.ARMOR_UPKEEP, 195, "kit")
    assert winner(runtime, kit, job, PACK) == kit.kind
    record(runtime, PACK, 8, 8, reason="stalled")
    assert winner(runtime, PACK, job, WALL) == job.kind
    record(runtime, job, reason="another blocker")
    assert winner(runtime, PACK, job, PREP) == PREP.kind


def test_saved_failure_prioritizes_only_existing_eligible_pack_space(monkeypatch):
    state = _state(adaptive_scheduler={"opportunities": {
        "gold_trip": {"attempts": 7, "success": False, "detail": SPACE, "last_attempt": 100},
    }})
    worker = scheduler.AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), state)
    monkeypatch.setattr(scheduler.armor_upkeep, "select_armor_opportunity", lambda *_: None)
    monkeypatch.setattr(scheduler.iron_stockpile, "select_mining_job", lambda *_: GOLD)
    monkeypatch.setattr(scheduler.mining_prep, "select_mining_prep", lambda *_: PREP)
    signals = _signals(inventory={"minecraft:bread": 64}, free_pack_slots=1)
    result = worker.select_local_opportunity(signals, [scheduler.Phase.SPAWN_BOOTSTRAP], now=5000)
    assert result.kind == PACK.kind and result.target_item == "pack_space"
    assert "space refusals" in result.reason
    state.custom_data["pack_upkeep"]["room_retry"] = float("inf")
    assert worker.select_local_opportunity(signals, [scheduler.Phase.SPAWN_BOOTSTRAP], now=5000) == PREP


def test_refilled_pack_is_not_a_perpetual_source_of_progress():
    state = _state(adaptive_scheduler={})
    for before, after, credit in [(8, 5, 3), (8, 5, 0), (7, 6, 0), (7, 4, 1)]:
        runtime = state.custom_data["adaptive_scheduler"]
        prior = productive_snapshot(state)
        record(runtime, PACK, before, after, True, "space released")
        attempt = record_productive_attempt(state, "pack_upkeep", prior, productive_snapshot(state))
        assert attempt.progressed == bool(credit)
        assert sum(attempt.delta.values()) == credit
        state = SimpleNamespace(custom_data=json.loads(json.dumps(state.custom_data)))
    runtime = state.custom_data["adaptive_scheduler"]
    record(runtime, GOLD, 0, 1, False)
    record(runtime, PACK, 8, 5, True)
    assert runtime["opportunities"]["pack_upkeep"]["verified_delta_total"] == 4
    record(runtime, GOLD, 0, 1, True)
    record(runtime, PACK, 8, 5, True)
    assert runtime["opportunities"]["pack_upkeep"]["verified_delta_total"] == 7


def test_identical_stalls_yield_without_delaying_mining_or_a_different_result():
    runtime = {}
    state = _state(adaptive_scheduler=runtime)
    for _ in range(8):
        record(runtime, WALL, reason="unreachable")
        record(runtime, GOLD)
    assert retry_cooldown(state, "base_wall", 300) == 900
    assert retry_cooldown(state, "gold_trip", 120) == 120
    record(runtime, WALL, reason="missing stone")
    assert retry_cooldown(state, "base_wall", 300) == 300
    record(runtime, WALL, 1, 2, True, "missing stone")
    assert retry_cooldown(state, "base_wall", 300) == 300


def test_zero_output_acknowledgements_yield_as_well_as_failures():
    runtime = {}
    state = _state(adaptive_scheduler=runtime)
    for _ in range(2):
        record(runtime, PREP, 0, 0, True, "unchanged")
    assert retry_cooldown(state, "mining_prep", 300) == 600
    record(runtime, PREP, 0, 1, True, "verified")
    assert retry_cooldown(state, "mining_prep", 300) == 300
