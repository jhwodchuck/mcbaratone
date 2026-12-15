"""Bounded recovery when a player's feet straddle the lip of a saved stair."""

import math
import time

from .. import observability
from .tunnel_planner import is_support
from .tunnel_travel_defense import (
    CorridorStepDefense, _finite_vector, _player_failure, _valid_step, turn_landing,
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
