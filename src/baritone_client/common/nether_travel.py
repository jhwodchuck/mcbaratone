"""Supervised Nether travel behind :func:`nether._travel_to`."""

import math
import time
from typing import Callable, Optional

from . import nether as api
from .combat_action import exclusive_combat_action
from .combat_interruption import RouteInterruption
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


def blaze_travel(client, target, *, radius, deadline, timeout=45.0):
    """Budget all fortress, spawner and frontier travel against the same hunt."""
    if nether_position(api._unwrap(client.transport.dispatch("get_state", {}))) is None:
        return False
    remaining = deadline - time.time()
    return remaining > 0 and api._travel_to(
        client, target, radius=radius, timeout=min(timeout, remaining), require_nether=True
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
        if not blaze_travel(client, center, radius=12, timeout=120, deadline=deadline):
            return None
    return center


def execute_nether_travel(
    client,
    target: tuple[int, int, int],
    *,
    radius: int,
    timeout: float,
    on_defense: Optional[Callable[[], bool]],
    defense_check_interval: float,
    require_nether: bool = False,
) -> bool:
    """Wait for a Nether goal with survival and defense supervision."""
    x, y, z = int(target[0]), int(target[1]), int(target[2])
    deadline = time.time() + timeout
    interval = max(0.1, float(defense_check_interval))
    payload = {"x": x, "y": y, "z": z, "radius": int(radius)}

    try:
        client.transport.dispatch("goto", payload)
    except Exception as exc:
        api.logger.warning("Travel dispatch failed: %s", exc)
        return False

    interruption = RouteInterruption(client, "nether_goto", payload)
    best_distance = math.inf
    stalled = 0
    egress_attempted = False
    while time.time() < deadline:
        try:
            state = api._unwrap(client.transport.dispatch("get_state", {}))
            if not interruption.accepts(state):
                return False
            from .combat import survival_tick
            from .navigation import _verified_navigation_state, run_navigation_defense

            if survival_tick(client, state):
                client.transport.dispatch("cancel", {})
                return False
            if require_nether and nether_position(state) is None:
                break
            defense = run_navigation_defense(client, on_defense)
            if defense is None:
                time.sleep(min(interval, max(0.0, deadline - time.time())))
                continue
            if defense:
                if interruption.recover(
                    state, permitted=on_defense is None,
                    within_deadline=lambda: time.time() < deadline,
                    verify=_verified_navigation_state,
                    route_safe=lambda fresh: not require_nether or nether_position(fresh) is not None,
                ):
                    best_distance = math.inf
                    stalled = 0
                    continue
                if on_defense is not None:
                    with exclusive_combat_action(client, blocking=False) as acquired:
                        if acquired:
                            client.transport.dispatch("cancel", {})
                return False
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
            return False

        pos = observed_position(state)
        if pos is None:
            break
        # A different deck of the fortress can be directly above a spawner.
        # Count vertical progress and allow active paths time for stair bends.
        remaining = math.dist(pos, (x, y, z))
        if remaining <= radius + 2:
            # Our arrival tolerance is wider than GoalNear. Release the
            # previous goal before camping, even if path flags are missing.
            if require_nether:
                try:
                    result = api._unwrap(client.transport.dispatch("cancel", {}))
                except (PlayerDeathDetected, SurvivalRecoveryRequired):
                    raise
                except Exception as exc:
                    api.logger.warning("Cannot confirm fortress travel cancellation: %s", exc)
                    return False
                return result.get("cancelled") is True
            return True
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
                    client.transport.dispatch(
                        "goto", {"x": x, "y": y, "z": z, "radius": int(radius)}
                    )
                    best_distance = math.inf
                    stalled = 0
                    continue
            api.logger.info("Travel to (%d, %d, %d) stopped closing", x, y, z)
            break
        time.sleep(interval)
    with exclusive_combat_action(client, blocking=False) as acquired:
        if acquired:
            try:
                client.transport.dispatch("cancel", {})
            except Exception as exc:
                api.logger.warning("Could not cancel unfinished travel: %s", exc)
    return False
