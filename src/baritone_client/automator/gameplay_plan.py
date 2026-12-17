"""Plan the next verified milestone from the graph and the current observation."""

from __future__ import annotations

from dataclasses import dataclass

from .end_readiness import FleetRole, GATEWAY_PEARLS
from .local_opportunity import OpportunityKind as Kind
from .state_manager import Phase


@dataclass(frozen=True)
class EyeNeeds:
    eyes_needed: int
    pearls_missing: int
    rods_needed: int
    rods_missing: int


def eye_needs(eyes: int, pearls: int, powder: int, rods: int) -> EyeNeeds:
    """Plan for the remaining eyes and a round trip through the End gateway."""
    remaining = max(0, 12 - eyes)
    required = max(0, remaining - powder + 1) // 2
    return EyeNeeds(remaining, max(0, remaining + GATEWAY_PEARLS - pearls), required, max(0, required - rods))


EXPEDITIONS = (Phase.NETHER_AND_BLAZE, Phase.WORLD_UNLOCK)
URGENT = frozenset((Kind.SELF_DEFENSE, Kind.FOOD_RECOVERY, Kind.PREVENTIVE_SLEEP))


def focus_frontier(planner, candidates, completed, role):
    """Walk backward from world unlock, never making an ineligible phase runnable.

    An abandoned prerequisite must reach the controller's paced rearm path
    even while an unrelated sibling (e.g. village infrastructure) is runnable.
    """
    if role is not FleetRole.BALANCED or Phase.WORLD_UNLOCK in completed:
        return candidates, False
    graph = {obj.phase: obj for obj in planner.objectives}
    if Phase.WORLD_UNLOCK not in graph:
        return candidates, False
    pending = [Phase.WORLD_UNLOCK]
    needed = set()
    while pending:
        phase = pending.pop()
        if phase in needed or phase in completed:
            continue
        needed.add(phase)
        if phase in graph:
            pending.extend(graph[phase].requires)
    return [obj for obj in candidates if obj.phase in needed], True


@dataclass(frozen=True)
class Capability:
    """One available provider for a need, with its own possible dependencies.

    The existing provider selector verifies the real preconditions. An edge
    permits considering the provider, never executing it without that check.
    """
    effect: str
    requires: tuple[str, ...] = ()


CAPABILITIES = {
    Kind.FOOD_PRODUCTION: Capability("meals", ("crops", "fuel", "space", "protection")),
    Kind.FARM_PLOT: Capability("crops", ("space",)),
    Kind.CHARCOAL_SUPPLY: Capability("fuel", ("space",)),
    Kind.CROP_FARM: Capability("crops", ("space",)),
    Kind.WOOD_FARM: Capability("fuel", ("space",)),
    Kind.GOLD_TRIP: Capability("gold", ("mining_kit", "space", "protection")),
    Kind.MINING_PREP: Capability("mining_kit", ("iron", "space")),
    Kind.IRON_REFILL: Capability("iron", ("space", "protection")),
    Kind.FURNACE_BANK: Capability("gold"),
    Kind.ARMOR_UPKEEP: Capability("protection"),
    Kind.PACK_UPKEEP: Capability("space"),
}


def providers(*requirements):
    """Bounded backward search through alternative producers and their inputs."""
    needs, actions = set(requirements), set()
    # The same furnace can finish food or gold.
    if "meals" in needs:
        actions.add(Kind.FURNACE_BANK)
    while True:
        found = {kind for kind, spec in CAPABILITIES.items() if spec.effect in needs} - actions
        if not found:
            return frozenset(actions)
        actions.update(found)
        for kind in found:
            needs.update(CAPABILITIES[kind].requires)


@dataclass(frozen=True)
class TurnPlan:
    phase: Phase | None = None
    step: str = ""
    hold: str = ""
    allowed: frozenset[Kind] | None = None
    ward_gate: str = "not_evaluated"
    eyes: EyeNeeds | None = None

    def allows(self, job):
        if job.kind in URGENT or self.allowed is None:
            return True
        if job.kind is Kind.PACK_UPKEEP and job.target_item != "pack_space":
            return False
        return job.kind in self.allowed


