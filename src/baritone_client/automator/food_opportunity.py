"""Bounded food recovery for resource roles that cannot safely continue."""

from __future__ import annotations

from math import hypot
from typing import Any, Iterable, Mapping

from .. import observability
from ..common.combat import acquire_emergency_food, eat_until_hunger
from ..common.inventory import get_inventory
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .end_readiness import CARROT, prepared_food_reserve
from .local_opportunity import LocalOpportunity, OpportunityKind
from .food_recovery_state import _durable_food_search_anchor, recover_food_from_known_sources
from .phases.iron_age_food import FOOD_ANIMALS


MIN_ROLE_FOOD = 14
#: Minecraft regenerates health only at this food level or above.
REGEN_FOOD = 18
#: The scheduler's local-work comfort gate on health.
LOCAL_WORK_HEALTH = 16.0
BALANCED_PREPARED_FOOD_TARGET = 32
BALANCED_FOOD_SCORE = 215


def balanced_prepared_food_hold_reason(signals: Any) -> str:
    """Explain why balanced progression must wait for its next food cycle.

    A bounded production or recovery attempt records a cooldown even when it
    cannot secure food.  That cooldown is pacing, not evidence that a long
    expedition is safe.  Keep the balanced agent out of progression phases
    until the reserve is actually proven by live inventory. The caller limits
    this gate to expedition phases, so it does not block local preparation.
    """
    if not getattr(signals, "observed", False):
        return ""
    prepared = prepared_food_reserve(signals.count)
    if prepared >= BALANCED_PREPARED_FOOD_TARGET:
        return ""
    return (
        f"prepared food reserve is {prepared}/{BALANCED_PREPARED_FOOD_TARGET}; "
        "waiting for the next bounded food cycle"
    )


def needs_regeneration_food(food: int, health: float) -> bool:
    """Wounded below the work threshold with food below the regen floor.

    Health only regenerates at food 18, local work needs health 16, and the
    survival gate only intervenes below 12. In between a bot with no food
    can neither heal nor work: live A1 sat 25 minutes in a cave at health
    15.4 and food 17 doing nothing at all.
    """
    return int(food) < REGEN_FOOD and float(health) < LOCAL_WORK_HEALTH


def select_food_recovery_opportunity(
    food: int, cooldown_ready: bool, health: float = 20.0
) -> LocalOpportunity | None:
    """Return recovery work when hunger blocks a resource role or healing."""
    if cooldown_ready and not int(food) < MIN_ROLE_FOOD and needs_regeneration_food(food, health):
        return LocalOpportunity(
            OpportunityKind.FOOD_RECOVERY,
            220,
            "health cannot regenerate below food 18 and local work needs health 16",
        )
    if int(food) < MIN_ROLE_FOOD and cooldown_ready:
        return LocalOpportunity(
            OpportunityKind.FOOD_RECOVERY,
            220,
            "the resource role needs food before bounded work can resume",
        )
    return None


def village_food_production_ready(completed: Iterable[Any]) -> bool:
    """Return whether the dedicated village worker can safely run a food cycle.

    Production begins after the same safe bootstrap used by renewable workers.
    It can therefore supply breeding food before village infrastructure is
    verified; it is recurring work, not a terminal graph objective.
    """
    names = {getattr(phase, "name", "") for phase in completed}
    return {"SPAWN_BOOTSTRAP", "INITIAL_GATHERING", "BOOT_SEQUENCE"}.issubset(names)


def select_balanced_food_production_opportunity(
    signals: Any,
    state: Any,
    completed: Iterable[Any],
    cooldown_ready: bool,
) -> LocalOpportunity | None:
    """Replenish the live expedition reserve even without a saved blocker."""
    completed = tuple(completed)
    if not getattr(signals, "observed", False) or not cooldown_ready or not village_food_production_ready(completed):
        return None
    custom = getattr(state, "custom_data", {}) or {}
    strategic = custom.get("strategic_state", {}) if isinstance(custom, Mapping) else {}
    blocker = str(strategic.get("blocking_condition", "")) if isinstance(strategic, Mapping) else ""
    # The expedition hold reads live inventory, while a strategic blocker is
    # only last-known state and may be absent or cleared by unrelated work.
    # Once the food/iron phase is complete, service that same live reserve.
    expedition_ready = any(getattr(phase, "name", "") == "FOOD_AND_IRON" for phase in completed)
    if not expedition_ready and "prepared_food_32" not in blocker:
        return None
    prepared = prepared_food_reserve(signals.count)
    if prepared >= BALANCED_PREPARED_FOOD_TARGET:
        return None
    return LocalOpportunity(
        OpportunityKind.FOOD_PRODUCTION,
        BALANCED_FOOD_SCORE,
        f"prepared food reserve is {prepared}/{BALANCED_PREPARED_FOOD_TARGET}",
        target_item="minecraft:bread",
        assigned_role="balanced",
    )


