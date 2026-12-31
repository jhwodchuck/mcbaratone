"""Recover from unproductive End preparation across planner rearming and reloads."""

from dataclasses import replace
from math import ceil
import time

from ..common.food_supply import _base_anchor
from ..common.pearl_recovery import _pending
from ..observability import emit_diagnostic
from . import gameplay_plan, pack_upkeep, pearl_armor
from .local_opportunity import OpportunityKind as Kind, scheduler_runtime
from .state_manager import Phase

KEY = "unlock_recovery"
MAX_DELAY = 300


def _count(row):
    n = row.get("repeats")
    return min(9999, n) if type(n) is int and n > 0 else 0


def record(state, success, progress, interruption):
    """Only completed attempts count. Never penalize a survival interruption."""
    runtime = scheduler_runtime(state)
    row = runtime.get(KEY)
    repeats = _count(row) if isinstance(row, dict) else 0
    if success or progress:
        runtime.pop(KEY, None)
        if repeats:
            emit_diagnostic("unlock_stall_reset", reason="verified" if success else "progress",
                            repeats=repeats)
        return
    if interruption:
        return
    repeats += 1
    delay = 0 if repeats < 3 else min(MAX_DELAY, 30 * 2 ** min(4, repeats - 3))
    runtime[KEY] = dict(repeats=repeats, delay=delay, retry_at=time.time() + delay)


def _meal_repairs(client, state, signals, plan):
    """Keep the expedition hold while permitting local kit recovery."""
    from .end_readiness import prepared_food_reserve
    from .iron_stockpile import ROOM_WANTED
    from .pearl_armor_kit import batch_due

    anchor = _base_anchor(state)
    if (not pearl_armor.needs_resupply(state) or not anchor or not signals.safe_for_local_work
            or not pack_upkeep._at_home(signals.position, anchor) or _pending(client)):
        return plan
    allowed = plan.allowed | {Kind.GEAR_RECYCLING}
    free = signals.free_pack_slots
    # At least three quarters of the full ration for a local iron run.
    if (type(free) is int and ROOM_WANTED <= free <= 36 and prepared_food_reserve(signals.count) >= 24
            and batch_due(state, time.time()) is None):
        allowed |= {Kind.IRON_REFILL}
    return replace(plan, allowed=allowed)


def pace(state, signals, plan, client):
    """Run corrective work only at home. Never pace a successful climb waypoint."""
    if plan.phase is Phase.WORLD_UNLOCK and plan.step == "meals" and plan.hold:
        return _meal_repairs(client, state, signals, plan)
    if (plan.phase is not Phase.WORLD_UNLOCK or plan.hold or not signals.observed
            or not signals.inventory_observed or signals.dimension not in ("minecraft:overworld", "overworld")
            or plan.step == "blaze_supply"):
        return plan
    runtime = scheduler_runtime(state)
    row = runtime.get(KEY)
    if not isinstance(row, dict):
        row = {}
    repairing = pearl_armor.needs_resupply(state)
    count = _count(row)
    anchor = _base_anchor(state)
    home = bool(anchor and pack_upkeep._at_home(signals.position, anchor))
    climbing = not home and state.custom_data.get("pearl_ascent_pending") is True
    # Old checkpoints recorded Y=0 as 64. Rebaseline once after the upgrade.
    runtime.pop("ascent_high", None)
    receipt = state.custom_data.pop("pearl_departure_receipt", None)
    if climbing:
        # A verified level leg through the exclusion zone is real progress.
        # Require a new outward high water mark to avoid rewarding loops.
        if (anchor and isinstance(receipt, list) and len(receipt) == 3
                and all(type(v) is int for v in receipt) and tuple(receipt) == signals.position):
            radius2 = sum((receipt[i] - anchor[i])**2 for i in (0, 2))
            best = runtime.get("departure_radius2")
            if radius2 > 0 and (type(best) is not int or radius2 > best):
                runtime["departure_radius2"] = radius2
                runtime.pop(KEY, None)
                emit_diagnostic("unlock_stall_reset", reason="verified_departure", position=receipt)
                return plan
        y = signals.position[1]
        previous = runtime.get("observed_ascent_high")
        if type(previous) is not int or previous < y:
            runtime["observed_ascent_high"] = y
            runtime.pop(KEY, None)
            return plan
    else:
        runtime.pop("observed_ascent_high", None)
        runtime.pop("departure_radius2", None)
    if not repairing and count < 3:
        return plan
    strategy = ("resume_ascent" if climbing else "return_for_repair" if not home else
                "replenish_kit" if repairing else "check_home_supplies")
    now = time.time()
    if repairing and home:
        from .pearl_armor_kit import batch_due

        due = batch_due(state, now)
        if due is not None:
            # Keep emergency work eligible, but do not bury collection under
            # repeated failures, the normal iron reserve target or long jobs.
            remaining = max(0, ceil(due - now))
            hold = f"home armor furnace recheck in {remaining}s" if remaining else ""
            return replace(plan, step="armor_furnace", hold=hold, allowed=frozenset())
    until = row.get("retry_at")
    remaining = ceil(until - now) if type(until) in (float, int) and now < until <= now + MAX_DELAY else 0
    if count >= 3 and not row.get("reported"):
        row["reported"] = True
        emit_diagnostic("unlock_stall", repeats=count, delay_s=remaining, strategy=strategy,
                        position=signals.position, free_slots=signals.free_pack_slots,
                        pearls=signals.count("minecraft:ender_pearl"),
                        iron_ingots=signals.count("minecraft:iron_ingot"))
    # Always offer the handler another turn, including after a failed cleanup.
    if not remaining and (not home or row.get("offered") or not repairing):
        return plan
    row["offered"] = True
    runtime[KEY] = row
    hold = (f"WORLD_UNLOCK stalled after {count} attempts, {strategy}, retry in {remaining}s"
            if remaining else "")
    jobs = {Kind.PACK_UPKEEP, Kind.GEAR_RECYCLING, Kind.FURNACE_BANK}
    if remaining:
        jobs.add(Kind.HOUSE_UPKEEP)
    if repairing:
        jobs.update((Kind.IRON_REFILL, Kind.ARMOR_UPKEEP))
    return replace(plan, step="unlock_recovery", hold=hold, allowed=frozenset(jobs))


