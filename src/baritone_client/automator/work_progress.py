"""Durable evidence ledger for the fleet-wide useful-work invariant.

Heartbeat freshness, coordinate movement, and a successful command response do
not prove that an autonomous worker improved the world.  This module records a
small, stable fingerprint of counters that represent resources, production,
construction, or verified objective completion.  Schedulers can use the
resulting no-progress streak to choose a different bounded recovery action.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Mapping

from ..observability import emit_diagnostic


_COUNTER_KEYS = {
    "plots",
    "crop_tiles",
    "wheat_harvested",
    "other_edible_crops_harvested",
    "crops_replanted",
    "bread_crafted",
    "prepared_food_banked",
    "logs_harvested",
    "saplings_planted",
    "logs_banked",
    "raw_iron_mined",
    "iron_ingots_smelted",
    "iron_banked",
    "blaze_rods_banked",
    "nether_wart_banked",
    "quartz_banked",
    "end_cities_looted",
    "shulker_boxes_banked",
    "elytra_banked",
    "xp_gained",
    "books_created",
    "items_enchanted",
    "deliveries_completed",
    "blocks_placed",
    "structures_completed",
    "chunks_completed",
    "districts_completed",
    "rings_completed",
    "double_chests_created",
    "items_moved",
    "stacks_moved",
    "free_slots_added",
    "legacy_chests_emptied",
    "hostiles_cleared",
}

# Balanced production measures the carried reserve before and after a cycle.
# A verified wheat plot or grain harvest can advance that goal before baking.
_RESERVE_PROGRESS = {
    "adaptive_scheduler.food_production.verified_delta_total",
    "food_worker.plots",
    "food_worker.wheat_harvested",
}

_PRODUCTIVE_OPPORTUNITIES = {
    "animal_farm",
    "crop_farm",
    "wood_farm",
    "iron_mine",
    "food_production",
    "end_supply",
    "nether_supply",
    "enchanting_xp",
    "enchanting_material",
    "storage_maintenance",
    "armor_upkeep",
    "house_upkeep",
    "base_wall",
    "utility",
    "workstation",
    "furnace_bank",
    "farm_plot",
    "charcoal_supply",
    "cane_machine",
    "crafter_machine",
    "iron_farm_work",
    "xp_farm",
    "machine_site",
    "composting",
    "gear_recycling",
    "pack_upkeep",
    "bow_kit",
    "gold_trip",
    "mining_prep",
    "iron_refill",
}


@dataclass(frozen=True)
class ProductiveAttempt:
    """Result of comparing durable evidence around one bounded action."""

    progressed: bool
    no_progress_streak: int
    escalation_level: int
    delta: dict[str, int]


def verified_opportunity_delta(result: Any) -> int:
    """Normalize each successful producer's measurement into units gained.

    Construction, equipment and production increase their target counters.
    Pack upkeep measures items *off* plan, so only a reduction is progress.
    Failed attempts can still report changed readings (such as a partial
    mining trip). Keep those readings for diagnostics without crediting them.
    """
    kind = result.opportunity.kind.value
    if kind not in _PRODUCTIVE_OPPORTUNITIES or result.success is not True:
        return 0
    before, after = result.before, result.after
    if any(type(value) is not int or value < 0 for value in (before, after)):
        return 0
    return max(0, before - after if kind == "pack_upkeep" else after - before)


def durable_delta(runtime, result):
    """Credit newly recovered pack space once between verified mining yields.

    A cleanup reports missing slots. Repeatedly filling and freeing the
    same few slots cannot demonstrate further progress towards departure.
    """
    gain = verified_opportunity_delta(result)
    kind = result.opportunity.kind.value
    if gain and kind in ("gold_trip", "iron_refill"):
        runtime.pop("best_pack_deficit", None)
    if not gain or kind != "pack_upkeep" or result.opportunity.target_item != "pack_space":
        return gain
    best = runtime.get("best_pack_deficit")
    if type(best) is not int or best < 0:
        best = result.before
    runtime["best_pack_deficit"] = min(best, result.after)
    return max(0, min(best, result.before) - result.after)


def _number(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return max(0, int(value))
    return None


def productive_snapshot(state: Any) -> dict[str, int]:
    """Return only durable counters that constitute useful-world progress."""
    custom = getattr(state, "custom_data", {}) or {}
    if not isinstance(custom, Mapping):
        return {}
    snapshot: dict[str, int] = {}
    for namespace, raw in custom.items():
        if not isinstance(raw, Mapping):
            continue
        for key, value in raw.items():
            if key not in _COUNTER_KEYS:
                continue
            number = _number(value)
            if number is not None:
                snapshot[f"{namespace}.{key}"] = number

    completed = custom.get("completed_objectives")
    if isinstance(completed, (list, tuple, set)):
        snapshot["objectives.completed"] = len({str(item) for item in completed})
    verified = custom.get("verified_objective_completions")
    if isinstance(verified, Mapping):
        snapshot["objectives.verified"] = len(verified)

    scheduler = custom.get("adaptive_scheduler")
    scheduler = scheduler if isinstance(scheduler, Mapping) else {}
    opportunities = scheduler.get("opportunities", {})
    if isinstance(opportunities, Mapping):
        for kind, raw in opportunities.items():
            if (
                str(kind) not in _PRODUCTIVE_OPPORTUNITIES
                or not isinstance(raw, Mapping)
            ):
                continue
            total = raw.get("verified_delta_total")
            if type(total) is int and total >= 0:
                snapshot[f"adaptive_scheduler.{kind}.verified_delta_total"] = total
    return snapshot


def _positive_delta(
    before: Mapping[str, int], after: Mapping[str, int]
) -> dict[str, int]:
    keys = set(before) | set(after)
    return {
        key: int(after.get(key, 0)) - int(before.get(key, 0))
        for key in sorted(keys)
        if int(after.get(key, 0)) > int(before.get(key, 0))
    }


def _scheduler_delta(record, kind, before, after, delta):
    """Count each job's cumulative total once, including across checkpoint reloads."""
    key = f"adaptive_scheduler.{kind}.verified_delta_total"
    for name in tuple(delta):
        if name.startswith("adaptive_scheduler.") and name.endswith(".verified_delta_total"):
            del delta[name]
    if kind not in _PRODUCTIVE_OPPORTUNITIES or key not in after:
        return
    credited = record.get("verified_total_seen", 0)
    baseline = max(before.get(key, 0), credited if type(credited) is int else 0)
    current = after[key]
    record["verified_total_seen"] = max(baseline, current)
    if current > baseline:
        delta[key] = current - baseline


