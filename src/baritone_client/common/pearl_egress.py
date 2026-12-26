"""One supervised ascent from below a pearl hunter's home, away from the wall."""

import math
import time

from ..observability import emit_diagnostic
from . import home_surface, navigation, pearl_recovery
from .path_lighting import INTERRUPTS, _read
from .water_hazards import fenced_hazard

SETTINGS = {"allowDownward": "false", "allowParkour": "false", "maxFallHeightNoWater": "1",
            "assumeWalkOnWater": "false", "allowPlace": "true", "allowBreak": "true"}
SURFACE = ("minecraft:grass_block", "minecraft:podzol", "minecraft:coarse_dirt")
OVERWORLD = "minecraft:overworld"


def _cell(state):
    p = tuple(state["block_position"][k] for k in "xyz")
    if not all(type(n) in (int, float) and math.isfinite(n) and int(n) == n for n in p):
        raise ValueError("invalid_cell")
    return tuple(map(int, p))


def _fit(state):
    return (state.get("dimension") == OVERWORLD and state.get("game_mode") == "survival"
            and state.get("is_dead") is False and state.get("on_fire") is False
            and state.get("has_gui") is False and state.get("is_using_item") is False
            and state.get("eyes_in_water") is False and 14 <= state["health"] <= 20
            and 10 <= state["food_level"] <= 20)


def _stopped(state):
    return state.get("is_pathing") is False and state.get("path_calculating") is False


def _outside(p, home, bounds):
    x, _, z = p
    x0, z0, x1, z1, _ = bounds
    return (math.hypot(x - home[0], z - home[2]) > home_surface.HOME_RADIUS + 6
            and max(x0 - x, x - x1, z0 - z, z - z1) > 6)


def _stand(client, goal):
    x, y, z = goal
    return (pearl_recovery._block(client, (x, y - 1, z)) in SURFACE
            and pearl_recovery._block(client, goal) in ("minecraft:air", "minecraft:leaf_litter")
            and all(pearl_recovery._block(client, (x, y + h, z)) == "minecraft:air"
                    for h in range(1, 4))
            and all(block == "minecraft:air" or block.endswith("_leaves")
                    for block in (pearl_recovery._block(client, (x, y + h, z))
                                  for h in range(4, 13))))


def _landing(client, here, home, bounds):
    x, _, z = here
    x0, z0, x1, z1, _ = bounds
    # Aim away from the nearest wall. Rotate equal-cost approaches after a stall.
    offsets = [(x0 - 14, z), (x1 + 14, z), (x, z0 - 14), (x, z1 + 14)]
    if _outside(here, home, bounds) and min(math.dist(o, (x, z)) for o in offsets) > 12:
        offsets.append((x, z))
    cx, cz = min(offsets, key=lambda p: math.dist(p, (x, z)))
    origin = dict(x=cx, y=home[1] - 1, z=cz)
    scan = _read(client, "find_blocks", blocks=list(SURFACE), center=origin, radius=12, limit=1024)
    if scan.get("complete") is not True or scan.get("center") != origin or scan.get("dimension") != OVERWORLD:
        return None
    floors = set()
    for row in scan["found"]:
        cell = tuple(row[k] for k in "xyz")
        if row["block"] not in SURFACE or any(type(n) is not int or abs(n - c) > 12
                                               for n, c in zip(cell, origin.values())):
            return None
        floors.add(cell)
    options = []
    for a, b, c in floors:
        goal = (a, b + 1, c)
        if (_outside(goal, home, bounds) and abs(b + 1 - home[1]) <= 8
                and math.hypot(a - x, c - z) <= 56 and not fenced_hazard(client, a, c)
                and all((a + i, b, c + j) in floors for i, j in pearl_recovery.SIDES)):
            options.append(goal)
    previous = getattr(client, "_pearl_egress_last", None)
    options.sort(key=lambda p: (previous is not None and math.dist(p, previous) < 6,
                                math.hypot(p[0] - cx, p[2] - cz), p))
    return next((p for p in options[:16] if _stand(client, p)), None)