def select_village_food_production_opportunity(
    food: int,
    completed: Iterable[Any],
    cooldown_ready: bool,
) -> LocalOpportunity | None:
    """Choose recovery first, then one bounded village food-production cycle."""
    if int(food) < MIN_ROLE_FOOD:
        return select_food_recovery_opportunity(food, cooldown_ready)
    if village_food_production_ready(completed) and cooldown_ready:
        return LocalOpportunity(
            OpportunityKind.FOOD_PRODUCTION,
            210,
            "the dedicated village worker can grow, cook, and bank a bounded food batch",
        )
    return None


def cooldown_ready(
    runtime: Mapping[str, Any],
    kind: OpportunityKind,
    now: float,
    cooldowns: Mapping[OpportunityKind, float],
) -> bool:
    """Return whether an opportunity has waited out its recorded cooldown."""
    attempts = runtime.get("opportunities", {})
    record = attempts.get(kind.value, {}) if isinstance(attempts, Mapping) else {}
    try:
        last_attempt = float(record.get("last_attempt", 0) or 0)
    except (AttributeError, TypeError, ValueError):
        last_attempt = 0.0
    return now - last_attempt >= cooldowns[kind]


def reachable_farm_location(signals: Any) -> tuple[int, int, int] | None:
    """Prefer the maintained nearby plot over an incidental nearest crop.

    Its checkpoint identifies where to inspect, not proof that crops remain.
    The crop executor still verifies terrain and crop identity before work.
    """
    known = signals.known_farm_location
    if known is not None and hypot(known[0] - signals.position[0], known[2] - signals.position[2]) <= 64:
        return known
    return signals.crop_location


def _banked_total(cycle: Any, fallback: int) -> int:
    """Read the cumulative bank from the public food-cycle result contract."""
    for name in ("total_food_banked", "total_banked", "food_banked", "banked"):
        try:
            value = getattr(cycle, name)
            if value is not None:
                return max(fallback, int(value))
        except (AttributeError, TypeError, ValueError):
            continue
    return fallback


def run_village_food_production(
    client: Any,
    state: Any,
    runtime: Mapping[str, Any],
) -> tuple[bool, str, int, int]:
    """Run one public food-supply cycle and return durable banked totals.

    The import remains local while the core food-supply module lands, keeping
    scheduler importability independent of merge order.
    """
    from ..common.food_supply import run_food_cycle

    before = int(runtime.get("food_banked", 0) or 0)
    cycle = run_food_cycle(client, state)
    after = _banked_total(cycle, before)
    return bool(cycle.success), str(cycle.detail), before, after


def _top_up_carrots(client: Any, state: Any, inventory: Mapping[str, int]) -> bool:
    """Return whether a withdrawal was attempted and needs reconciliation."""
    from ..common.home_respawn import withdraw_from_home_containers
    from .armor_recovery import _home
    from .pack_upkeep import CARRY_LIMITS, home_stock
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    carried = int(inventory.get(CARROT, 0) or 0)
    limit = CARRY_LIMITS[CARROT]
    anchor = _home(state)
    if carried >= limit or anchor is None or home_stock(client, state, anchor, CARROT) <= 0:
        return False
    withdraw_from_home_containers(client, state, CARROT, limit, origin=anchor,
                                  radius=HOME_RADIUS, max_vertical=HOME_VERTICAL, recovery=True)
    return True


