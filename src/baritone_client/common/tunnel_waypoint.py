"""Bounded recovery at verified tunnel waypoints and stair lips."""

import math
import time

from .. import observability
from .tunnel_planner import is_support
from .tunnel_travel_defense import (
    CorridorStepDefense, _finite_vector, _player_failure, _snapshot_failure, _valid_step, turn_landing,
)


def _report(live, target, beyond, returning, reason, outcome):
    observability.emit_diagnostic(
        "tunnel_waypoint", position=_finite_vector(live.get("position")),
        target=target, beyond=beyond, returning=returning, reason=reason, outcome=outcome,
    )


def _settled(live, target, beyond):
    if _player_failure(live, target, beyond, None) is not None:
        return False
    if (live.get("is_on_ground") is not True or live.get("is_pathing") is not False
            or live.get("path_calculating") is not False or live.get("fall_distance") != 0
            or live.get("on_fire") is not False or live.get("eyes_in_water") is not False):
        return False
    position = _finite_vector(live["position"])
    vx, vy, vz = _finite_vector(live["velocity"])
    return math.hypot(vx, vz) <= 0.05 and abs(vy) <= 0.1 and abs(position[1] - live["cell"][1]) <= 0.01


def _on_lip(live, target, beyond):
    """The player center crossed the edge, but the hitbox still overlaps the tread."""
    if not _valid_step(target, beyond) or beyond[1] != target[1] - 1:
        return False
    if live.get("cell") != (beyond[0], target[1], beyond[2]) or not _settled(live, target, beyond):
        return False
    position = _finite_vector(live["position"])
    axis = 0 if target[0] != beyond[0] else 2
    # Half the player's width is 0.3 blocks. Require actual overlap.
    return abs(position[axis] - (target[axis] + 0.5)) < 0.8


def recover_lip(miner, arrival, target, beyond, returning, return_deadline, *, retry, origin=None):
    """Recenter once, then try exactly one guarded step down from a proven lip.

    Return the verified arrival only. Neither a fractional position nor a
    successful navigation response counts as visiting a waypoint.
    """
    from .navigation import goto
    from .tunnel_miner import MineAbort

    landing = beyond
    if not _on_lip(arrival, target, landing):
        # Momentum follows the incoming stair even when the route turns.
        # Prove a safe one-block drop there, but never walk into it.
        turned = None if retry or origin is None else turn_landing(origin, target, beyond)
        if (beyond is None and not retry and _valid_step(origin, target)
                and origin[1] == target[1] + 1):
            # At the last stair, probe the forward cell for support only.
            # It is never a navigation goal or a recorded waypoint.
            turned = (2 * target[0] - origin[0], target[1] - 1, 2 * target[2] - origin[2])
        if turned is not None:
            landing = turned
        if not _on_lip(arrival, target, landing):
            _report(arrival, target, beyond, returning, "waypoint_miss", "standard_recovery")
            return None
    live = miner.check(returning=returning)
    if not _on_lip(live, target, landing):
        _report(live, target, beyond, returning, "unstable_lip", "aborted")
        raise MineAbort("tunnel stair lip changed before recovery")
    destination = beyond if retry else target
    toward = landing
    if landing != beyond and is_support(miner.block(landing)):
        # Solid ground past the turn: the bot rolled on level, standing on it.
        # Live A1 2026-12-15: gold ore there refused every recenter and the
        # trip with it, though stepping back onto the tread is a level move.
        toward = (landing[0], target[1], landing[2])
    guard = CorridorStepDefense(miner.client, target, toward, miner.block)
    if not guard.preflight() or miner.block((landing[0], landing[1] + 2, landing[2])) not in {
        "minecraft:air", "minecraft:cave_air", "minecraft:torch",
    }:
        _report(live, target, beyond, returning, "unsafe_stair", "aborted")
        raise MineAbort(guard.abort_reason or "tunnel stair headroom unavailable")
    deadline = return_deadline if returning else miner.deadline
    remaining = 10 if deadline is None else min(10, int(deadline - time.monotonic()))
    if remaining < 1:
        raise MineAbort("return route time limit" if returning else "time")
    action = "continue_down" if retry else "recenter"
    if landing != beyond:
        action = "recenter_end" if beyond is None else "recenter_turn"
    _report(live, target, beyond, returning, "stair_lip", action)
    result = None
    try:
        goto(miner.client, *destination, timeout=remaining, check_interval=0.25,
             tolerance=0.5, on_defense=guard)
        if guard.abort_reason or getattr(miner.client, "_last_navigation_survival_abort", False):
            raise MineAbort(guard.abort_reason or "survival interrupted stair recovery")
        result = miner.check(returning=returning)
        if (result["cell"] == destination and not _settled(result, target, landing)
                and (deadline is None or time.monotonic() + 0.25 < deadline)):
            time.sleep(0.25)
            result = miner.check(returning=returning)
    finally:
        guard.finish(result)
    if result["cell"] == destination and _settled(result, target, landing):
        _report(result, target, beyond, returning, action, "verified")
        return result
    if landing == beyond and not retry and _on_lip(result, target, beyond):
        return recover_lip(miner, result, target, beyond, returning, return_deadline, retry=True)
    _report(result, target, beyond, returning, action, "missed")
    raise MineAbort("blocked while recovering tunnel stair")