def _exit_guard(client, start):
    # A remembered horizontal fence can surround a mine far below the water.
    # Leave it only from depth. Never approach the water or re-enter the fence.
    from .water_hazards import FENCE_RADIUS

    hazards = tuple(getattr(client, "_drowning_hazards", ()) or ())
    distances = {h: math.dist(start[::2], h[::2]) for h in hazards}

    def permitted(p):
        for h in hazards:
            distance = math.dist(p[::2], h[::2])
            if distance <= FENCE_RADIUS and (distances[h] > FENCE_RADIUS
                    or p[1] >= h[1] - 8 or distance < distances[h] - 1):
                return False
            distances[h] = max(distance, distances[h])
        return True

    return permitted


def _dry_departure_cell(client, goal, direction):
    from .pearl_ascent import DRY, ROCK

    x, y, z = goal
    dx, dz = direction
    try:
        floor = pearl_recovery._block(client, (x, y - 1, z))
        # A generic Baritone goal can descend into a single-deep hole
        # instead of placing a floor. The departure guard requires level
        # travel, so every candidate cell must already have solid support.
        if floor not in ROCK:
            return False
        bore = [(x, h, z) for h in (y, y + 1, y + 2)]
        walls = [(x + dz * side, h, z + dx * side)
                 for side in (-1, 1) for h in (y, y + 1)]
        return all(pearl_recovery._block(client, cell) in DRY for cell in bore + walls)
    except ValueError as exc:
        if str(exc) not in ("wet block", "unloaded block"):
            raise
        return False


def _departure(client, start, landing):
    """Choose a short dry tunnel toward the landing at the current depth."""
    x, y, z = start
    failed_start, failed_goals = getattr(client, "_pearl_departure_failures", (None, ()))
    visited = getattr(client, "_pearl_departure_visited", ())
    destination = landing[::2]
    vx, vz = destination[0] - x, destination[1] - z
    outward = (0, 1 if vz > 0 else -1) if abs(vz) > abs(vx) else (1 if vx > 0 else -1, 0)
    candidates = []
    for dx, dz in pearl_recovery.SIDES:
        # Permit a perpendicular leg if the direct bore is blocked.
        if (dx, dz) == (-outward[0], -outward[1]):
            continue
        permitted = _exit_guard(client, start)
        if not permitted(start):
            continue
        for distance in range(1, 6):
            goal = (x + dx * distance, y, z + dz * distance)
            if goal in visited or not permitted(goal) or not _dry_departure_cell(client, goal, (dx, dz)):
                break
            candidates.append((goal, (dx, dz)))

    def rank(candidate):
        goal, direction = candidate
        distance = math.dist(goal[::2], destination)
        return (start == failed_start and goal in failed_goals, direction != outward, distance)

    candidates.sort(key=rank)
    if not candidates:
        return None
    preferred, direction = candidates[0]
    if direction == outward:
        return preferred

    # Before taking a lateral leg, verify which side actually opens back into
    # a forward bore. A dry side tunnel can otherwise end at the same obstacle.
    best = None
    for goal, direction in candidates:
        if direction == outward:
            continue
        gx, _, gz = goal
        permitted = _exit_guard(client, goal)
        reach = 0
        for step in range(1, 4):
            ahead = (gx + outward[0] * step, y, gz + outward[1] * step)
            if ahead in visited or not permitted(ahead) or not _dry_departure_cell(client, ahead, outward):
                break
            reach = step
        if reach:
            score = (rank((goal, direction))[0], -reach, math.dist(start, goal))
            if best is None or score < best[0]:
                best = (score, goal)
    return best[1] if best else None