def _meal_counts(inventory):
    """Keep a missing inventory distinct from an observed empty inventory."""
    if inventory is None:
        return {"reserve": None, "wheat": None, "carrots": None}

    def count(item):
        return int(inventory.get(item, 0) or 0)

    return {"reserve": prepared_food_reserve(count), "wheat": count("minecraft:wheat"),
            "carrots": count(CARROT)}


def observe_food_cycle(source, initial, final, *, cycle=None, origin=None):
    """Summarize only inventory snapshots the task already used for its decision."""
    try:
        fields = {"source": source, "reserve_target": BALANCED_PREPARED_FOOD_TARGET}
        for when, inventory in (("before", initial), ("after", final)):
            fields.update({f"{key}_{when}": value for key, value in _meal_counts(inventory).items()})
        if source == "crop_farm":
            for item in ("wheat", "carrots"):
                fields[f"{item}_harvested"] = (
                    max(0, fields[f"{item}_after"] - fields[f"{item}_before"])
                    if final is not None else None
                )
        else:
            default = None if final is None else 0
            for item in ("wheat_harvested", "other_edible_crops_harvested", "bread_crafted"):
                fields[item] = getattr(cycle, item, default)
        print(f"FOOD: {source} reserve={fields['reserve_before']}->{fields['reserve_after']}"
              f"/{fields['reserve_target']} wheat_harvested={fields['wheat_harvested']}"
              f" carrots={fields['carrots_before']}->{fields['carrots_after']}")
        observability.emit_event("food_cycle_observed", origin=origin, **fields)
    except Exception:
        pass  # Reporting must never change a completed action's result.


def _retry_food_sources(client, wheat):
    """Only switch to ordinary reserve work with fresh grain and output space."""
    from ..inventory_evidence import observed_free_slots, _carried_slots

    try:
        raw = client.transport.dispatch("get_inventory", {})
        if (observed_free_slots(raw) or 0) < 2:
            return False
        return sum(s["count"] for s in _carried_slots(raw) if s["id"] == "minecraft:wheat") == wheat
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def run_balanced_food_production(
    client: Any,
    state: Any,
) -> tuple[bool, str, int, int]:
    """Run one food cycle while retaining the required expedition reserve.

    Prepare carried grain before collecting more ingredients. A refused
    local craft must not turn into another farm trip with a full pack.
    """
    from ..common.food_supply import run_food_cycle
    from ..common.livestock_food import run_livestock_food_cycle

    def observed_inventory() -> tuple[Mapping[str, int], int]:
        inventory = get_inventory(client)
        return inventory, prepared_food_reserve(lambda item: inventory.get(item, 0))

    try:
        inventory, before = observed_inventory()
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        observe_food_cycle("inventory_unavailable", None, None)
        return False, "current inventory unavailable; food production deferred", 0, 0
    initial = dict(inventory)
    custom = getattr(state, "custom_data", None)
    stalled = custom.pop("stalled_bread_wheat", None) if isinstance(custom, dict) else None
    if before >= BALANCED_PREPARED_FOOD_TARGET:
        observe_food_cycle("already_stocked", initial, initial)
        return False, "expedition food reserve already met", before, before
    available = before
    if _top_up_carrots(client, state, inventory):
        try:
            inventory, available = observed_inventory()
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            observe_food_cycle("carrot_top_up", initial, None)
            return False, "could not verify prepared food after the carrot top-up", before, before
        if available >= BALANCED_PREPARED_FOOD_TARGET:
            observe_food_cycle("carrot_top_up", initial, inventory)
            return True, f"topped up carrots from home storage ({before} -> {available})", before, available
    wheat = inventory.get("minecraft:wheat", 0)
    if wheat >= 3 and stalled == wheat and _retry_food_sources(client, wheat):
        observe_food_cycle("bread_stalled_retry_sources", initial, inventory)
    elif wheat >= 3:
        try:
            cycle = run_food_cycle(
                client, state,
                personal_food_reserve=BALANCED_PREPARED_FOOD_TARGET,
                carried_wheat_only=True,
            )
            final, after = observed_inventory()
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            observe_food_cycle("carried_wheat", initial, None)
            return False, "could not verify prepared food after the carried-wheat attempt", before, before
        if (isinstance(custom, dict) and after == available and final.get("minecraft:wheat") == wheat
                and str(cycle.detail).startswith("carried wheat produced no verified bread")):
            custom["stalled_bread_wheat"] = wheat
        observe_food_cycle("carried_wheat", initial, final, cycle=cycle)
        return after > before, str(cycle.detail), before, after
    livestock = run_livestock_food_cycle(
        client,
        state,
        prepared_now=available,
        target=BALANCED_PREPARED_FOOD_TARGET,
    )
    try:
        final, available = observed_inventory()
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        observe_food_cycle("livestock", initial, None)
        return False, "could not verify food before farm travel", before, before
    if available >= BALANCED_PREPARED_FOOD_TARGET:
        observe_food_cycle("livestock", initial, final)
        return True, str(livestock.detail), before, available
    cycle = run_food_cycle(
        client,
        state,
        personal_food_reserve=BALANCED_PREPARED_FOOD_TARGET,
        reserve_mode=True,
    )
    try:
        final, after = observed_inventory()
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        observe_food_cycle("food_production", initial, None, cycle=cycle)
        return False, "could not verify prepared food after production", before, before
    observe_food_cycle("food_production", initial, final, cycle=cycle)
    detail = f"{livestock.detail}; {cycle.detail}"
    return after > before, detail, before, after


