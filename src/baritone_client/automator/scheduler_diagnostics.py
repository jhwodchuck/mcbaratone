"""Bounded pre-execution explanations from the scheduler's own inputs."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from .. import observability
from ..common import piglin_ward
from . import food_opportunity, iron_stockpile, mining_prep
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


def _local_ranking(offers, chosen):
    ordered = sorted(offers or [chosen], key=lambda offer: (offer is not chosen, -offer.score))
    return [
        dict(job=offer.kind.value, kind=offer.kind.value, score=offer.score, role=offer.assigned_role,
             reason=offer.reason[:180], result="selected" if offer is chosen else
             "provider_backoff" if offer.score > chosen.score else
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
    plan: Any = None
    mining_reasons: dict[str, str] = field(default_factory=dict)
    mining_stock: int | None = None
    mining_blocker: str = ""
    station_gate: dict = field(default_factory=dict)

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
        gold = {"policy_score": iron_stockpile.GOLD_TRIP_SCORE}
        iron = {"policy_score": iron_stockpile.IRON_REFILL_SCORE}
        prep = {"policy_score": mining_prep.MINING_PREP_SCORE}
        food = {"policy_score": food_opportunity.BALANCED_FOOD_SCORE}
        offered = {o.kind.value for o in self.offers}
        gold_clocks = ("gold_retry",) if iron_stockpile.legacy_gold_failure(stock) else ("gold_next", "gold_retry")
        for job, gate, names in (("gold_trip", gold, gold_clocks),
                                 ("iron_refill", iron, ("next_trip",)),
                                 ("mining_prep", prep, ())):
            for name in names:
                if (stamp := _timestamp(stock.get(name))) is not None and stamp > now:
                    gate[name] = stamp
            if job in cooldowns:
                gate["scheduler_until"] = cooldowns[job]
            if len(gate) > 1:
                gate["not_before"] = max(v for k, v in gate.items() if k != "policy_score")
            if self.mining_reasons.get(job) == "sleep_or_phantoms":
                gate["reason"] = "sleep_or_phantoms"
            elif job in offered:
                gate["reason"] = "offered"
            elif "not_before" in gate:
                gate["reason"] = "cooldown"
            else:
                gate["reason"] = self.mining_reasons.get(job, "not_evaluated")
        if "food_production" in cooldowns:
            food["not_before"] = cooldowns["food_production"]
        if Phase.SPAWN_BOOTSTRAP not in self.completed:
            food["reason"] = gold["reason"] = iron["reason"] = prep["reason"] = "bootstrap_pending"
        elif local and local.kind in (OpportunityKind.FOOD_RECOVERY, OpportunityKind.SELF_DEFENSE,
                                      OpportunityKind.PREVENTIVE_SLEEP):
            food["reason"] = gold["reason"] = iron["reason"] = prep["reason"] = "urgent_work_first"
        else:
            if self.role is not FleetRole.BALANCED:
                food["reason"] = "not_primary_role"
            elif not s.observed or reserve is None:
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
        return {**self.station_gate, "balanced_food": food, "gold_trip": gold, "iron_refill": iron, "mining_prep": prep}

    def emit(self, *, local=None, objective=None, hold="", focus=""):
        try:
            now = self.now if self.now is not None else time.time()
            custom = getattr(self.state, "custom_data", {}) or {}
            stock = custom.get(iron_stockpile.KEY)
            stock = stock if isinstance(stock, Mapping) else {}
            readiness = custom.get("end_readiness")
            progress = _timestamp(readiness.get("last_progress_at")) if isinstance(readiness, Mapping) else None
            clocks = self._clocks(custom, now)
            s = self.signals
            observed = s.observed and getattr(s, "inventory_observed", True)
            reserve = prepared_food_reserve(s.count) if observed else None
            candidates = (_local_ranking(self.offers, local) if local else
                          _phase_ranking(self.phases, s, objective, hold))
            observability.emit_event(
                "scheduler_decision", evaluated_at=now, fleet_role=self.role.value,
                decision="local" if local else "hold" if hold else "phase",
                selected=local.kind.value if local else None if hold else objective.phase.name,
                held_phase=objective.phase.name if hold and objective else None,
                hold_reason=hold or None, focus_reason=focus or None, nether_ward_gate=self.ward_gate,
                ward_hold_age_s=(piglin_ward.ward_hold_age(self.state, now=now)
                                 if self.ward_gate in ("held", "no_hold") else None),
                candidates=candidates, candidate_count=max(1, len(self.offers)) if local else len(self.phases),
                local_blockers=list(local_work_blockers(s)), cooldown_until=clocks,
                mining_stock=self.mining_stock,
                gates=self._gates(now, local, clocks, stock, reserve),
                goal=self.plan.phase.name if self.plan and self.plan.phase else None,
                goal_step=self.plan.step if self.plan else None,
                seconds_since_progress=max(0, int(now - progress)) if progress else None,
                eye_shortfall=vars(self.plan.eyes) if self.plan and self.plan.eyes else None,
                signals_observed=s.observed, inventory_observed=observed, dimension=s.dimension,
                health=s.health, hunger=s.food,
                blaze_rods=s.count("minecraft:blaze_rod") if observed else None,
                reserve_before=reserve, reserve_target=food_opportunity.BALANCED_PREPARED_FOOD_TARGET,
                wheat_before=s.count("minecraft:wheat") if observed else None,
                carrots_before=s.count("minecraft:carrot") if observed else None,
            )
            from .production_status import observe
            observe(self.state, s, clocks, now)
        except Exception:
            pass  # A telemetry problem must never change the selected work.