def _ascent(client, goal, guard):
    if not home_surface.restore_owed_home_route_settings(client):
        raise ValueError("pending_route_settings")
    before = {k: home_surface._read_route_setting(client, k) for k in SETTINGS}
    if any(v not in ("true", "false") for k, v in before.items() if k != "maxFallHeightNoWater"):
        raise ValueError("invalid_settings")
    restore = {}
    try:
        for key, value in SETTINGS.items():
            if before[key] != value:
                restore[key] = before[key]
                home_surface._write_route_setting(client, key, value)
        client._pearl_egress_last = goal
        return navigation.recovery_goto(client, *goal, timeout=150, tolerance=.1,
                                        check_interval=.25, route_guard=guard)
    finally:
        if restore:
            home_surface._owe(client, dict(reversed(restore.items())))
            try:
                if _stopped(_read(client, "get_state")):
                    home_surface.restore_owed_home_route_settings(client)
            except INTERRUPTS:
                raise
            except (ValueError, RuntimeError, OSError):
                emit_diagnostic("pearl_egress", reason="settings_restore_deferred")


def _mine_exit(client, run, anchor, here):
    """Use the miner's supported, non-digging retrace before planning a new exit."""
    from .tunnel_miner import MineAbort
    from .tunnel_return import RETURNED, resume_return
    from .tunnel_travel_defense import _supported_open_cell

    def supported(cell):
        return _supported_open_cell(cell, lambda p: pearl_recovery._block(client, p))

    rec = run.custom_data["iron_stockpile"]

    def ready(cell, *, stair_lip=False):
        # An overlapping tread is proven separately before guarded recentering.
        return (cell == here and home_surface.restore_owed_home_route_settings(client)
                and (stair_lip or supported(cell)))

    try:
        detail = resume_return(client, run, ready=ready)
    except MineAbort as exc:
        detail = exc.reason
    if detail is None:
        if abs(here[1] - anchor[1]) <= 8 and list(here) == list(rec["spine"][0]):
            detail = RETURNED
        else:
            return None
    reason = "tunnel_deferred" if rec.get("return_pending") else "tunnel_exhausted"
    goal = None
    if detail == RETURNED:
        goal = tuple(rec["spine"][0])
        rec["return_pending"] = True  # Preserve the retry if the final observation fails.
        live = _read(client, "get_state")
        here = _cell(live)
        verified = (here == goal and _fit(live) and _stopped(live) and live.get("is_on_ground") is True
                    and abs(here[1] - anchor[1]) <= 8 and supported(here)
                    and home_surface.restore_owed_home_route_settings(client))
        if verified or here == goal and abs(here[1] - anchor[1]) > 8:
            rec.pop("return_pending")
        reason = "tunnel_verified" if verified else "tunnel_unverified"
    success = reason == "tunnel_verified"
    emit_diagnostic("pearl_egress", reason=reason, position=here, target=goal,
                    detail=detail[:128], success=success)
    return success