def run_food_production(
    client: Any,
    state: Any,
    runtime: Mapping[str, Any],
    assigned_role: str,
) -> tuple[bool, str, int, int]:
    """Route balanced reserve work separately from a fleet banking cycle."""
    if assigned_role == "balanced":
        return run_balanced_food_production(client, state)
    return run_village_food_production(client, state, runtime)


def _food_level(client: Any) -> int:
    try:
        state = client.transport.dispatch("get_state", {})
    except Exception:
        return 0
    if not isinstance(state, Mapping):
        return 0
    try:
        return int(state.get("food_level", state.get("food", 0)) or 0)
    except (TypeError, ValueError):
        return 0


def _health(client: Any) -> float:
    try:
        state = client.transport.dispatch("get_state", {})
    except Exception:
        return 20.0
    if not isinstance(state, Mapping):
        return 20.0
    try:
        return float(state.get("health", 20.0) or 0.0)
    except (TypeError, ValueError):
        return 20.0


#: Storage and farm recovery only reach this far from the bot.
HOME_FOOD_REACH = 96.0


def _outside_overworld(live: Any) -> bool:
    """Home, farms and food storage are Overworld coordinates."""
    if not isinstance(live, Mapping):
        return False
    dimension = str(live.get("dimension") or "").lower()
    return bool(dimension) and "overworld" not in dimension


def _distance_and_health(client: Any, home) -> tuple[float, float] | None:
    """Return (distance to home, health), or None when either is unknown.

    Unknown outside the Overworld: home coordinates mean nothing there.
    """
    if home is None:
        return None
    try:
        live = client.transport.dispatch("get_state", {})
        if _outside_overworld(live):
            return None
        position = live.get("block_position", live.get("position", {}))
        return (hypot(float(position["x"]) - home[0], float(position["z"]) - home[2]),
                float(live.get("health", 0) or 0))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _within_home_reach(client: Any, home) -> bool:
    observed = _distance_and_health(client, home)
    return observed is not None and observed[0] <= HOME_FOOD_REACH


def _return_home_for_food(client: Any, home) -> bool:
    """Walk a hungry, able bot back into reach of its farm and storage.

    Live A1 2026-10-18..20: each search centred on wherever the bot stood, so
    it drifted 140+ blocks into jagged peaks, out of reach of its own farm
    and 3159 banked carrots, and failed 394 searches in a day. Below 10
    health the long walk is skipped and the caller searches locally.
    """
    observed = _distance_and_health(client, home)
    if observed is None or observed[0] <= HOME_FOOD_REACH or observed[1] < 10.0:
        return False
    from ..common.navigation import recovery_goto
    from ..common.staged_approach import staged_goto

    # Baritone rejects an exact goal in unloaded terrain, so a single goto
    # from 154 blocks out failed in four seconds (live A1 2026-10-20). Walk
    # in legs; partial progress survives for the next cycle.
    print(f"RECOVERY: hungry {observed[0]:.0f} blocks from home; returning to its farm and food storage first")
    live = client.transport.dispatch("get_state", {})
    position = live.get("block_position", live.get("position", {}))
    origin = tuple(int(position[axis]) for axis in ("x", "y", "z"))
    target = tuple(int(round(value)) for value in home)
    return staged_goto(client, target, origin, navigate=recovery_goto)


