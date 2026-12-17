"""Supervised Nether travel behind :func:`nether._travel_to`."""

import math
import time
from typing import Callable, Optional

from . import nether as api
from . import nether_activity
from .combat_action import exclusive_combat_action
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired


def observed_position(state):
    """Never treat absent position evidence as a goal near the origin."""
    pos = state.get("block_position", state.get("position"))
    if not isinstance(pos, dict) or not all(
        type(pos.get(axis)) in (int, float) and math.isfinite(pos[axis]) for axis in "xyz"
    ):
        return None
    return tuple(math.floor(pos[axis]) for axis in "xyz")


def nether_position(state):
    if api._dimension_matches(api._dimension(state), "the_nether"):
        return observed_position(state)
    return None


def blaze_travel(client, target, *, radius, deadline, timeout=45.0, on_stall=None):
    """Budget all fortress, spawner and frontier travel against the same hunt."""
    if nether_position(api._unwrap(client.transport.dispatch("get_state", {}))) is None:
        return False
    remaining = deadline - time.time()
    options = {"on_stall": on_stall} if on_stall is not None else {}
    return remaining > 0 and api._travel_to(
        client, target, radius=radius, timeout=min(timeout, remaining), require_nether=True, **options
    )


def fortress_search_center(client, state, deadline):
    """Expand from the fortress, never from a stalled route near the portal."""
    here = nether_position(api._unwrap(client.transport.dispatch("get_state", {})))
    if here is None or state is None:
        return here
    rows = state.get_locations("nether_fortress").get("nether_fortress", [])
    centers = [observed_position({"position": row}) for row in rows
               if isinstance(row, dict) and api._dimension_matches(api._dimension(row), "the_nether")]
    center = min(filter(None, centers), key=lambda pos: math.dist(here, pos), default=None)
    if center is None:
        return here if not rows else None
    # The scan radius is 20. A centroid inside solid brick is not a waypoint
    # we need to stand on when already within range.
    if math.dist(here, center) > 20:
        nether_activity.mark("fortress_walk", target=center)
        if not blaze_travel(client, center, radius=12, timeout=120, deadline=deadline):
            return None
    return center


def _dispatch_travel_goal(client, goal):
    try:
        response = api._unwrap(client.transport.dispatch("goto", goal))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        api.logger.warning("Travel dispatch failed: %s", exc)
        return False
    if response.get("status") == "error" or any(
        response.get(field) is False for field in ("success", "accepted", "applied")
    ):
        api.logger.warning("Travel dispatch rejected the goal: %s", goal)
        return False
    return True


class FortressDefenseInterrupted(Exception):
    """Stop the hunt before it can dispatch an alternate goal into danger."""


#: Longest wait, after a won fight, for eating and regeneration to bring the
#: bot back above the resume floor. Live A1 2026-12-16: five blaze hunts were
#: dropped as "unsafe or expired after defense" with no hostile left nearby.
RECOVER_SECONDS = 45.0
_RECOVER_POLL = 3.0
_RESUME_HEALTH = 16
_RESUME_FOOD = 14


def _post_defense_state(client, deadline):
    """Observe once after defence. Returns (problem, only_needs_recovery)."""
    from .defense import assess_threats, is_projectile_threat
    from .navigation import _verified_navigation_state

    snapshot = api._unwrap(client.transport.dispatch("get_combat_snapshot", {"radius": 16}))
    entities = snapshot.get("entities")
    if (snapshot.get("success") is False or snapshot.get("snapshot_version") != 1
            or type(snapshot.get("tick")) is not int or snapshot["tick"] < 0
            or snapshot.get("radius") != 16 or not isinstance(entities, list)
            or type(snapshot.get("count")) is not int or snapshot["count"] != len(entities)
            or type(snapshot.get("skipped_count")) is not int or snapshot["skipped_count"] != 0
            or snapshot.get("serialization_errors")
            or any(not isinstance(e, dict) or not isinstance(e.get("type"), str) or not e["type"]
                   or type(e.get("distance")) not in (int, float) or not 0 <= e["distance"] < math.inf
                   or is_projectile_threat(e["type"])
                   for e in entities)):
        return "incomplete combat observation", False
    state = _verified_navigation_state(snapshot.get("player"))
    if (nether_position(state) is None or state.get("is_dead") is not False
            or state.get("is_on_ground") is not True or state.get("on_fire") is not False
            or state.get("is_pathing") is not False or state.get("path_calculating") is not False
            or assess_threats(entities, state) or time.time() >= deadline):
        return "unsafe or expired after defense", False
    if state["health"] < _RESUME_HEALTH or state["food_level"] < _RESUME_FOOD:
        return "unsafe or expired after defense", True
    return "", False


def _recover_after_defense(client, deadline):
    """Eat and wait out regeneration while the area stays clear and grounded.

    Only low health or hunger may be waited out. Any threat, fire, fall,
    movement or incomplete observation ends the wait and the hunt as before.
    """
    from .combat import eat_until_hunger

    limit = min(deadline, time.time() + RECOVER_SECONDS)
    api.logger.info("Recovering health after defense before resuming the fortress approach")
    eat_until_hunger(client, minimum_food=18)  # full hunger lets health regenerate
    while time.time() < limit:
        time.sleep(_RECOVER_POLL)
        problem, recovering = _post_defense_state(client, deadline)
        if not problem:
            return
        if not recovering:
            raise FortressDefenseInterrupted(problem)
        eat_until_hunger(client, minimum_food=18)
    raise FortressDefenseInterrupted("unsafe or expired after defense")


