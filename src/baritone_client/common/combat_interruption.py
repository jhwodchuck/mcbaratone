"""Replan a supervised route once after a verified combat interruption."""

import math
import uuid

from ..observability import emit_diagnostic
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
    return goal_id if type(goal_id) is int and goal_id > 0 else None


def _unwrap(reply):
    if isinstance(reply, dict) and isinstance(reply.get("data"), dict):
        return {**reply, **reply["data"]}
    return reply


class _UnsafeResume(Exception):
    pass


class RouteInterruption:
    """Retain the acknowledged goal and allow one same-goal replan."""

    def __init__(self, client, route, goal):
        self.client = client
        self.transport = client.transport
        self.route = route
        self.goal = dict(goal)
        self.resumed = False
        self.resume_scope = None
        self.goal_tick = None
        self.goal_id = None
        self.reason = None

    def acknowledge(self, reply):
        """Capture an exact application receipt, including the bridge game tick."""
        reply = _unwrap(reply)
        if (not isinstance(reply, dict) or reply.get("error") or reply.get("status") == "error"
                or reply.get("success") is False or reply.get("applied") is not True
                or reply.get("accepted") is not True or type(reply.get("goal_id")) is not int
                or reply["goal_id"] <= 0 or type(reply.get("applied_tick")) is not int
                or reply["applied_tick"] < 0 or any(
                    type(reply.get(axis)) is not int or reply[axis] != self.goal.get(axis)
                    for axis in "xyz"
                ) or type(reply.get("radius")) is not int or reply["radius"] != self.goal.get("radius", 0)):
            return False
        self.goal_id, self.goal_tick = reply["goal_id"], reply["applied_tick"]
        return True

    def owns(self, state):
        """Require this session's exact goal in a frame at or after its dispatch."""
        if not isinstance(state, dict):
            return False
        tick = state.get("snapshot_tick")
        return (self.client.transport is self.transport and self.goal_id is not None
                and _generation(state) == self.goal_id and type(tick) is int and tick >= self.goal_tick)

    def accepts(self, state):
        """Reject arrival or cleanup outside the world and goal used to replan."""
        try:
            return (not self.resumed or
                    (self.owns(state) and _scope(state) == self.resume_scope))
        except (TypeError, ValueError):
            return False

    def cancel_owned(self, before, *, stop=None):
        """Recheck a scoped route before canceling after an input intervention."""
        if not self.owns(before):
            return False
        with exclusive_combat_action(self.client, blocking=False) as acquired:
            if not acquired:
                return False
            try:
                scope = _scope(before)
                current = _unwrap(self.transport.dispatch("get_state", {}))
                if (scope is None or not self.owns(current) or _scope(current) != scope
                        or current["snapshot_tick"] < before["snapshot_tick"]):
                    return False
                if stop is not None:
                    stop(current)
                    return True
                return self._cancel()
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
            except (RuntimeError, TypeError, ValueError):
                return False

    def _cancel(self):
        reply = _unwrap(self.transport.dispatch("cancel", {}))
        return (isinstance(reply, dict) and reply.get("cancelled") is True
                and reply.get("success") is not False and not reply.get("error"))

    def _observe(self, before, scope, verify, route_safe, previous_tick):
        snapshot = _unwrap(self.transport.dispatch("get_combat_snapshot", {"radius": 16}))
        if (not isinstance(snapshot, dict) or snapshot.get("error") or snapshot.get("success") is False
                or type(snapshot.get("snapshot_version")) is not int or snapshot["snapshot_version"] != 1
                or type(snapshot.get("radius")) is not int or snapshot["radius"] != 16
                or type(snapshot.get("tick")) is not int or snapshot["tick"] <= previous_tick
                or type(snapshot.get("skipped_count")) is not int or snapshot["skipped_count"] != 0
                or snapshot.get("serialization_errors", []) != []
                or not isinstance(snapshot.get("entities"), list)
                or type(snapshot.get("count")) is not int or snapshot["count"] != len(snapshot["entities"])
                or any(not isinstance(entity, dict) or not isinstance(entity.get("type"), str)
                       or not entity["type"] or type(entity.get("distance")) not in (int, float)
                       or not 0 <= entity["distance"] <= 16
                       for entity in snapshot["entities"])):
            raise _UnsafeResume("incomplete_combat_observation")
        after = verify(snapshot.get("player"))
        if _scope(after) != scope:
            raise _UnsafeResume("world_or_player_changed")
        if not self.owns(after) or after["snapshot_tick"] != snapshot["tick"]:
            raise _UnsafeResume("goal_or_tick_changed")
        if (after.get("is_dead") is not False or after.get("is_pathing") is not False
                or after.get("path_calculating") is not False or after.get("pathing_goal") is True
                or after.get("is_on_ground") is not True or after.get("eyes_in_water") is not False
                or after.get("on_fire") is not False):
            raise _UnsafeResume("survival_or_path_state")
        if math.dist(tuple(before["block_position"][axis] for axis in "xyz"),
                     tuple(after["block_position"][axis] for axis in "xyz")) > 12:
            raise _UnsafeResume("anchor_displaced")
        if (any(is_projectile_threat(entity["type"]) for entity in snapshot["entities"])
                or assess_threats(snapshot["entities"], after)):
            raise _UnsafeResume("hostile_present")
        if not route_safe(after):
            raise _UnsafeResume("route_guard")
        return after

    def recover(self, before, *, permitted, within_deadline, verify, route_safe,
                confirm_stop=False, food_floor=18, wait_for_recovery=None):
        """Recover only the route that owned input immediately before the intervention."""
        interruption_id = uuid.uuid4().hex

        def record(outcome, reason):
            emit_diagnostic("combat_work_interruption", interruption_id=interruption_id,
                            route=self.route, outcome=outcome, reason=reason)

        record("interrupted", "defense_intervention")
        self.reason = "unverified_state"
        try:
            if not permitted:
                self.reason = "custom_defense_abort"
                return False
            if self.route == "goto_xz":
                self.reason = "goal_acknowledgement_unavailable"
                return False
            if self.resumed:
                self.reason = "retry_budget_spent"
                return False
            if not within_deadline():
                self.reason = "route_deadline"
                return False
            with exclusive_combat_action(self.client, blocking=False) as acquired:
                if not acquired:
                    self.reason = "input_busy"
                    return False
                if not self.owns(before):
                    self.reason = "goal_acknowledgement_unavailable"
                    return False
                scope = _scope(before)
                if scope is None:
                    return False
                if getattr(self.client, "_last_defense_intervention", None):
                    self.reason = "defense_intervention_unresolved"
                    return False
                tick = before["snapshot_tick"]

                def observe():
                    nonlocal tick
                    if not within_deadline():
                        raise _UnsafeResume("route_deadline")
                    after = self._observe(before, scope, verify, route_safe, tick)
                    tick = after["snapshot_tick"]
                    return after["health"] >= 16 and after["food_level"] >= food_floor

                ready = observe()
                if confirm_stop and not self._cancel():
                    raise _UnsafeResume("cancellation_unconfirmed")
                if not ready and (wait_for_recovery is None or not wait_for_recovery(observe)):
                    raise _UnsafeResume("survival_or_path_state")
                if not within_deadline():
                    raise _UnsafeResume("route_deadline")
                generation = self.goal_id
                self.reason = "replan_failed"
                reply = _unwrap(self.transport.dispatch("goto", dict(self.goal)))
                if (not isinstance(reply, dict) or reply.get("goal_id") != generation + 1
                        or type(reply.get("applied_tick")) is not int or reply["applied_tick"] < tick
                        or not self.acknowledge(reply)):
                    return False
                self.resumed = True
                self.resume_scope = scope
                self.reason = "replan_acknowledged"
                return True
        except _UnsafeResume as exc:
            self.reason = str(exc)
            return False
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            self.reason = "survival_recovery"
            raise
        except (RuntimeError, TypeError, ValueError, KeyError):
            return False
        finally:
            record("resumed" if self.reason == "replan_acknowledged" else "abandoned", self.reason)
