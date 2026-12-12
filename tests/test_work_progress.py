import json
from types import SimpleNamespace

import pytest

from baritone_client.automator import adaptive_scheduler as scheduler
from baritone_client.automator.local_opportunity import (
    LocalOpportunity,
    OpportunityKind,
    record_opportunity_result,
)
from baritone_client.automator.work_progress import (
    productive_snapshot,
    record_productive_attempt,
)


def _state(custom_data=None):
    return SimpleNamespace(custom_data=custom_data or {})


def test_snapshot_ignores_movement_and_attempt_cursors():
    state = _state(
        {
            "food_worker": {
                "attempts": 9,
                "plot_cursor": 4,
                "plots": 2,
                "prepared_food_banked": 18,
            },
            "last_position": [100, 70, 200],
        }
    )

    assert productive_snapshot(state) == {
        "food_worker.plots": 2,
        "food_worker.prepared_food_banked": 18,
    }


def test_snapshot_accepts_only_verified_productive_scheduler_outcomes():
    state = _state(
        {
            "adaptive_scheduler": {
                "opportunities": {
                    "crop_farm": {
                        "attempts": 8,
                        "successful_cycles": 3,
                        "verified_delta_total": 12,
                    },
                    "food_recovery": {
                        "successful_cycles": 7,
                        "verified_delta_total": 9,
                    },
                    "end_dimension_entry": {
                        "successful_cycles": 2,
                    },
                }
            }
        }
    )

    assert productive_snapshot(state) == {
        "adaptive_scheduler.crop_farm.verified_delta_total": 12,
    }


def test_unchanged_attempts_raise_durable_escalation_level():
    state = _state()
    before = {"wood_worker.logs_banked": 8}

    results = [
        record_productive_attempt(
            state,
            "wood_farm",
            before,
            before,
            now=float(index),
        )
        for index in range(1, 6)
    ]

    assert [result.escalation_level for result in results] == [1, 1, 2, 2, 3]
    assert state.custom_data["productive_work"]["no_progress_streak"] == 5


def test_verified_counter_delta_resets_no_progress_streak():
    state = _state()
    before = {"iron_worker.iron_banked": 10}
    record_productive_attempt(state, "iron_mine", before, before, now=1.0)

    result = record_productive_attempt(
        state,
        "iron_mine",
        before,
        {"iron_worker.iron_banked": 17},
        detail="banked seven iron",
        now=2.0,
    )

    assert result.progressed
    assert result.delta == {"iron_worker.iron_banked": 7}
    assert result.no_progress_streak == 0
    assert state.custom_data["productive_work"]["last_progress_at"] == 2.0


def test_success_text_without_counter_delta_is_not_productive_progress():
    state = _state()

    result = record_productive_attempt(
        state,
        "nether_supply",
        {},
        {},
        detail="command started successfully",
        now=4.0,
    )

    assert not result.progressed
    assert result.no_progress_streak == 1


def test_cycles_and_defense_success_cannot_hide_a_stalled_campaign():
    state = _state({"food_worker": {"cycles": 10}, "adaptive_scheduler": {
        "opportunities": {
            "food_production": {"successful_cycles": 10, "verified_delta_total": 0},
            "self_defense": {"successful_cycles": 10, "verified_delta_total": 3},
        },
    }})
    before = productive_snapshot(state)
    state.custom_data["food_worker"]["cycles"] += 1
    for record in state.custom_data["adaptive_scheduler"]["opportunities"].values():
        record["successful_cycles"] += 1
    result = record_productive_attempt(state, "food_production", before, productive_snapshot(state))
    assert not result.progressed
    assert result.no_progress_streak == 1


def test_equipment_and_edible_crop_deltas_are_productive():
    state = _state({"food_worker": {"other_edible_crops_harvested": 4},
                    "adaptive_scheduler": {"opportunities": {
                        "armor_upkeep": {"verified_delta_total": 2}}}})
    assert productive_snapshot(state) == {
        "food_worker.other_edible_crops_harvested": 4,
        "adaptive_scheduler.armor_upkeep.verified_delta_total": 2,
    }


def test_reserve_job_credits_grain_and_verified_plots_without_masking_village_work():
    state = _state()
    for counter in ("food_worker.plots", "food_worker.wheat_harvested"):
        attempt = record_productive_attempt(
            state, "food_production", {}, {counter: 1}, assigned_role="balanced"
        )
        assert attempt.progressed and attempt.delta == {counter: 1}
    crops = {"food_worker.other_edible_crops_harvested": 6}
    village = record_productive_attempt(
        state, "food_production", {}, crops, assigned_role="village_food"
    )
    assert village.progressed and village.delta == crops