def _resume_after_defense(client, goal, deadline, retried):
    reply = api._unwrap(client.transport.dispatch("cancel", {}))
    if reply.get("cancelled") is not True or reply.get("success") is False:
        raise FortressDefenseInterrupted("unconfirmed path cancellation")
    if retried or time.time() >= deadline or getattr(client, "_last_defense_intervention", None):
        raise FortressDefenseInterrupted("defense retry unavailable")
    problem, recovering = _post_defense_state(client, deadline)
    if problem and not recovering:
        raise FortressDefenseInterrupted(problem)
    if problem:
        _recover_after_defense(client, deadline)
    api.logger.info("Resuming fortress approach once after defense: %s", goal)
    if not _dispatch_travel_goal(client, goal):
        raise FortressDefenseInterrupted("resume goal rejected")


def _arrived(client, require_nether, defense_retried):
    # Our arrival tolerance is wider than GoalNear. Release the
    # previous goal before camping, even if path flags are missing.
    if require_nether:
        try:
            result = api._unwrap(client.transport.dispatch("cancel", {}))
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            api.logger.warning("Cannot confirm fortress travel cancellation: %s", exc)
            if defense_retried:
                raise FortressDefenseInterrupted("cannot release resumed goal") from exc
            return False
        released = result.get("cancelled") is True and result.get("success") is not False
        if defense_retried and not released:
            raise FortressDefenseInterrupted("resumed path still active")
        return released
    return True


def execute_nether_travel(
    client,
    target: tuple[int, int, int],
    *,
    radius: int,
    timeout: float,
    on_defense: Optional[Callable[[], bool]],
    defense_check_interval: float,
    require_nether: bool = False,
    on_stall: Optional[Callable[[], None]] = None,
) -> bool:
    """Wait for a Nether goal with survival and defense supervision."""
    x, y, z = int(target[0]), int(target[1]), int(target[2])
    deadline = time.time() + timeout
    interval = max(0.1, float(defense_check_interval))
    goal = {"x": x, "y": y, "z": z, "radius": int(radius)}
    with exclusive_combat_action(client, blocking=False) as acquired:
        if not acquired or not _dispatch_travel_goal(client, goal):
            return False

    best_distance = math.inf
    stalled = 0
    egress_attempted = False
    approach_stalled = False
    defense_retried = False
    while time.time() < deadline:
        # Own the entire decision, including any cancel, safety recheck and
        # retry. The navigation callback takes the same reentrant transport lock.
        with exclusive_combat_action(client, blocking=False) as acquired:
            defense = None
            if acquired:
                try:
                    state = api._unwrap(client.transport.dispatch("get_state", {}))
                    from .combat import survival_tick
                    from .navigation import run_navigation_defense

                    if survival_tick(client, state):
                        client.transport.dispatch("cancel", {})
                        if require_nether and defense_retried:
                            raise FortressDefenseInterrupted("survival intervention after retry")
                        return False
                    if require_nether and nether_position(state) is None:
                        break
                    defense = run_navigation_defense(client, on_defense)
                    if defense:
                        if not require_nether:
                            client.transport.dispatch("cancel", {})
                            return False
                        _resume_after_defense(client, goal, deadline, defense_retried)
                        defense_retried = True
                        best_distance = math.inf
                        stalled = 0
                        continue
                except FortressDefenseInterrupted:
                    raise
                except (PlayerDeathDetected, SurvivalRecoveryRequired):
                    try:
                        client.transport.dispatch("cancel", {})
                    except Exception:
                        pass
                    raise
                except Exception as exc:
                    api.logger.warning("Travel supervision failed: %s", exc)
                    try:
                        client.transport.dispatch("cancel", {})
                    except Exception:
                        pass
                    if require_nether:
                        raise FortressDefenseInterrupted("travel supervision failed") from exc
                    return False

                if defense is not None:
                    pos = observed_position(state)
                    if pos is None:
                        break
                    # A different deck of the fortress can be directly above a spawner.
                    # Count vertical progress and allow active paths time for stair bends.
                    remaining = math.dist(pos, (x, y, z))
                    if remaining <= radius + 2:
                        return _arrived(client, require_nether, defense_retried)
        if defense is None:
            time.sleep(min(interval, max(0.0, deadline - time.time())))
            continue
        if remaining < best_distance:
            best_distance = remaining
            stalled = 0
        else:
            stalled += 1
        pathing = state.get("is_pathing") is True or state.get("path_calculating") is True
        limit = max(3, math.ceil(12.0 / interval)) if pathing else 3
        if stalled >= limit:
            # A stale fortress waypoint on another deck does not justify
            # descending through the floor, even if pathing appears idle.
            if not require_nether and not egress_attempted and not pathing:
                egress_attempted = True
                landing = api.try_lower_surface_egress(
                    client, state, minimum_altitude=0, allow_upward_excavation=False,
                )
                if landing is not None:
                    if time.time() >= deadline:
                        break
                    api.logger.info("Recovered marooned travel via lower surface %s", landing)
                    if not _dispatch_travel_goal(client, goal):
                        break
                    best_distance = math.inf
                    stalled = 0
                    continue
            api.logger.info("Travel to (%d, %d, %d) stopped closing", x, y, z)
            approach_stalled = True
            break
        time.sleep(interval)
    with exclusive_combat_action(client, blocking=False) as acquired:
        if acquired:
            try:
                client.transport.dispatch("cancel", {})
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
            except Exception as exc:
                api.logger.warning("Could not cancel unfinished travel: %s", exc)
    if approach_stalled and on_stall is not None:
        on_stall()
    return False