def _current_center(client: Any) -> tuple[float, float, float] | None:
    try:
        state = client.transport.dispatch("get_state", {})
    except Exception:
        return None
    if not isinstance(state, Mapping):
        return None
    position = state.get("block_position", state.get("position", {}))
    if not isinstance(position, Mapping):
        return None
    try:
        return (
            float(position["x"]),
            float(position.get("y", 64) or 64),
            float(position["z"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def run_scheduled_food_recovery(
    client: Any,
    state: Any,
    *,
    minimum_food: int = MIN_ROLE_FOOD,
    timeout: float = 120.0,
) -> tuple[bool, str, int, int]:
    """Recover food before a role enters its safety hold.

    Known storage, farm, and herd landmarks are tried first.  If those are
    unavailable, the shared bounded passive-food search gets one opportunity
    around the bot's current position.  The mining safety threshold remains
    unchanged; this only supplies the missing recovery work.
    """
    before = _food_level(client)
    if needs_regeneration_food(before, _health(client)):
        minimum_food = max(minimum_food, REGEN_FOOD)
    if before >= minimum_food:
        return True, "food already meets the mining threshold", before, before

    try:
        live = client.transport.dispatch("get_state", {})
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        live = None
    if _outside_overworld(live):
        # Live A1 2026-12-16: food recovery in the Nether walked toward the
        # Overworld home's coordinates, 572 blocks through hoglin country, and
        # died at lava level. There, only carried food is eaten in place.
        eat_until_hunger(client, minimum_food=minimum_food)
        after = _food_level(client)
        if after >= minimum_food:
            return True, "ate carried food outside the Overworld", before, after
        return False, "no carried food outside the Overworld; home food is unreachable from here", before, after

    home = _durable_food_search_anchor(state)
    _return_home_for_food(client, home)

    # A local recovery pass can bake/harvest without an expedition. Its bool
    # targets full hunger, so a partial meal still needs a fresh floor check.
    from ..common.survival_farm import local_farm_wait_reason, tend_local_farm_for_food

    tend_local_farm_for_food(client, state)
    after = _food_level(client)
    if after >= minimum_food:
        return True, "recovered food at the nearby farm", before, after

    live = client.transport.dispatch("get_state", {})
    wait_reason = local_farm_wait_reason(client, state, live)
    if wait_reason:
        client.transport.dispatch("cancel", {})
        return False, wait_reason, before, after

    if recover_food_from_known_sources(client, state, FOOD_ANIMALS):
        # Known sources eat only to 12; finish the meal from what they fetched.
        eat_until_hunger(client, minimum_food=minimum_food)
        after = _food_level(client)
        if after >= minimum_food:
            return True, "recovered food from a checkpointed source", before, after

    center = home if _within_home_reach(client, home) else _current_center(client)
    recovered = acquire_emergency_food(
        client,
        minimum_health=12.0,
        minimum_food=minimum_food,
        timeout=timeout,
        max_exploration_distance=96.0,
        exploration_center=center,
        return_to_exploration_center=True,
    )
    after = _food_level(client)
    if recovered and after >= minimum_food:
        return True, "recovered food with bounded passive search", before, after
    return False, "no safe food source was secured in the bounded recovery", before, after


__all__ = [
    "BALANCED_PREPARED_FOOD_TARGET",
    "BALANCED_FOOD_SCORE",
    "observe_food_cycle",
    "MIN_ROLE_FOOD",
    "balanced_prepared_food_hold_reason",
    "cooldown_ready",
    "reachable_farm_location",
    "run_scheduled_food_recovery",
    "run_balanced_food_production",
    "run_food_production",
    "run_village_food_production",
    "select_food_recovery_opportunity",
    "select_balanced_food_production_opportunity",
    "select_village_food_production_opportunity",
    "village_food_production_ready",
]