@pytest.mark.parametrize("kind,start,end,gain", [
    (OpportunityKind.HOUSE_UPKEEP, 20, 25, 5),
    (OpportunityKind.PACK_UPKEEP, 78, 14, 64),
    (OpportunityKind.GOLD_TRIP, 2, 5, 3),
    (OpportunityKind.IRON_REFILL, 0, 8, 8),
])
def test_measured_jobs_reset_only_their_own_streak(monkeypatch, kind, start, end, gain):
    state = _state()
    worker = scheduler.AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), state)
    job = LocalOpportunity(kind, 10, "test")
    record_productive_attempt(state, "wood_farm", {}, {})
    record_productive_attempt(state, kind.value, {}, {})
    if kind is OpportunityKind.HOUSE_UPKEEP:
        module, name = scheduler.house_upkeep, "run_house_upkeep"
    elif kind is OpportunityKind.PACK_UPKEEP:
        module, name = scheduler.pack_upkeep, "run_pack_upkeep"
    else:
        module, name = scheduler.iron_stockpile, "run_mining_job"
    monkeypatch.setattr(module, name, lambda *a, **kw: (True, "observed", start, end))
    assert worker.run_local_opportunity(job).success
    key = f"adaptive_scheduler.{kind.value}.verified_delta_total"
    assert productive_snapshot(state) == {key: gain}
    ledger = state.custom_data["productive_work"]
    assert ledger["last_delta"] == {key: gain}
    assert ledger["no_progress_streak"] == ledger["escalation_level"] == 0
    assert ledger["by_kind"][kind.value]["no_progress_streak"] == 0
    assert ledger["by_kind"]["wood_farm"]["no_progress_streak"] == 1


@pytest.mark.parametrize("kind,ok,start,end", [
    (OpportunityKind.HOUSE_UPKEEP, True, 14, 14),
    (OpportunityKind.HOUSE_UPKEEP, False, 0, 14),
    (OpportunityKind.HOUSE_UPKEEP, True, 14, 12),
    (OpportunityKind.PACK_UPKEEP, True, 0, 38),
    (OpportunityKind.PACK_UPKEEP, False, 38, 0),
    (OpportunityKind.GOLD_TRIP, False, 1, 8),
    (OpportunityKind.IRON_REFILL, True, 8, 8),
    (OpportunityKind.CROP_FARM, False, 0, 1),
    (OpportunityKind.SELF_DEFENSE, True, 1, 2),
    (OpportunityKind.FOOD_RECOVERY, True, 4, 16),
    (OpportunityKind.DIMENSION_ENTRY, True, 0, 1),
    (OpportunityKind.ARMOR_UPKEEP, True, False, True),
])
def test_no_credit_for_deferred_inspections_safety_or_wrong_direction(kind, ok, start, end):
    state = _state({"adaptive_scheduler": {}, "storehouse": {"shell_done": 0}})
    before = productive_snapshot(state)
    state.custom_data["storehouse"]["shell_done"] = 14  # Survey alone is not construction.
    job = LocalOpportunity(kind, 10, "test")
    result = scheduler.OpportunityResult(job, ok, "successful", start, end)
    record_opportunity_result(state.custom_data["adaptive_scheduler"], result, now=2)
    attempt = record_productive_attempt(state, kind.value, before, productive_snapshot(state))
    assert not attempt.progressed and attempt.delta == {}
    assert attempt.no_progress_streak == 1


def test_checkpoint_replay_never_recredits_old_scheduler_totals_or_cross_job_deltas():
    state = _state()
    key = "adaptive_scheduler.house_upkeep.verified_delta_total"
    other = "adaptive_scheduler.pack_upkeep.verified_delta_total"
    observations = {key: 18, other: 5}
    first = record_productive_attempt(state, "house_upkeep", {key: 15}, observations)
    assert first.delta == {key: 3}
    reloaded = _state(json.loads(json.dumps(state.custom_data)))
    retry = record_productive_attempt(reloaded, "house_upkeep", {key: 15}, observations)
    assert not retry.progressed
    next_result = record_productive_attempt(reloaded, "house_upkeep", {key: 15}, {key: 20})
    assert next_result.delta == {key: 2}
