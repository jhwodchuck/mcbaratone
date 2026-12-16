"""Persistently pace unchanged production so other work gets a turn."""

from __future__ import annotations

from typing import Any


_PACED_KINDS = {
    "animal_farm", "crop_farm", "wood_farm", "food_production",
    "iron_mine", "enchanting_material", "storage_maintenance",
}


def retry_cooldown(state: Any, kind: str, base: float) -> float:
    """Back off repeated zero-output work, with a bounded automatic retry.

    Survival and equipment repair keep their normal urgent admission rules.
    This reads the per-kind ledger: unrelated harvesting must not erase a
    failing producer's history, and restarting must not erase its pacing.
    """
    custom = getattr(state, "custom_data", {})
    try:
        if kind in _OPTIONAL:
            runtime = custom.get("adaptive_scheduler", {})
            repeats = _count(runtime.get("repeat_stalls", {}).get(kind))
            if repeats >= 2:
                return max(base, min(900.0, max(120.0, base) * 2 ** min(3, repeats // 2)))
            return base
        if kind not in _PACED_KINDS:
            return base
        ledger = custom.get("productive_work", {})
        records = ledger.get("by_kind", {})
        record = records.get(kind, {})
        streak = max(0, int(record.get("no_progress_streak", 0)))
    except (AttributeError, TypeError, ValueError):
        return base
    return max(base, min(900.0, base * 2 ** min(4, streak // 2)))


_MINING = ("gold_trip", "iron_refill")
_OPTIONAL = {"base_wall", "gear_recycling", "mining_prep", "utility", "workstation",
             "furnace_bank", "animal_pen", "bow_kit"}


def _count(value):
    return value if type(value) is int and value > 0 else 0


def _space_failure(detail):
    return str(detail).startswith("not enough verified inventory space")


def _refusals(runtime):
    """Use the last recorded departure when resuming a pre-counter save."""
    if "space_refusals" in runtime:
        return _count(runtime["space_refusals"])
    history = runtime.get("opportunities", {})
    if not isinstance(history, dict):
        return 0
    attempts = [history[k] for k in _MINING if isinstance(history.get(k), dict)]

    def stamp(record):
        value = record.get("last_attempt")
        return value if type(value) in (int, float) else 0

    last = max(attempts, key=stamp, default={})
    if last.get("success") is False and _space_failure(last.get("detail")):
        # The old ledger only retained a single reason. Treat this as a
        # priority hint, never as permission to run a job or skip safety.
        return min(2, max(1, _count(last.get("attempts")) - _count(last.get("successful_cycles"))))
    return 0


def note_retries(runtime, result, prior, delta):
    """Track repeated refusals separately from unrelated successful chores."""
    kind = result.opportunity.kind.value
    if kind in _MINING:
        refused = result.success is False and _space_failure(result.detail)
        runtime["space_refusals"] = _refusals(runtime) + 1 if refused else 0
        runtime.pop("space_tried", None)
    elif kind == "pack_upkeep" and result.opportunity.target_item == "pack_space":
        runtime["space_tried"] = not delta
    if kind in _OPTIONAL:
        same = (prior.get("target") == (result.opportunity.target_item or result.opportunity.animal_type
                                        or list(result.opportunity.location or ()))
                and prior.get("detail") == result.detail)
        stalls = runtime.setdefault("repeat_stalls", {})
        if not isinstance(stalls, dict):
            stalls = runtime["repeat_stalls"] = {}
        # Pen work reports measured progress directly, outside the scheduler totals.
        progressed = delta or (kind == "animal_pen" and result.success)
        stalls[kind] = 0 if progressed else 1 + (_count(stalls.get(kind)) if same else 0)


def prioritize_recovery(runtime, offers, signals):
    """Reorder only already eligible jobs. Preserve urgent food and kit work."""
    from dataclasses import replace
    from .iron_stockpile import GOLD_ROOM_WANTED, ROOM_WANTED

    free = getattr(signals, "free_pack_slots", None)
    if (type(free) is not int or not 0 <= free <= 36 or not signals.safe_for_local_work
            or _refusals(runtime) < 2):
        return
    # A due trip includes its own preparation. Give it a turn if the
    # dedicated unload could not improve on its previous result.
    # A gold trip is admitted with less room than an iron trip.
    tried = runtime.get("space_tried") is True

    def admitted(kind):
        return tried or free >= (GOLD_ROOM_WANTED if kind == "gold_trip" else ROOM_WANTED)

    retry_trip = tried or any(offer.kind.value in _MINING and admitted(offer.kind.value) for offer in offers)
    for index, offer in enumerate(offers):
        kind = offer.kind.value
        if ((retry_trip and kind in _MINING and admitted(kind)) or
                (not retry_trip and kind == "pack_upkeep" and offer.target_item == "pack_space")):
            offers[index] = replace(offer, score=max(193, offer.score),
                                    reason=f"repeated mining space refusals, {offer.reason}")