def recover_to_surface(client, anchor, bounds, run=None) -> bool:
    """Require a known exclusion zone, dry surface stand and confirmed stop."""
    client._pearl_departure_receipt = None
    here = goal = None

    def finish(reason, success=False):
        emit_diagnostic("pearl_egress", reason=reason, position=here, target=goal, success=success)
        return success

    try:
        if pearl_recovery._pending(client) or getattr(client, "_home_route_active", 0):
            return finish("pending_controls")
        if not bounds or len(bounds) != 5 or len(anchor) != 3:
            return finish("unknown_wall")
        if any(type(v) is not int for v in (*anchor, *bounds)):
            return finish("invalid_bounds")
        x0, z0, x1, z1, y_hint = bounds
        if not (x0 < anchor[0] < x1 and z0 < anchor[2] < z1):
            return finish("inconsistent_wall")
        state = _read(client, "get_state")
        here = _cell(state)
        if (not _fit(state) or not _stopped(state) or state.get("is_on_ground") is not True
                or not -8 <= anchor[1] - here[1] <= 96 or math.dist(here, anchor) > 128):
            return finish("unsafe_start")
        if run is not None:
            result = _mine_exit(client, run, anchor, here)
            if result is not None:
                return result
        ceiling = min(anchor[1], y_hint) - 14
        if here[1] >= ceiling:
            if (abs(here[1] - anchor[1]) <= 8 and _stand(client, here)
                    and home_surface.restore_owed_home_route_settings(client)):
                return finish("already_on_surface", True)
            if here[1] >= ceiling + 3 and not _outside(here, anchor, bounds):
                return finish("protected_surface")
        goal = _landing(client, here, anchor, bounds)
        if not goal or goal[1] <= here[1]:
            return finish("no_loaded_landing")

        start = here
        leaving = not _outside(start, anchor, bounds) or fenced_hazard(client, start[0], start[2])
        climbing = not leaving and start[1] + 6 < goal[1]
        if climbing:
            from .pearl_ascent import next_leg

            landing = goal
            goal = next_leg(client, start, anchor, bounds, landing)
            if (not goal or not start[1] <= goal[1] < landing[1]
                    or not _outside(goal, anchor, bounds) or fenced_hazard(client, goal[0], goal[2])):
                return finish("no_safe_climb")
        if leaving:
            from .pearl_ascent import prepare_pick

            goal = _departure(client, start, goal)
            if goal is None:
                return finish("no_dry_departure")
            if not prepare_pick(client):
                return finish("departure_pick_not_ready")
        permitted = _exit_guard(client, start)

        def guard(live):
            p = _cell(live)
            if leaving and (p[1] != start[1]
                            or any(not min(a, b) <= v <= max(a, b)
                                   for a, b, v in zip(start[::2], goal[::2], p[::2]))):
                return False
            if climbing and (p[1] < start[1] or not _outside(p, anchor, bounds)
                             or any(not min(a, b) - 2 <= v <= max(a, b) + 2
                                    for a, b, v in zip(start[::2], goal[::2], p[::2]))):
                return False
            return (_fit(live) and start[1] - 1 <= p[1] <= goal[1] + 2
                    and math.hypot(p[0] - goal[0], p[2] - goal[2]) <= math.dist(start[::2], goal[::2]) + 8
                    and permitted(p)
                    and (p[1] < ceiling or (leaving and p[1] <= start[1] + 1) or _outside(p, anchor, bounds)))

        fresh = _read(client, "get_state")
        if (_cell(fresh) != start or not _stopped(fresh) or not guard(fresh)
                or fresh.get("is_on_ground") is not True):
            return finish("start_changed")
        if not _ascent(client, goal, guard):
            if leaving:
                failed_start, failed_goals = getattr(client, "_pearl_departure_failures", (None, ()))
                if failed_start != start:
                    failed_goals = ()
                # Keep per-stand history so consecutive failures try genuinely
                # different legs, including shorter ones through the same bore.
                client._pearl_departure_failures = (start, (*failed_goals, goal)[-20:])
            return finish(getattr(client, "_last_navigation_outcome", None) or "route_failed")
        for _ in range(5):
            live = _read(client, "get_state")
            here = _cell(live)
            if not _fit(live) or here != goal or not _stopped(live):
                return finish("arrival_unverified")
            if live.get("is_on_ground") is True:
                if leaving or climbing:
                    if climbing:
                        return finish("climb_waypoint")
                    visited = getattr(client, "_pearl_departure_visited", ())
                    client._pearl_departure_receipt = here
                    client._pearl_departure_visited = (*visited, start)[-32:]
                    return finish("outside_waypoint" if _outside(here, anchor, bounds)
                                  else "departure_waypoint")
                if getattr(client, "_home_route_owed", None) or not _stand(client, here):
                    return finish("landing_changed")
                return finish("surface_verified", True)
            time.sleep(.1)
        return finish("not_grounded")
    except INTERRUPTS:
        finish("survival_interrupted")
        raise
    except (ValueError, KeyError, TypeError, RuntimeError, OSError, OverflowError) as exc:
        if isinstance(exc, ValueError) and str(exc) in {
                "unverified_ascent_table", "invalid_table_stance", "unverified_ascent_pack",
                "unverified_pick_wear", "unloaded block", "wet block", "invalid_settings"}:
            return finish(str(exc))
        return finish(type(exc).__name__)
