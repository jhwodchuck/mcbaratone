"""Value types for bounded work selected between progression objectives."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Optional, Tuple


class OpportunityKind(str, Enum):
    """Small recurring work that may run between progression objectives."""

    ANIMAL_FARM = "animal_farm"
    CROP_FARM = "crop_farm"
    WOOD_FARM = "wood_farm"
    IRON_MINE = "iron_mine"
    IRON_REFILL = "iron_refill"
    GOLD_TRIP = "gold_trip"
    MINING_PREP = "mining_prep"
    FOOD_RECOVERY = "food_recovery"
    FOOD_PRODUCTION = "food_production"
    END_SUPPLY = "end_supply"
    NETHER_SUPPLY = "nether_supply"
    ENCHANTING_XP = "enchanting_xp"
    DIMENSION_ENTRY = "dimension_entry"
    ENCHANTING_MATERIAL = "enchanting_material"
    END_FRONTIER = "end_frontier"
    END_CITY_ROUTE = "end_city_route"
    STORAGE_MAINTENANCE = "storage_maintenance"
    ARMOR_UPKEEP = "armor_upkeep"
    HOUSE_UPKEEP = "house_upkeep"
    BASE_WALL = "base_wall"
    ANIMAL_PEN = "animal_pen"
    UTILITY = "utility"
    WORKSTATION = "workstation"
    FURNACE_BANK = "furnace_bank"
    FARM_PLOT = "farm_plot"
    CHARCOAL_SUPPLY = "charcoal_supply"
    COMPOSTING = "composting"
    CANE_MACHINE = "cane_machine"
    CRAFTER_MACHINE = "crafter_machine"
    IRON_FARM_WORK = "iron_farm_work"
    XP_FARM = "xp_farm"
    MACHINE_SITE = "machine_site"
    GEAR_RECYCLING = "gear_recycling"
    PACK_UPKEEP = "pack_upkeep"
    BOW_KIT = "bow_kit"
    CLEAR_HOSTILES_AID = "clear_hostiles_aid"
    SELF_DEFENSE = "self_defense"
    PREVENTIVE_SLEEP = "preventive_sleep"


@dataclass(frozen=True)
class LocalOpportunity:
    """One bounded resource action selected from live signals."""

    kind: OpportunityKind
    score: float
    reason: str
    animal_type: str = ""
    location: Optional[Tuple[int, int, int]] = None
    target_item: str = ""
    assigned_role: str = ""
    aid_request_id: str = ""
    utility_token: str = ""
    ward_priority: bool = False


JOB_COOLDOWNS = {
    OpportunityKind.ANIMAL_FARM: 300.0,
    OpportunityKind.CROP_FARM: 180.0,
    OpportunityKind.WOOD_FARM: 60.0,
    OpportunityKind.IRON_MINE: 120.0,
    OpportunityKind.IRON_REFILL: 120.0,
    OpportunityKind.GOLD_TRIP: 120.0,
    OpportunityKind.MINING_PREP: 300.0,
    OpportunityKind.FOOD_RECOVERY: 60.0,
    OpportunityKind.FOOD_PRODUCTION: 120.0,
    OpportunityKind.END_SUPPLY: 600.0,
    OpportunityKind.NETHER_SUPPLY: 300.0,
    OpportunityKind.ENCHANTING_XP: 300.0,
    OpportunityKind.DIMENSION_ENTRY: 120.0,
    OpportunityKind.ENCHANTING_MATERIAL: 180.0,
    OpportunityKind.END_FRONTIER: 600.0,
    OpportunityKind.END_CITY_ROUTE: 300.0,
    OpportunityKind.STORAGE_MAINTENANCE: 120.0,
    OpportunityKind.ARMOR_UPKEEP: 120.0,
    # A full survey is 168 get_block round-trips; unlike armour this is
    # not urgent survival work, so it can wait far longer between checks.
    OpportunityKind.HOUSE_UPKEEP: 600.0,
    OpportunityKind.WORKSTATION: 300.0,
    OpportunityKind.UTILITY: 15.0,
    OpportunityKind.CANE_MACHINE: 300.0,
    OpportunityKind.CRAFTER_MACHINE: 90.0,
    OpportunityKind.IRON_FARM_WORK: 900.0,
    OpportunityKind.XP_FARM: 90.0,
    OpportunityKind.MACHINE_SITE: 300.0,
    OpportunityKind.GEAR_RECYCLING: 300.0,
    OpportunityKind.BASE_WALL: 300.0,
    OpportunityKind.ANIMAL_PEN: 300.0,
    OpportunityKind.FURNACE_BANK: 120.0,
    OpportunityKind.FARM_PLOT: 300.0,
    OpportunityKind.CHARCOAL_SUPPLY: 600.0,
    OpportunityKind.COMPOSTING: 300.0,
    OpportunityKind.PACK_UPKEEP: 60.0,
    OpportunityKind.BOW_KIT: 600.0,
}


def scheduler_runtime(state: Any) -> dict[str, Any]:
    """Repair missing or malformed local job history before recording work."""
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        custom = {}
        state.custom_data = custom
    runtime = custom.setdefault("adaptive_scheduler", {})
    if not isinstance(runtime, dict):
        runtime = {}
        custom["adaptive_scheduler"] = runtime
    return runtime


def record_opportunity_result(runtime: dict[str, Any], result: Any, now: float) -> None:
    """Persist one bounded opportunity outcome in scheduler runtime state."""
    opportunities = runtime.setdefault("opportunities", {})
    if not isinstance(opportunities, dict):
        opportunities = {}
        runtime["opportunities"] = opportunities
    prior = opportunities.get(result.opportunity.kind.value, {})
    prior = prior if isinstance(prior, Mapping) else {}
    from .work_progress import durable_delta
    from .work_retry import note_retries

    delta = durable_delta(runtime, result)
    note_retries(runtime, result, prior, delta)
    opportunities[result.opportunity.kind.value] = {
        "last_attempt": now,
        "success": result.success,
        "detail": result.detail,
        "before": result.before,
        "after": result.after,
        "target": result.opportunity.target_item
        or result.opportunity.animal_type
        or list(result.opportunity.location or ()),
        "attempts": int(prior.get("attempts", 0) or 0) + 1,
        "successful_cycles": int(prior.get("successful_cycles", 0) or 0)
        + int(result.success),
        "verified_delta_total": int(prior.get("verified_delta_total", 0) or 0)
        + delta,
    }


def local_work_blockers(signals: object) -> Tuple[str, ...]:
    """Name every condition preventing local side work, with its value.

    A bare boolean made a hold unexplainable: the fleet reported "waiting for
    recurring food production" for hours while a worker stood at 20 health and
    19 food, and finding the cause took a session of live RCON probing. Report
    which condition failed so the log answers the question by itself.
    """
    blockers = []
    if not getattr(signals, "observed", False):
        blockers.append("no state snapshot")
    if not getattr(signals, "entities_observed", False):
        blockers.append("no entity snapshot")
    dimension = getattr(signals, "dimension", "") or ""
    if "overworld" not in dimension:
        blockers.append(f"dimension={dimension or 'unknown'}")
    health = float(getattr(signals, "health", 0.0) or 0.0)
    if health < 16.0:
        blockers.append(f"health {health:.1f}<16")
    food = int(getattr(signals, "food", 0) or 0)
    if food < 14:
        blockers.append(f"food {food}<14")
    hostiles = int(getattr(signals, "nearby_hostiles", 0) or 0)
    if hostiles:
        blockers.append(f"{hostiles} hostile(s) near")
    world_time = int(getattr(signals, "world_time", 0) or 0)
    if world_time % 24000 >= 12000:
        blockers.append(f"night (t={world_time % 24000})")
    return tuple(blockers)


def survival_work_allowed(signals: object) -> bool:
    """Gate for work that improves safety itself (food, armour, lighting).

    The comfort gate demands zero hostiles within 24 blocks. At a base
    where one mob is almost always in range, that blocked every such step
    for the balanced role: live A1 did nothing but self-defense and holds
    while the work that would make it safe never ran. This gate still
    needs a real margin, but tolerates a couple of distant mobs.
    """
    return (
        bool(getattr(signals, "observed", False))
        and "overworld" in str(getattr(signals, "dimension", "") or "")
        and float(getattr(signals, "health", 0.0) or 0.0) >= 14.0
        and int(getattr(signals, "food", 0) or 0) >= 10
        and int(getattr(signals, "nearby_hostiles", 0) or 0) <= 2
    )


def local_work_hold_reason(signals: object) -> str:
    """Return one log-ready phrase explaining a hold, blocked or not.

    The two cases need distinguishing: a safety gate refused, or the gate
    passed and opportunity selection simply produced nothing. They point at
    different code, and a hold that says neither costs hours to diagnose.
    """
    blockers = local_work_blockers(signals)
    if blockers:
        return f"local work blocked: {', '.join(blockers)}"
    return "local work permitted but no opportunity selected"


__all__ = [
    "JOB_COOLDOWNS", "scheduler_runtime",
    "LocalOpportunity",
    "OpportunityKind",
    "local_work_blockers",
    "local_work_hold_reason",
    "survival_work_allowed",
    "record_opportunity_result",
]