def record_productive_attempt(
    state: Any,
    kind: str,
    before: Mapping[str, int],
    after: Mapping[str, int],
    *,
    detail: str = "",
    assigned_role: str = "",
    now: float | None = None,
) -> ProductiveAttempt:
    """Persist progress or escalate an unchanged action without inventing work."""
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        custom = {}
        state.custom_data = custom
    ledger = custom.setdefault("productive_work", {})
    if not isinstance(ledger, dict):
        ledger = {}
        custom["productive_work"] = ledger

    timestamp = time.time() if now is None else float(now)
    delta = _positive_delta(before, after)
    if kind == "food_production" and assigned_role == "balanced":
        # Keep incidental harvests in the worker's totals, but don't let
        # them reset the reserve job's retry delay or mask a stalled run.
        delta = {key: value for key, value in delta.items() if key in _RESERVE_PROGRESS}
    ledger["attempts"] = int(ledger.get("attempts", 0) or 0) + 1
    ledger["last_kind"] = str(kind)
    ledger["last_attempt_at"] = timestamp
    ledger["last_detail"] = str(detail)

    by_kind = ledger.setdefault("by_kind", {})
    if not isinstance(by_kind, dict):
        by_kind = {}
        ledger["by_kind"] = by_kind
    record = by_kind.setdefault(str(kind), {})
    if not isinstance(record, dict):
        record = {}
        by_kind[str(kind)] = record
    record["attempts"] = int(record.get("attempts", 0) or 0) + 1
    record["last_attempt_at"] = timestamp
    record["last_detail"] = str(detail)
    _scheduler_delta(record, kind, before, after, delta)
    progressed = bool(delta)

    if progressed:
        ledger["progress_events"] = int(ledger.get("progress_events", 0) or 0) + 1
        ledger["last_progress_at"] = timestamp
        ledger["last_delta"] = delta
        ledger["no_progress_streak"] = 0
        ledger["escalation_level"] = 0
        record["progress_events"] = int(record.get("progress_events", 0) or 0) + 1
        record["no_progress_streak"] = 0
    else:
        streak = int(ledger.get("no_progress_streak", 0) or 0) + 1
        kind_streak = int(record.get("no_progress_streak", 0) or 0) + 1
        ledger["no_progress_streak"] = streak
        ledger["escalation_level"] = min(4, 1 + (streak - 1) // 2)
        record["no_progress_streak"] = kind_streak

    emit_diagnostic(
        "productive_attempt", kind=kind, role=assigned_role,
        progressed=progressed, delta=delta, detail=detail,
        kind_streak=record["no_progress_streak"], streak=ledger["no_progress_streak"],
        escalation_level=ledger["escalation_level"],
    )
    return ProductiveAttempt(
        progressed=progressed,
        no_progress_streak=int(ledger.get("no_progress_streak", 0) or 0),
        escalation_level=int(ledger.get("escalation_level", 0) or 0),
        delta=delta,
    )


__all__ = [
    "ProductiveAttempt",
    "productive_snapshot",
    "record_productive_attempt",
    "verified_opportunity_delta",
]