def plan_turn(phase, signals, *, focused, optional_spent, resupply, food_check, ward_check):
    """Project a single turn. Handlers still prove each milestone in the world."""
    if phase not in EXPEDITIONS:
        if focused and (phase is None or optional_spent):
            return TurnPlan(phase, "execute" if phase else "rearm", allowed=frozenset())
        return TurnPlan(phase, "maintain" if focused else "")
    dimension = signals.dimension.removeprefix("minecraft:")
    if signals.observed and dimension in ("the_end", "end", "the_nether", "nether"):
        return TurnPlan(phase, "resume_in_dimension", allowed=frozenset())
    if not signals.observed or not signals.inventory_observed or dimension != "overworld":
        return TurnPlan(phase, "observe", "waiting for current dimension and inventory", frozenset())

    count = signals.count
    eyes = eye_needs(*(count("minecraft:" + item) for item in
                      ("ender_eye", "ender_pearl", "blaze_powder", "blaze_rod")))
    nether = phase is Phase.NETHER_AND_BLAZE
    if nether and count("minecraft:blaze_rod") >= 6:
        return TurnPlan(phase, "verify_return", allowed=frozenset())
    need_blaze_trip = nether or (resupply and eyes.rods_missing > 0)
    food = food_check(signals)
    if food:
        # Permit a secondary gold offer only during Nether preparation.
        available = providers("meals")
        if need_blaze_trip:
            available = available | {Kind.GOLD_TRIP}
        return TurnPlan(phase, "meals", food, available, eyes=eyes)
    if need_blaze_trip:
        ward = ward_check()
        if ward:
            return TurnPlan(phase, "gold", ward, providers("gold"), "held", eyes)
    # Keep verification first, then allow one tidy before seeking pearls.
    from .iron_stockpile import ROOM_WANTED

    free = signals.free_pack_slots
    crowded = type(free) is int and 0 <= free < ROOM_WANTED
    if not optional_spent and (free == 0 or (not need_blaze_trip and crowded)):
        return TurnPlan(phase, "make_room", allowed=providers("space"), eyes=eyes)
    if need_blaze_trip:
        # Optional equipment work needs a verified pack observation. A
        # missing slot count must not start speculative storage work.
        allowed = (providers("space", "protection") if not optional_spent and signals.free_pack_slots is not None
                   else frozenset())
        return TurnPlan(phase, "blaze_supply", "", allowed, "no_hold", eyes)
    if eyes.rods_missing:
        step = "check_blaze_storage"
    elif eyes.pearls_missing:
        step = "acquire_pearls"
    elif eyes.eyes_needed:
        step = "craft_eyes"
    else:
        step = "reach_end"
    return TurnPlan(phase, step, allowed=frozenset(), eyes=eyes)


def select_provider(plan, offers, runtime):
    """Rank only enabled actions, using measured costs to break equivalent ties.

    Two verified zero-yield attempts allow a different provider to take a
    turn. A failed approach never removes the only remaining provider.
    Recovery, cooldown and admission checks precede this choice.
    """
    if not offers:
        return None
    if plan is None or plan.allowed is None:
        return max(offers, key=lambda offer: offer.score)
    history = runtime.get("expedition_actions")
    history = history if isinstance(history, dict) else {}

    def rank(offer):
        record = history.get(offer.kind.value)
        stalls, elapsed = 0, 0
        if isinstance(record, dict):
            if type(record.get("stalls")) is int:
                stalls = record["stalls"]
            if type(record.get("elapsed_ms")) is int:
                elapsed = record["elapsed_ms"]
        return (stalls < 2, offer.score, -elapsed)

    # A gold trip can be reported as competing for the same window but
    # cannot consume a food recovery turn while the reserve is still low.
    return max((job for job in offers if plan.allows(job)
                and not (plan.step == "meals" and job.kind is Kind.GOLD_TRIP)),
               key=rank, default=None)


def remember_action(runtime, plan, outcome, elapsed):
    """Keep only the last cost and a bounded streak per known capability."""
    kind = outcome.opportunity.kind
    if kind in URGENT:
        return
    if plan.step in ("maintain", "make_room", "blaze_supply"):
        runtime["optional_before_phase"] = plan.phase.name
    if kind not in CAPABILITIES or plan.phase not in EXPEDITIONS:
        return
    history = runtime.get("expedition_actions")
    if not isinstance(history, dict):
        history = runtime["expedition_actions"] = {}
    prior = history.get(kind.value)
    stalls = prior.get("stalls", 0) if isinstance(prior, dict) else 0
    # A tidy reports the missing slots, which shrink on success.
    shrinks = kind is Kind.PACK_UPKEEP
    progressed = (outcome.success is True and type(outcome.before) is int and type(outcome.after) is int
                  and (outcome.before - outcome.after if shrinks else outcome.after - outcome.before) > 0)
    history[kind.value] = {
        "stalls": 0 if progressed else min(8, 1 + (stalls if type(stalls) is int else 0)),
        "elapsed_ms": max(0, int(elapsed * 1000)),
    }
