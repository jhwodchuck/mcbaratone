"""State-driven scheduling and bounded local farming opportunities.

The objective graph remains authoritative. This module supplies preference,
never completion: every phase must still pass its handler and verifier.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from ..common import nether_activity
from ..common.combat import get_nearby_entities
from ..common.standoff import reaching_threats
from ..common.husbandry import BREEDING_FOOD, breed_nearby
from ..common.forestry import run_wood_cycle
from ..common.inventory import get_inventory
from ..common.navigation import find_nearby_block, goto
from ..common.piglin_ward import nether_ward_hold_reason
from ..common.storage_organizer import run_quartermaster_cycle
from ..observability import job_attempt
from .expedition_observation import observed_data
from . import gameplay_plan, goal_reservations, local_upkeep, station_jobs, utility_jobs, verification_backoff, unlock_recovery
from . import animal_pen, bow_kit, gear_recycling, home_works, iron_stockpile, mining_prep, storm_rest
from .end_readiness import (
    FleetRole, allows_local_work, fleet_role, record_readiness,
    role_focused_candidates,
)
from .fleet_coverage import borrowed_specialty_roles, configured_specialty_roles
from . import aid_response, armor_upkeep, camp_breaker, food_opportunity, house_upkeep, mutual_aid, pack_upkeep
from .common.role_opportunities import run_role_opportunity
from .common.crop_opportunity import run_crop_opportunity
from .iron_scheduler import run_scheduled_iron_cycle
from .local_opportunity import (
    LocalOpportunity, OpportunityKind, local_work_blockers, local_work_hold_reason,
    record_opportunity_result, JOB_COOLDOWNS, scheduler_runtime,
)
from .safety_recovery import run_self_defense
from .objective import Objective
from .scheduler_diagnostics import DecisionTrace
from .state_manager import Phase
from .specialty_scheduler import select_profile_specialty_opportunities, select_specialty_opportunity
from .work_progress import productive_snapshot, record_productive_attempt
from .work_retry import prioritize_recovery, retry_cooldown
CROP_BLOCKS = ("minecraft:wheat", "minecraft:carrots", "minecraft:potatoes", "minecraft:beetroots")
_ROLE_OPPORTUNITY_KINDS = frozenset({OpportunityKind.END_SUPPLY, OpportunityKind.NETHER_SUPPLY,
    OpportunityKind.ENCHANTING_XP, OpportunityKind.DIMENSION_ENTRY, OpportunityKind.ENCHANTING_MATERIAL,
    OpportunityKind.END_FRONTIER, OpportunityKind.END_CITY_ROUTE})
LEATHER_ANIMALS = {
    "cow", "mooshroom", "horse", "donkey", "mule", "llama",
}
@dataclass(frozen=True)
class GameSignals:
    """One best-effort snapshot used for a single scheduling decision."""

    observed: bool = False
    entities_observed: bool = False
    dimension: str = ""
    difficulty: str = ""
    biome: str = ""
    health: float = 0.0
    food: int = 0
    experience_level: int = 0
    world_time: int = 0
    position: Tuple[int, int, int] = (0, 64, 0)
    inventory: Mapping[str, int] = field(default_factory=dict)
    animals: Mapping[str, int] = field(default_factory=dict)
    adult_animals: Mapping[str, int] = field(default_factory=dict)
    adult_villagers: int = 0
    nearby_hostiles: int = 0
    crop_location: Optional[Tuple[int, int, int]] = None
    crop_block: str = ""
    known_farm_location: Optional[Tuple[int, int, int]] = None
    known_portal: bool = False
    free_pack_slots: Optional[int] = None
    inventory_observed: bool = True

    def count(self, item_id: str) -> int:
        """Return an inventory count without trusting value types."""
        try:
            return max(0, int(self.inventory.get(item_id, 0) or 0))
        except (TypeError, ValueError):
            return 0

    def animal_pairs(self) -> Dict[str, int]:
        """Breedable adult pairs whose food is currently carried."""
        pairs: Dict[str, int] = {}
        for family, count in self.adult_animals.items():
            food = BREEDING_FOOD.get(family)
            if food and int(count) >= 2 and self.count(food) >= 2:
                pairs[family] = int(count) // 2
        return pairs

    def local_work_blockers(self) -> Tuple[str, ...]:
        """Name every condition currently preventing local side work."""
        return local_work_blockers(self)

    @property
    def safe_for_local_work(self) -> bool:
        """Local side work is allowed only with a comfortable safety margin."""
        return not self.local_work_blockers()


@dataclass(frozen=True)
class PhaseScore:
    """Explainable signal contribution to one runnable phase."""

    value: float
    reasons: Tuple[str, ...] = ()


@dataclass(frozen=True)
class OpportunityResult:
    """Evidence recorded after a local opportunity attempt."""

    opportunity: LocalOpportunity
    success: bool
    detail: str
    before: int = 0
    after: int = 0


@dataclass(frozen=True)
class SchedulingDecision:
    """One scheduler turn: either local work or a runnable objective."""

    objective: Optional[Objective] = None
    opportunity_result: Optional[OpportunityResult] = None
    score: float = 0.0
    reasons: Tuple[str, ...] = ()
    role_hold: bool = False

    @property
    def local_work(self) -> bool:
        return self.opportunity_result is not None

    @property
    def summary(self) -> str:
        if self.opportunity_result is not None:
            result = self.opportunity_result
            status = "verified" if result.success else "deferred"
            return (
                f"ADAPTIVE WORK: {result.opportunity.kind.value} {status}: "
                f"{result.opportunity.reason} ({result.detail})"
            )
        if self.objective is None:
            if self.reasons:
                return f"END READINESS HOLD: {'; '.join(self.reasons)}"
            return "ADAPTIVE PHASE: no runnable objective"
        explanation = "; ".join(self.reasons) or "stable graph fallback"
        return (
            f"ADAPTIVE PHASE: selected {self.objective.phase.name} "
            f"(score={self.score:.1f}; {explanation})"
        )


def _unwrap(response: Any) -> Mapping[str, Any]:
    return observed_data(response) or {}


def _position(snapshot: Mapping[str, Any]) -> Tuple[int, int, int]:
    raw = snapshot.get("block_position", snapshot.get("position", {}))
    raw = raw if isinstance(raw, Mapping) else {}
    try:
        return (
            int(float(raw.get("x", 0) or 0)),
            int(float(raw.get("y", 64))),
            int(float(raw.get("z", 0) or 0)),
        )
    except (TypeError, ValueError):
        return (0, 64, 0)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _coordinate(value: Any) -> Optional[Tuple[int, int, int]]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        return tuple(int(float(part)) for part in value)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


def _known_farm(state: Any) -> Optional[Tuple[int, int, int]]:
    custom = getattr(state, "custom_data", {}) or {}
    direct = _coordinate(custom.get("farm_location"))
    if direct is not None:
        return direct
    wheat_farm = custom.get("wheat_farm", {})
    if isinstance(wheat_farm, Mapping):
        origin = _coordinate(wheat_farm.get("origin"))
        if origin is not None:
            return origin
    structures = custom.get("structures", {})
    if isinstance(structures, Mapping):
        source = structures.get("food_source", {})
        if isinstance(source, Mapping):
            return _coordinate(source.get("location"))
    return None


def _known_portal(state: Any) -> bool:
    custom = getattr(state, "custom_data", {}) or {}
    if custom.get("nether_portal"):
        return True
    locations = custom.get("locations", {})
    return isinstance(locations, Mapping) and bool(locations.get("nether_portal"))


def _family(entity_type: object) -> str:
    path = str(entity_type or "").lower().split(":", 1)[-1]
    for family in BREEDING_FOOD:
        if path == family or path.endswith(f"_{family}"):
            return family
    return ""


def collect_game_signals(client: Any, resources: Any, state: Any) -> GameSignals:
    """Collect live scheduling inputs, falling back to fixed priorities on error."""
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    try:
        snapshot = _unwrap(client.transport.dispatch("get_state", {}))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return GameSignals()
    if not snapshot or snapshot.get("error"):
        return GameSignals()

    try:
        inventory = resources.refresh_inventory()
        fresh = isinstance(inventory, Mapping) and getattr(resources, "inventory_observed", True) is True
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        fresh = False
    if not fresh:
        inventory = {}

    try:
        entities = get_nearby_entities(client, radius=24, raise_on_error=True)
        entities_observed = True
    except Exception:
        entities = []
        entities_observed = False

    animals: Dict[str, int] = {}
    adult_animals: Dict[str, int] = {}
    villagers = 0
    for entity in entities:
        entity_type = str(entity.get("type", "")).lower()
        if entity_type == "minecraft:villager" and not bool(entity.get("is_baby")):
            villagers += 1
        family = _family(entity_type)
        if family:
            animals[family] = animals.get(family, 0) + 1
            if not bool(entity.get("is_baby")):
                adult_animals[family] = adult_animals.get(family, 0) + 1

    try:
        threats = reaching_threats(client, entities, dict(snapshot))
    except Exception:
        threats = []
        entities_observed = False

    dimension = str(snapshot.get("dimension", ""))
    crop_location = None
    if "overworld" in dimension:
        crop_location = find_nearby_block(client, list(CROP_BLOCKS), radius=24)
    crop_block = ""
    if crop_location is not None:
        try:
            crop_block = str(
                _unwrap(
                    client.transport.dispatch(
                        "get_block",
                        {
                            "x": crop_location[0],
                            "y": crop_location[1],
                            "z": crop_location[2],
                        },
                    )
                ).get("id", "")
            )
        except Exception:
            crop_block = ""

    return GameSignals(
        observed=True,
        entities_observed=entities_observed,
        dimension=dimension,
        difficulty=str(snapshot.get("difficulty", "")).lower(),
        biome=str(snapshot.get("biome", "")),
        health=_as_float(snapshot.get("health", 0) or 0),
        food=_as_int(snapshot.get("food_level", snapshot.get("food", 0)) or 0),
        experience_level=_as_int(snapshot.get("experience_level", 0) or 0),
        world_time=_as_int(snapshot.get("world_time", 0) or 0),
        position=_position(snapshot),
        inventory=dict(inventory),
        inventory_observed=fresh, free_pack_slots=getattr(resources, "observed_free_slots", None) if fresh else None,
        animals=animals,
        adult_animals=adult_animals,
        adult_villagers=villagers,
        nearby_hostiles=len(threats),
        crop_location=crop_location,
        crop_block=crop_block,
        known_farm_location=_known_farm(state),
        known_portal=_known_portal(state),
    )


def score_phase(phase: Phase, signals: GameSignals) -> PhaseScore:
    """Return live utility for a runnable phase without changing eligibility."""
    if not signals.observed:
        return PhaseScore(0.0, ())

    score = 0.0
    reasons = []
    inventory = signals.inventory

    def add(points: float, reason: str) -> None:
        nonlocal score
        score += points
        reasons.append(reason)

    if phase is Phase.NETHER_AND_BLAZE:
        if "the_nether" in signals.dimension or signals.dimension.endswith(":nether"):
            add(120, "already in the Nether")
        if signals.known_portal:
            add(22, "verified portal is known")
        if signals.count("minecraft:obsidian") >= 10:
            add(20, "portal obsidian is carried")
        if signals.count("minecraft:flint_and_steel") >= 1:
            add(12, "portal ignition is carried")
        rods = signals.count("minecraft:blaze_rod")
        if 0 < rods < 6:
            add(30, "blaze-rod objective is already in progress")

    elif phase is Phase.ENCHANTING_PIPELINE:
        leather_adults = sum(
            count
            for family, count in signals.adult_animals.items()
            if family in LEATHER_ANIMALS
        )
        if leather_adults:
            add(35, "leather animals are nearby")
        if any(family in LEATHER_ANIMALS for family in signals.animal_pairs()):
            add(45, "a renewable leather pair can be bred now")
        if signals.count("minecraft:leather") or signals.count("minecraft:paper"):
            add(12, "book materials are already carried")
        if signals.count("minecraft:diamond") >= 2:
            add(18, "enchanting-table diamonds are carried")
        if signals.experience_level >= 20:
            add(12, "experience is already accumulated")

    elif phase is Phase.VILLAGER_INFRA:
        if signals.adult_villagers >= 2:
            add(110, "two adult villagers are nearby")
            if signals.crop_location or signals.known_farm_location:
                add(20, "a crop supply is available for breeding")
            if signals.count("minecraft:bread") >= 6:
                add(25, "breeding bread is carried")
            elif signals.count("minecraft:wheat") >= 18:
                add(18, "breeding wheat is carried")

    elif phase is Phase.XP_ENGINE:
        if signals.experience_level >= 20:
            add(20, "high experience makes XP infrastructure timely")
        if signals.count("minecraft:lapis_lazuli"):
            add(8, "lapis is ready for the XP loop")

    elif phase is Phase.IRON_FARM:
        if signals.adult_villagers >= 3:
            add(70, "an iron-farm villager population is nearby")
        if signals.count("minecraft:iron_ingot") < 16:
            add(8, "iron reserves are low")

    elif phase is Phase.TOOL_PERFECTION:
        if signals.experience_level >= 30:
            add(35, "level 30 is available for tool work")
        if signals.count("minecraft:emerald") >= 16:
            add(20, "trading emeralds are carried")

    elif phase is Phase.WORLD_UNLOCK:
        eyes = signals.count("minecraft:ender_eye")
        pearls = signals.count("minecraft:ender_pearl")
        if eyes:
            add(min(48, eyes * 4), "Eyes of Ender are already carried")
        elif pearls:
            add(min(24, pearls * 2), "ender pearls are already carried")
        if "the_end" in signals.dimension or signals.dimension.endswith(":end"):
            add(120, "already in the End")

    elif phase is Phase.MEGABASE_INIT:
        if signals.count("minecraft:beacon"):
            add(45, "a beacon is available")
        if signals.count("minecraft:shulker_box"):
            add(20, "bulk storage is available")

    # A modest inventory-density signal prefers work whose ingredients are
    # already in hand without overpowering the explicit opportunity rules.
    if phase in {Phase.TERRAFORM, Phase.CITY_BUILD} and len(inventory) >= 20:
        add(5, "inventory is stocked for construction")

    return PhaseScore(score, tuple(reasons))


class AdaptiveScheduler:
    """Select explainable live objectives and recurring local farm work."""

    _COOLDOWNS = JOB_COOLDOWNS
    _BORROWED_SPECIALTY_COOLDOWN = 300.0

    def __init__(self, client: Any, resources: Any, state: Any):
        self.client = client
        self.resources = resources
        self.state = state

    def observe(self) -> GameSignals:
        signals = collect_game_signals(self.client, self.resources, self.state)
        mutual_aid.publish_requests(self.state, signals)
        animal_pen.guard_pen(self.client, self.state)
        return signals

    @job_attempt
    def next_step(self, planner: Any) -> SchedulingDecision:
        """Observe once, run useful local work, or choose a runnable objective."""
        from ..common.path_lighting import check_path_light

        check_path_light(self.client)
        signals = self.observe()
        completed = tuple(planner.completed_phases())
        role = fleet_role(self.state)
        if signals.observed and signals.inventory_observed:
            record_readiness(
                self.state,
                signals.inventory,
                completed=completed,
                known_portal=signals.known_portal,
            )
        trace = DecisionTrace(self.state, role, signals, completed, self._COOLDOWNS)
        candidates, focus_reason, role_complete = role_focused_candidates(
            planner.runnable(), planner.objectives, completed, role,
        )
        candidates, focused = gameplay_plan.focus_frontier(planner, candidates, completed, role)
        if focused:
            focus_reason = "dependency of world unlock" if candidates else "awaiting objective recovery"

        def utility(candidate):
            score = self.objective_score(candidate, signals)
            trace.phases.append((candidate, score))
            return score

        objective = planner.select(candidates, utility=utility)
        from .blaze_resupply import requires_trip
        goal = objective.phase if objective and role is FleetRole.BALANCED else None
        runtime = self._runtime()
        plan = gameplay_plan.plan_turn(
            goal, signals, focused=focused,
            optional_spent=goal is not None and runtime.get("optional_before_phase") == goal.name,
            resupply=goal is Phase.WORLD_UNLOCK and requires_trip(self.client, self.state, signals),
            food_check=food_opportunity.balanced_prepared_food_hold_reason,
            ward_check=lambda: nether_ward_hold_reason(self.client, self.state, signals.dimension),
        )
        goal_reservations.set_goal(self.state, objective.phase if objective else None)
        plan = verification_backoff.pace(self.state, objective, signals, plan)
        plan = unlock_recovery.pace(self.state, signals, plan)
        trace.plan, trace.ward_gate, hold = plan, plan.ward_gate, plan.hold
        if allows_local_work(role):
            opportunity = self.select_local_opportunity(signals, completed, role=role, trace=trace, plan=plan)
            # Pace a blocked departure without charging a trip failure or cooldown.
            if (opportunity and opportunity.kind in (OpportunityKind.GOLD_TRIP, OpportunityKind.IRON_REFILL,
                                                      OpportunityKind.IRON_MINE)
                    and storm_rest.defer_mining(self.client, self.state)):
                hold = f"{opportunity.kind.value} deferred for sleep or nearby phantoms"
                trace.mining_reasons[opportunity.kind.value] = "sleep_or_phantoms"
            elif opportunity is not None:
                trace.emit(local=opportunity)
                start = time.monotonic()
                outcome = self.run_local_opportunity(opportunity)
                gameplay_plan.remember_action(runtime, plan, outcome, time.monotonic() - start)
                return SchedulingDecision(opportunity_result=outcome)
        if hold:
            trace.emit(objective=objective, hold=hold)
            camp_breaker.clear_holds(self.state)
            return SchedulingDecision(reasons=(hold,), role_hold=True)
        if objective is None:
            # A hold is a decision to do nothing; say why, and bound repeats.
            hold_reason = local_work_hold_reason(signals)
            reasons = ((focus_reason,) if focus_reason else ()) + (hold_reason,)
            trace.emit(hold="; ".join(reasons))
            (camp_breaker.note_hold(self.client, self.state, hold_reason) if local_work_blockers(signals) else camp_breaker.clear_holds(self.state))
            return SchedulingDecision(reasons=reasons, role_hold=role_complete)
        camp_breaker.clear_holds(self.state)
        runtime.pop("optional_before_phase", None)
        self.record_decision(objective, signals)
        contribution = score_phase(objective.phase, signals)
        reasons = contribution.reasons or ("stable graph fallback",)
        if focus_reason:
            reasons = (focus_reason, *reasons)
        trace.emit(objective=objective, focus=focus_reason)
        return SchedulingDecision(objective=objective, score=self.objective_score(objective, signals), reasons=reasons)

    @staticmethod
    def objective_score(objective: Objective, signals: GameSignals) -> float:
        """Blend stable graph priority with a stronger live opportunity score."""
        return float(objective.priority * 10) + score_phase(objective.phase, signals).value

    def record_decision(self, objective: Objective, signals: GameSignals) -> None:
        contribution = score_phase(objective.phase, signals)
        runtime = self._runtime()
        runtime["last_decision"] = {
            "phase": objective.phase.name,
            "fleet_role": fleet_role(self.state).value,
            "score": self.objective_score(objective, signals),
            "signals": list(contribution.reasons) or ["stable graph fallback"],
            "timestamp": time.time(),
        }

    def select_local_opportunity(
        self,
        signals: GameSignals,
        completed: Sequence[Phase],
        *,
        now: Optional[float] = None,
        role: Optional[FleetRole] = None,
        trace: Optional[DecisionTrace] = None,
        plan: Optional[gameplay_plan.TurnPlan] = None,
    ) -> Optional[LocalOpportunity]:
        """Choose one safe renewable-resource action, if any is useful now."""
        completed_set = set(completed)
        if Phase.SPAWN_BOOTSTRAP not in completed_set:
            return None
        current_time = time.time() if now is None else float(now)
        if trace is not None:
            trace.now = current_time
        role = FleetRole.BALANCED if role is None else role
        preparing = plan is not None and plan.allowed is not None
        if preparing and plan.step == "observe" and not signals.observed:
            return None
        primary = select_specialty_opportunity(
            client=self.client,
            state=self.state,
            role=role,
            signals=signals,
            completed=completed,
            current_time=current_time,
            cooldown_ready=self._cooldown_ready,
            allow_recovery=True,
            recovery_only=preparing and plan.step != "meals",
        )
        specialty_candidates = trace.offers if trace is not None else []
        if primary is not None and primary.kind is OpportunityKind.FOOD_RECOVERY:
            return primary
        if signals.observed and "overworld" in str(signals.dimension):
            if reason := storm_rest.sleep_due(self.client, self.state):
                return LocalOpportunity(OpportunityKind.PREVENTIVE_SLEEP, 300, reason)
        if primary is not None and primary.kind is OpportunityKind.SELF_DEFENSE:
            return primary
        if preparing and not plan.allowed:
            if plan.step == "rearm" and role is FleetRole.BALANCED:
                return local_upkeep.rearm_work(self.state, signals, current_time, self._cooldown_ready,
                                               trace, client=self.client)
            return None
        if preparing and plan.step == "unlock_recovery":
            return unlock_recovery.choose(self.client, self.state, signals, current_time,
                                          self._cooldown_ready, trace, plan)
        if preparing and plan.step in ("make_room", "blaze_supply"):
            return local_upkeep.departure_work(self.client, self.state, signals, current_time,
                                               self._cooldown_ready, trace, plan)
        if preparing and plan.step == "gold":
            return local_upkeep.ward_work(self.client, self.state, signals, current_time,
                                          self._cooldown_ready, trace, plan)
        if primary is not None:
            specialty_candidates.append(replace(primary, assigned_role=role.value))
        specialty_candidates.extend(
            select_profile_specialty_opportunities(
                client=self.client, state=self.state, primary_role=role, signals=signals,
                completed=completed, current_time=current_time,
                cooldown_ready=self._cooldown_ready,
                primary_has_work=primary is not None,
            )
        )

        runtime = self._runtime()
        last_borrowed = float(runtime.get("last_borrowed_specialty_at", 0) or 0)
        if current_time - last_borrowed >= self._BORROWED_SPECIALTY_COOLDOWN:
            for borrowed in borrowed_specialty_roles(self.state, role, now=current_time):
                if role is FleetRole.BALANCED and borrowed is FleetRole.QUARTERMASTER:
                    continue  # A fleet-wide job must not bypass the balanced home check.
                candidate = select_specialty_opportunity(
                    client=self.client,
                    state=self.state,
                    role=borrowed,
                    signals=signals,
                    completed=completed,
                    current_time=current_time,
                    cooldown_ready=self._cooldown_ready,
                    allow_recovery=False,
                )
                if candidate is not None:
                    specialty_candidates.append(
                        replace(candidate, assigned_role=borrowed.value)
                    )
        local_upkeep.add_offers(
            specialty_candidates, self.client, self.state, signals, current_time,
            self._cooldown_ready, trace, plan=plan,
        )
        prioritize_recovery(runtime, specialty_candidates, signals)
        if role is not FleetRole.BALANCED or not signals.safe_for_local_work:
            return gameplay_plan.select_provider(plan, specialty_candidates, runtime)
        candidates = specialty_candidates
        pairs = {} if preparing else signals.animal_pairs()
        for family, pair_count in pairs.items():
            if signals.adult_animals.get(family, 0) >= 8:
                continue
            if self._cooldown_ready(OpportunityKind.ANIMAL_FARM, current_time):
                leather_bonus = 20 if family in LEATHER_ANIMALS else 0
                candidates.append(
                    LocalOpportunity(
                        OpportunityKind.ANIMAL_FARM,
                        100 + pair_count * 5 + leather_bonus,
                        f"{signals.adult_animals[family]} adult {family} and breeding food nearby",
                        animal_type=family,
                    )
                )
        local_upkeep.add_crop_offer(candidates, signals, current_time, self._cooldown_ready)
        return gameplay_plan.select_provider(plan, candidates, runtime)

    def run_local_opportunity(
        self,
        opportunity: LocalOpportunity,
        *,
        crop_timeout: float = 45.0,
    ) -> OpportunityResult:
        """Execute and record exactly one bounded local opportunity."""
        productive_before = productive_snapshot(self.state)
        if opportunity.kind not in (OpportunityKind.SELF_DEFENSE, OpportunityKind.FOOD_RECOVERY):
            from ..common.tunnel_return import resume_return
            recovery = resume_return(self.client, self.state)
            if recovery is None:
                from .pit_hunt import resume as resume_pit
                recovery = resume_pit(self.client, self.state)
            if recovery is not None:
                return OpportunityResult(opportunity, False, recovery)
        try:
            if opportunity.kind is OpportunityKind.ANIMAL_FARM:
                before_signals = self.observe()
                before = int(
                    before_signals.animals.get(
                        opportunity.animal_type,
                        before_signals.adult_animals.get(opportunity.animal_type, 0),
                    )
                )
                success, why = breed_nearby(self.client, opportunity.animal_type, radius=16)
                after_signals = self.observe()
                after = int(
                    after_signals.animals.get(
                        opportunity.animal_type,
                        after_signals.adult_animals.get(opportunity.animal_type, 0),
                    )
                )
                grew = bool(success and after > before)
                why = why if not success else "a calf was reported but the herd count did not rise"
                result = OpportunityResult(
                    opportunity, grew, "new offspring observed" if grew else f"herd did not grow ({why})", before, after,
                )
            elif opportunity.kind is OpportunityKind.CROP_FARM:
                result = OpportunityResult(
                    opportunity, *run_crop_opportunity(
                        self.client, opportunity, crop_timeout,
                        inventory_reader=get_inventory, traveler=goto,
                        block_finder=find_nearby_block, sleeper=time.sleep,
                        state=self.state,
                    )
                )
            elif opportunity.kind is OpportunityKind.WOOD_FARM:
                before_total = int(self._runtime().get("wood_logs_banked", 0) or 0)
                cycle = run_wood_cycle(self.client, self.state)
                after_total = max(before_total, int(cycle.total_logs_banked or 0))
                self._runtime()["wood_logs_banked"] = after_total
                result = OpportunityResult(opportunity, cycle.success, cycle.detail, before_total, after_total)
            elif opportunity.kind is OpportunityKind.FOOD_RECOVERY:
                result = OpportunityResult(opportunity, *food_opportunity.run_scheduled_food_recovery(self.client, self.state))
            elif opportunity.kind is OpportunityKind.FOOD_PRODUCTION:
                result = OpportunityResult(
                    opportunity,
                    *food_opportunity.run_food_production(
                        self.client, self.state, self._runtime(), opportunity.assigned_role
                    ),
                )
                if opportunity.assigned_role != FleetRole.BALANCED.value:
                    self._runtime()["food_banked"] = result.after
            elif opportunity.kind is OpportunityKind.STORAGE_MAINTENANCE:
                before_total = int(self._runtime().get("quartermaster_items_moved", 0) or 0)
                if opportunity.assigned_role == FleetRole.BALANCED.value and opportunity.location is None:
                    raise ValueError("balanced storage needs a home anchor")
                cycle = run_quartermaster_cycle(self.client, self.state, home=opportunity.location)
                after_total = max(before_total, int(cycle.total_items_moved or 0))
                self._runtime()["quartermaster_items_moved"] = after_total
                result = OpportunityResult(opportunity, cycle.success, cycle.detail, before_total, after_total)
            elif opportunity.kind is OpportunityKind.MINING_PREP:
                result = OpportunityResult(opportunity, *mining_prep.run_mining_prep(
                    self.client, self.state, ward_priority=opportunity.ward_priority))
            elif opportunity.kind in (OpportunityKind.IRON_REFILL, OpportunityKind.GOLD_TRIP):
                result = OpportunityResult(opportunity, *iron_stockpile.run_mining_job(
                    self.client, self.state, opportunity.kind, self._cooldown_ready))
            elif opportunity.kind is OpportunityKind.ARMOR_UPKEEP:
                result = OpportunityResult(opportunity, *armor_upkeep.run_opportunity(self.client, self.state, opportunity))
            elif opportunity.kind is OpportunityKind.BASE_WALL:
                result = OpportunityResult(opportunity, *house_upkeep.run_wall_upkeep(self.client, self.state))
            elif opportunity.kind is OpportunityKind.ANIMAL_PEN:
                result = OpportunityResult(opportunity, *animal_pen.run_animal_pen(self.client, self.state))
            elif opportunity.kind is OpportunityKind.UTILITY:
                result = OpportunityResult(opportunity, *utility_jobs.run(self.client, self.state, opportunity))
            elif opportunity.kind is OpportunityKind.WORKSTATION:
                result = OpportunityResult(opportunity, *station_jobs.visit_job(self.client, self.state, opportunity))
            elif opportunity.kind in home_works.KINDS:
                result = OpportunityResult(opportunity, *home_works.run(self.client, self.state, opportunity))
            elif opportunity.kind is OpportunityKind.GEAR_RECYCLING:
                result = OpportunityResult(opportunity, *gear_recycling.run_gear_recycling(self.client, self.state))
            elif opportunity.kind is OpportunityKind.HOUSE_UPKEEP:
                options = house_upkeep.job_options(opportunity.target_item)
                result = OpportunityResult(opportunity, *house_upkeep.run_house_upkeep(self.client, self.state, **options))
            elif opportunity.kind is OpportunityKind.PACK_UPKEEP:
                tidy = (pack_upkeep.make_pack_space if opportunity.target_item == "pack_space"
                        else pack_upkeep.run_pack_upkeep)
                result = OpportunityResult(opportunity, *tidy(self.client, self.state))
            elif opportunity.kind is OpportunityKind.BOW_KIT:
                result = OpportunityResult(opportunity, *bow_kit.run_bow_kit(self.client, self.state))
            elif opportunity.kind is OpportunityKind.PREVENTIVE_SLEEP:
                result = OpportunityResult(opportunity, *storm_rest.run_sleep(self.client, self.state))
            elif opportunity.kind is OpportunityKind.SELF_DEFENSE:
                rested = storm_rest.rest_from_phantoms(self.client, self.state)
                result = OpportunityResult(opportunity, *(rested or run_self_defense(self.client, self.observe)))
            elif opportunity.kind is OpportunityKind.CLEAR_HOSTILES_AID:
                result = OpportunityResult(opportunity, *aid_response.run_scheduled_clear_hostiles(self.client, self.state, self.observe(), opportunity))
            elif opportunity.kind in _ROLE_OPPORTUNITY_KINDS:
                result = OpportunityResult(opportunity, *run_role_opportunity(self.client, self.state, opportunity))
            else:
                success, detail, before_total, after_total = run_scheduled_iron_cycle(
                    self.client, self.state, self._runtime()
                )
                result = OpportunityResult(opportunity, success, detail, before_total, after_total)
        except Exception as exc:
            # A death swallowed here never reaches the phase executor's handler.
            nether_activity.emit_if_death(exc, self.client, self.state)
            result = OpportunityResult(opportunity, False, f"{type(exc).__name__}: {exc}")
        self._record_opportunity_result(result)
        if opportunity.kind is OpportunityKind.PREVENTIVE_SLEEP:
            # Rest neither produces resources nor advances the stalled-work relocation counter.
            return result
        if (
            opportunity.assigned_role
            and opportunity.assigned_role != fleet_role(self.state).value
            and opportunity.assigned_role not in {role.value for role in configured_specialty_roles(self.state, fleet_role(self.state))}
        ):
            runtime = self._runtime()
            runtime["last_borrowed_specialty_at"] = time.time()
            runtime["last_borrowed_specialty_role"] = opportunity.assigned_role
        attempt = record_productive_attempt(
            self.state,
            opportunity.kind.value,
            productive_before,
            productive_snapshot(self.state),
            detail=result.detail,
            assigned_role=opportunity.assigned_role,
        )
        camp_breaker.self_rescue_if_escalated(self.client, self.state, attempt)
        return result

    def _runtime(self) -> Dict[str, Any]:
        return scheduler_runtime(self.state)

    def _cooldown_ready(self, kind: OpportunityKind, now: float) -> bool:
        return food_opportunity.cooldown_ready(self._runtime(), kind, now, {kind: retry_cooldown(self.state, kind.value, self._COOLDOWNS[kind])})

    def _record_opportunity_result(self, result: OpportunityResult) -> None:
        record_opportunity_result(self._runtime(), result, time.time())

__all__ = [
    "AdaptiveScheduler",
    "GameSignals",
    "LocalOpportunity", "OpportunityKind", "OpportunityResult",
    "PhaseScore",
    "SchedulingDecision",
    "collect_game_signals",
    "score_phase",
]