def rewind_step(miner, cells, index, guard, prior_cancel, returning, return_deadline):
    """Re-anchor after background defense carried us back along the same route.

    The original hop remains refused. Only accept a previous waypoint after
    a verified stop and a newer, quiet combat frame. Never issue a shortcut.
    """
    client = miner.client
    cancel = getattr(client, "_last_navigation_cancel", None)
    deadline = return_deadline if returning else miner.deadline
    if (not isinstance(cancel, dict) or cancel is prior_cancel or cancel.get("cancel_status") != "stopped"
            or getattr(client, "_last_navigation_outcome", None) != "defense_abort"
            or getattr(client, "_last_navigation_survival_abort", False)
            or deadline is None or time.monotonic() >= deadline):
        return None
    if index < 2:
        return None
    old = guard.displaced
    # The safety thread can finish its escape while a corridor goal is
    # still active. A stopping player may coast to the neighboring step.
    start = max(0, index - 1 - 40)  # At most forty steps behind the last arrival.
    previous = cells[start:index - 1]
    point = _finite_vector(old["player"]["block_position"])
    if (not previous or previous.count(point) != 1 or old.get("serialization_errors")
            or old.get("radius") != 16 or old.get("error") or old.get("success") is False
            or old.get("complete") is False or old.get("snapshot_valid") is False
            or old.get("status") in ("error", "failed", "failure")):
        return None
    origin = start + previous.index(point)
    if _snapshot_failure(old, point, cells[origin + 1], None):
        return None
    stopped = cancel.get("stop_state")
    if not isinstance(stopped, dict) or stopped.get("is_pathing") is not False:
        return None
    stop = _finite_vector(stopped.get("block_position"))
    if previous.count(stop) != 1:
        return None
    at = start + previous.index(stop)
    if abs(at - origin) > 1:
        return None
    return _verified_landing(miner, cells, at, old["tick"], returning, deadline, "earlier_waypoint")


def return_landing(miner, cells, index, observed, prior_cancel, deadline):
    """Never send an escape back toward the threat when already farther home.

    Accept only a stopped player on a unique upcoming return cell with
    another verified step ahead. This never authorizes travel over skipped
    terrain or changes the saved route or deadline.
    """
    from .tunnel_miner import MineAbort

    if observed not in cells[index + 1:]:
        return None
    client = miner.client
    cancel = getattr(client, "_last_navigation_cancel", None)
    at = cells.index(observed)
    stopped = cancel.get("stop_state") if isinstance(cancel, dict) else None
    if (cells.count(observed) != 1 or at - index >= 40 or at + 1 >= len(cells)
            or not isinstance(stopped, dict) or cancel is prior_cancel or cancel.get("cancel_error")
            or cancel.get("cancel_status") != "stopped" or stopped.get("is_pathing") is not False
            or _finite_vector(stopped.get("block_position")) != observed
            or type(stopped.get("snapshot_tick")) is not int or stopped["snapshot_tick"] < 0
            or getattr(client, "_last_navigation_outcome", None) != "defense_abort"
            or getattr(client, "_last_navigation_survival_abort", False) or deadline is None):
        raise MineAbort("tunnel escape landing stop unverified")
    result = _verified_landing(miner, cells, at, stopped["snapshot_tick"], True, deadline, "return_waypoint")
    if result is None:
        raise MineAbort("tunnel escape landing unsafe")
    return result


def _verified_landing(miner, cells, at, tick, returning, deadline, reason):
    from .combat_action import exclusive_combat_action
    from .defense import assess_threats
    from .tunnel_travel_defense import corridor_snapshot
    from .path_lighting import INTERRUPTS, _read

    client = miner.client
    here, target = cells[at], cells[at + 1]
    for attempt in range(4):
        if attempt:
            time.sleep(.2)
        if time.monotonic() >= deadline:
            break
        with exclusive_combat_action(client, blocking=False) as owned:
            if not owned:
                continue
            if not CorridorStepDefense(client, here, target, miner.block).preflight():
                return None
            try:
                frame = _read(client, "get_combat_snapshot", radius=16)
            except INTERRUPTS:
                raise
            except Exception:
                return None
            if (frame.get("radius") != 16 or frame.get("serialization_errors")
                    or _snapshot_failure(frame, here, target, None)):
                return None
            if reason == "return_waypoint":
                # Use the ordinary guarded hop's exact occlusion checks.
                frame = corridor_snapshot(frame, here, target)
                if frame is None:
                    return None
            player = frame["player"]
            if (_finite_vector(player.get("block_position")) != here
                    or player.get("game_mode") != "survival" or player["health"] < 16
                    or player.get("has_gui") is not False or player.get("is_using_item") is not False
                    or assess_threats(frame["entities"], player)
                    or any(mob["type"] == "minecraft:player" for mob in frame["entities"])):
                return None
            if (frame["tick"] > tick and _settled(dict(player, cell=here), here, target)
                    and time.monotonic() < deadline):
                _report(player, target, cells[at + 2] if at + 2 < len(cells) else None, returning, reason, "verified")
                return at
    return None