def choose(client, state, signals, now, ready, trace, plan):
    """Recheck the normal job gates. Never use a gold or ad-hoc mining fallback."""
    from . import armor_upkeep, furnace_bank, gear_recycling, iron_stockpile

    anchor = _base_anchor(state)
    if (not anchor or not pack_upkeep._at_home(signals.position, anchor)
            or not signals.safe_for_local_work or _pending(client)):
        return None
    offers = trace.offers if trace is not None else []
    candidates = [
        pack_upkeep.select_pack_opportunity(client, state, signals, ready(Kind.PACK_UPKEEP, now)),
        gear_recycling.select_gear_recycling(client, state, signals, ready(Kind.GEAR_RECYCLING, now)),
    ]
    if furnace_bank.built(state):
        candidates.append(furnace_bank.select_furnace_bank(state, signals, ready(Kind.FURNACE_BANK, now), now=now))
    if Kind.IRON_REFILL in plan.allowed:
        free = signals.free_pack_slots
        # A local repair needs working space for the ingredients and result.
        # Keep the larger mining reserve independent of that requirement.
        if type(free) is int and 3 <= free <= 36:
            candidates.append(armor_upkeep.select_armor_opportunity(
                client, signals, ready(Kind.ARMOR_UPKEEP, now), state))
        if type(free) is int and iron_stockpile.ROOM_WANTED <= free <= 36:
            candidates.append(iron_stockpile.select_mining_job(client, state, signals, now, ready, trace))
        elif trace is not None:
            trace.mining_reasons[Kind.IRON_REFILL.value] = "pack_space"
    offers.extend(job for job in candidates if job and plan.allows(job))
    # Only fill an otherwise idle retry delay. Never displace kit recovery.
    if not offers and plan.hold and Kind.HOUSE_UPKEEP in plan.allowed:
        from .local_upkeep import house_turn

        house = house_turn(state, signals, now, ready, anchor)
        if house:
            offers.append(house)
    # Recycling has no expedition stall counter. A failed repair would
    # otherwise always outrank a retry of a blocked unload or iron trip.
    runtime = scheduler_runtime(state)
    history = runtime.get("opportunities")
    last = history.get(Kind.GEAR_RECYCLING.value) if isinstance(history, dict) else None
    if (Kind.IRON_REFILL in plan.allowed and isinstance(last, dict) and last.get("success") is False
            and any(job.kind in (Kind.ARMOR_UPKEEP, Kind.IRON_REFILL, Kind.PACK_UPKEEP) for job in offers)):
        return gameplay_plan.select_provider(plan, [job for job in offers if job.kind is not Kind.GEAR_RECYCLING],
                                             runtime)
    return gameplay_plan.select_provider(plan, offers, runtime)
