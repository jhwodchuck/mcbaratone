"""Replan a supervised route once after a verified combat interruption."""

import math
import uuid

from ..observability import emit_diagnostic
from ..core.exceptions import BridgeResponseTimeout
from ..world_identity import WorldIdentity
from .combat_action import exclusive_combat_action
from .defense import assess_threats, is_projectile_threat
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired


def _scope(state):
    identity = WorldIdentity.from_state(state)
    dimension = state.get("dimension")
    player = state.get("entity_uuid")
    if (not identity.stable_hash or not isinstance(dimension, str) or not dimension
            or not isinstance(player, str) or not player):
        return None
    return identity.stable_hash, dimension, player, state.get("entity_id")


def _generation(state):
    lifecycle = state.get("navigation")
    goal_id = lifecycle.get("goal_id") if isinstance(lifecycle, dict) else None
    return goal_id if type(goal_id) is int and goal_id >= 0 else None


def _unwrap(reply):
    if isinstance(reply, dict) and isinstance(reply.get("data"), dict):
        return {**reply, **reply["data"]}
    return reply


class RouteInterruption:
    """Retain the intended dispatch and spend at most one resume per route."""

    def __init__(self, client, route, goal):
        self.client = client
        self.transport = client.transport
        self.route = route
        self.goal = dict(goal)
        self.resumed = False
        self.resume_scope = None
        self.resume_tick = None
        self.goal_id = None

    def accepts(self, state):
        """Reject any later arrival frame outside the scope used to replan."""
        if not self.resumed:
            return True
        if not isinstance(state, dict):
            return False
        try:
            tick = state.get("world_time")
            return (self.client.transport is self.transport and _scope(state) == self.resume_scope
                    and type(tick) is int and tick >= self.resume_tick
                    and _generation(state) == self.goal_id)
        except (TypeError, ValueError):
            return False

    def _cancel_uncertain(self, scope, generation):
        if self.client.transport is not self.transport:
            return
        try:
            current = self.transport.dispatch("get_state", {})
            if (isinstance(current, dict) and _scope(current) == scope
                    and _generation(current) == generation + 1):
                self.transport.dispatch("cancel", {})
        except (RuntimeError, TypeError, ValueError):
            pass

    def recover(self, before, *, permitted, within_deadline, verify, route_safe, confirm_stop=False):
        interruption_id = uuid.uuid4().hex

        def record(outcome, reason):
            emit_diagnostic("combat_work_interruption", interruption_id=interruption_id,
                            route=self.route, outcome=outcome, reason=reason)

        record("interrupted", "defense_intervention")
        reason = "unverified_state"
        try:
            if not permitted:
                reason = "custom_defense_abort"
                if confirm_stop:
                    with exclusive_combat_action(self.client, blocking=False) as acquired:
                        scope, generation = _scope(before), _generation(before)
                        if (acquired and self.client.transport is self.transport and scope is not None
                                and generation is not None and generation > 0):
                            current = _unwrap(self.transport.dispatch("get_state", {}))
                            if (isinstance(current, dict) and _scope(current) == scope
                                    and _generation(current) == generation):
                                self.transport.dispatch("cancel", {})
                return False
            if self.route == "goto_xz":
                reason = "goal_acknowledgement_unavailable"
                return False
            if self.resumed:
                reason = "retry_budget_spent"
                if confirm_stop:
                    with exclusive_combat_action(self.client, blocking=False) as acquired:
                        if acquired and self.accepts(_unwrap(self.transport.dispatch("get_state", {}))):
                            self.transport.dispatch("cancel", {})
                return False
            if not within_deadline():
                reason = "route_deadline"
                return False
            with exclusive_combat_action(self.client, blocking=False) as acquired:
                if not acquired:
                    reason = "input_busy"
                    return False
                scope = _scope(before)
                if scope is None or self.client.transport is not self.transport:
                    return False
                snapshot = _unwrap(self.transport.dispatch("get_combat_snapshot", {"radius": 16}))
                if (not isinstance(snapshot, dict) or snapshot.get("error")
                        or snapshot.get("success") is False
                        or type(snapshot.get("snapshot_version")) is not int or snapshot["snapshot_version"] != 1
                        or type(snapshot.get("radius")) is not int or snapshot["radius"] != 16
                        or type(snapshot.get("tick")) is not int or snapshot["tick"] < 0
                        or type(snapshot.get("skipped_count")) is not int or snapshot["skipped_count"] != 0
                        or snapshot.get("serialization_errors", []) != []
                        or not isinstance(snapshot.get("entities"), list)
                        or type(snapshot.get("count")) is not int or snapshot["count"] != len(snapshot["entities"])
                        or any(not isinstance(entity, dict) or not isinstance(entity.get("type"), str)
                               or not entity["type"] or type(entity.get("distance")) not in (int, float)
                               or not 0 <= entity["distance"] < math.inf
                               for entity in snapshot["entities"])):
                    return False
                after = verify(snapshot.get("player"))
                if not after or _scope(after) != scope:
                    reason = "world_or_player_changed"
                    return False
                before_tick, after_tick = before.get("world_time"), after.get("world_time")
                if type(before_tick) is not int or type(after_tick) is not int or after_tick <= before_tick:
                    return False
                if (after.get("is_pathing") is not False or after.get("path_calculating") is not False
                        or after.get("pathing_goal") is True
                        or after.get("is_on_ground") is not True
                        or after.get("eyes_in_water") is not False or after.get("on_fire") is not False
                        or after["health"] < 16 or after["food_level"] < 18):
                    reason = "survival_or_path_state"
                    return False
                if math.dist(tuple(before["block_position"][axis] for axis in "xyz"),
                             tuple(after["block_position"][axis] for axis in "xyz")) > 12:
                    reason = "anchor_displaced"
                    return False
                if (any(is_projectile_threat(entity["type"]) for entity in snapshot["entities"])
                        or assess_threats(snapshot["entities"], after)):
                    reason = "hostile_present"
                    return False
                if not route_safe(after):
                    reason = "route_guard"
                    return False
                if not within_deadline():
                    reason = "route_deadline"
                    return False
                generation = _generation(after)
                if generation is None:
                    reason = "goal_generation_unknown"
                    return False
                if confirm_stop:
                    cancelled = _unwrap(self.transport.dispatch("cancel", {}))
                    if (not isinstance(cancelled, dict) or cancelled.get("cancelled") is not True
                            or cancelled.get("success") is False):
                        reason = "cancellation_unconfirmed"
                        return False
                    if not within_deadline():
                        reason = "route_deadline"
                        return False
                reason = "replan_failed"
                try:
                    result = _unwrap(self.transport.dispatch("goto", self.goal))
                except BridgeResponseTimeout as exc:
                    if exc.request_sent:
                        self._cancel_uncertain(scope, generation)
                    return False
                except (RuntimeError, TypeError, ValueError):
                    self._cancel_uncertain(scope, generation)
                    return False
                if (not isinstance(result, dict) or result.get("error") or result.get("applied") is not True
                        or result.get("accepted") is not True or type(result.get("goal_id")) is not int
                        or result["goal_id"] != generation + 1 or type(result.get("applied_tick")) is not int
                        or result["applied_tick"] < snapshot["tick"]
                        or any(result.get(axis) != self.goal[axis] for axis in "xyz")
                        or result.get("radius") != self.goal.get("radius", 0)):
                    self._cancel_uncertain(scope, generation)
                    return False
                self.resumed = True
                self.resume_scope = scope
                self.resume_tick = after_tick
                self.goal_id = result["goal_id"]
                reason = "replan_acknowledged"
                return True
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            reason = "survival_recovery"
            raise
        except (RuntimeError, TypeError, ValueError, KeyError):
            return False
        finally:
            record("resumed" if reason == "replan_acknowledged" else "abandoned", reason)
