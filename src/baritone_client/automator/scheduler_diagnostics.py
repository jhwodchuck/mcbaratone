"""Bounded pre-execution explanations from the scheduler's own inputs."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from .. import observability
from . import armor_upkeep, food_opportunity, iron_stockpile
from .end_readiness import FleetRole, prepared_food_reserve
from .local_opportunity import LocalOpportunity, OpportunityKind, local_work_blockers, survival_work_allowed
from .state_manager import Phase
from .work_retry import retry_cooldown


def _timestamp(value):
    try:
        stamp = float(value)
        return stamp if math.isfinite(stamp) and stamp > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _job(offer):
    if offer.kind is OpportunityKind.ARMOR_UPKEEP and offer.reason == armor_upkeep.GOLD_TRIP_REASON:
        return "gold_trip"
    return offer.kind.value


def _local_ranking(offers, chosen):
    ordered = sorted(offers or [chosen], key=lambda offer: -offer.score)
    return [
        dict(job=_job(offer), kind=offer.kind.value, score=offer.score, role=offer.assigned_role,
             reason=offer.reason[:180], result="selected" if offer is chosen else
             "tie_later_offer" if offer.score == chosen.score else "lower_score")
        for offer in ordered[:5]
    ]


def _phase_ranking(phases, signals, chosen, hold):
    from .adaptive_scheduler import score_phase

    def rank(pair):
        obj, score = pair
        return score, obj.priority, -len(obj.requires)

    ranked = []
    selected_score = next((value for candidate, value in phases if candidate is chosen), None)
    for obj, score in sorted(phases, key=rank, reverse=True)[:5]:
        if obj is chosen:
            result = "held" if hold else "selected"
        else:
            result = "tie_break" if selected_score == score else "lower_score"
        reasons = score_phase(obj.phase, signals).reasons or ("stable graph fallback",)
        ranked.append(dict(job=obj.phase.name, score=score, priority=obj.priority,
                           status=obj.status.name, reason="; ".join(reasons)[:180], result=result))
    return ranked


@dataclass
class DecisionTrace:
    """One turn only. Do not query the bridge or mutate persisted scheduling state."""

    state: Any
    role: FleetRole
    signals: Any
    completed: tuple
    cooldowns: Mapping
    offers: list[LocalOpportunity] = field(default_factory=list)
    phases: list = field(default_factory=list)
    now: float | None = None
    ward_gate: str = "not_evaluated"

    def _clocks(self, custom, now):
        runtime = custom.get("adaptive_scheduler")
        attempts = runtime.get("opportunities") if isinstance(runtime, Mapping) else None
        if not isinstance(attempts, Mapping):
            return {}
        active = {}
        for kind, base in self.cooldowns.items():
            record = attempts.get(kind.value)
            last = _timestamp(record.get("last_attempt")) if isinstance(record, Mapping) else None
            if last is not None:
                until = last + retry_cooldown(self.state, kind.value, base)
                if until > now:
                    active[kind.value] = until
        return active

    def _gates(self, now, local, cooldowns, stock, reserve):
        """Policy limits are separate from scores actually entered in the contest."""
        s = self.signals
        gold = {"policy_score": armor_upkeep.GOLD_TRIP_SCORE}
        food = {"policy_score": food_opportunity.BALANCED_FOOD_SCORE}
        for name, value in (("gold_next", stock.get("gold_next")), ("next_trip", stock.get("next_trip")),
                            ("armor_upkeep", cooldowns.get("armor_upkeep"))):
            if (stamp := _timestamp(value)) is not None and stamp > now:
                gold[name] = stamp
        if len(gold) > 1:
            gold["not_before"] = max(v for k, v in gold.items() if k != "policy_score")
        if "food_production" in cooldowns:
            food["not_before"] = cooldowns["food_production"]
        offered = {_job(o) for o in self.offers}
        if Phase.SPAWN_BOOTSTRAP not in self.completed:
            food["reason"] = gold["reason"] = "bootstrap_pending"
        elif local and local.kind in (OpportunityKind.FOOD_RECOVERY, OpportunityKind.SELF_DEFENSE):
            food["reason"] = gold["reason"] = "urgent_work_first"
        else:
            if "gold_trip" in offered:
                gold["reason"] = "offered"
            elif "not_before" in gold:
                gold["reason"] = "cooldown"
            elif not s.observed:
                gold["reason"] = "signals_unavailable"
            elif s.health < iron_stockpile.HEALTH_MIN or s.nearby_hostiles > 0:
                gold["reason"] = "mining_safety_gate"
            elif "armor_upkeep" in offered:
                gold["reason"] = "other_armor_work_offered"
            else:
                gold["reason"] = "not_offered"
            if self.role is not FleetRole.BALANCED:
                food["reason"] = "not_primary_role"
            elif not s.observed:
                food["reason"] = "signals_unavailable"
            elif not (s.safe_for_local_work or survival_work_allowed(s)):
                food["reason"] = "safety_gate"
            elif any(o.kind is OpportunityKind.FOOD_PRODUCTION and o.assigned_role == "balanced"
                     for o in self.offers):
                food["reason"] = "offered"
            elif reserve >= food_opportunity.BALANCED_PREPARED_FOOD_TARGET:
                food["reason"] = "reserve_met"
            elif "not_before" in food:
                food["reason"] = "cooldown"
            elif not food_opportunity.village_food_production_ready(self.completed):
                food["reason"] = "bootstrap_pending"
            else:
                food["reason"] = "not_offered"
        return {"balanced_food": food, "gold_trip": gold}

    def emit(self, *, local=None, objective=None, hold="", focus=""):
        try:
            now = self.now if self.now is not None else time.time()
            custom = getattr(self.state, "custom_data", {}) or {}
            stock = custom.get(iron_stockpile.KEY)
            stock = stock if isinstance(stock, Mapping) else {}
            clocks = self._clocks(custom, now)
            s = self.signals
            reserve = prepared_food_reserve(s.count) if s.observed else None
            candidates = (_local_ranking(self.offers, local) if local else
                          _phase_ranking(self.phases, s, objective, hold))
            observability.emit_event(
                "scheduler_decision", evaluated_at=now, fleet_role=self.role.value,
                decision="local" if local else "hold" if hold else "phase",
                selected=_job(local) if local else None if hold else objective.phase.name,
                held_phase=objective.phase.name if hold and objective else None,
                hold_reason=hold or None, focus_reason=focus or None, nether_ward_gate=self.ward_gate,
                candidates=candidates, candidate_count=max(1, len(self.offers)) if local else len(self.phases),
                local_blockers=list(local_work_blockers(s)), cooldown_until=clocks,
                gates=self._gates(now, local, clocks, stock, reserve),
                signals_observed=s.observed, dimension=s.dimension, health=s.health, hunger=s.food,
                reserve_before=reserve, reserve_target=food_opportunity.BALANCED_PREPARED_FOOD_TARGET,
                wheat_before=s.count("minecraft:wheat") if s.observed else None,
                carrots_before=s.count("minecraft:carrot") if s.observed else None,
            )
        except Exception:
            pass  # A telemetry problem must never change the selected work.
