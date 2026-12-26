"""Find a short, level, supported walk back to a displaced miner's saved route."""

import time

from .combat_action import exclusive_combat_action
from .tunnel_travel_defense import _supported_open_cell
from ..observability import emit_diagnostic


def rejoin(miner, here, forward):
    candidates = [p for p in forward if p[1] == here[1] and
                  abs(p[0] - here[0]) + abs(p[2] - here[2]) <= 5]
    return _join_walk(miner, here, candidates, time.monotonic() + 45)


def rejoin_after_defense(miner, off, cell, return_deadline):
    """Never issue a free-ranging goal to recover a failed corridor hop."""
    from .tunnel_miner import MineAbort

    deadline = min(time.monotonic() + 45, miner.deadline if return_deadline is None else return_deadline)
    if (off[1] != cell[1] or abs(off[0] - cell[0]) + abs(off[2] - cell[2]) > 5
            or time.monotonic() >= deadline or getattr(miner, "_joining", False)):
        emit_diagnostic("tunnel_rejoin", position=off, target=cell, steps=0)
        raise MineAbort("could not rejoin the tunnel after defence")
    print(f"TUNNEL MINER: defence left the bot at {off}; rejoining the tunnel at {cell}")
    _join_walk(miner, off, [cell], deadline)


def _join_walk(miner, here, candidates, deadline):
    from .tunnel_miner import MineAbort

    if candidates:
        miner.check(returning=True)
        # Live A1 2026-12-14..15: 24 returns stopped "controls busy" on one
        # contended non-blocking try; a short eat or shield raise ends in ~2 s.
        with exclusive_combat_action(miner.client, blocking=False, wait_seconds=2.0) as owned:
            if not owned:
                raise MineAbort("tunnel rejoin controls busy")
            live = miner.state()
        if (live["cell"] != here or live.get("is_on_ground") is not True
                or live.get("is_pathing") is not False or live.get("path_calculating") is not False):
            raise MineAbort("tunnel rejoin not settled")
        if not _supported_open_cell(here, miner.block):
            raise MineAbort("tunnel rejoin start unsupported")
        route = _walk(miner, here, candidates, deadline)
        if route:
            emit_diagnostic("tunnel_rejoin", position=here, target=route[-1], steps=len(route))
            # An interruption inside the recovery walk must not start
            # another nested rejoin or reset the deadline.
            miner._joining = True
            try:
                miner._hop(route, timeout=8, returning=True, return_deadline=deadline)
            finally:
                miner._joining = False
            if miner.cell() == route[-1]:
                return route[-1]
    raise MineAbort("off the recorded tunnel")


def _walk(miner, here, targets, deadline):
    """Search at most five steps without digging or leaving the current level."""
    def distance(cell):
        return min(abs(cell[0] - p[0]) + abs(cell[2] - p[2]) for p in targets)

    queue = [(here, [])]
    seen = {here}
    while queue:
        (x, y, z), path = queue.pop(0)
        for cell in sorted(((x+1, y, z), (x-1, y, z), (x, y, z+1), (x, y, z-1)), key=distance):
            if cell in seen or len(path) + 1 + distance(cell) > 5:
                continue
            if len(seen) > 24 or time.monotonic() >= deadline:
                return []
            seen.add(cell)
            if not _supported_open_cell(cell, miner.block):
                continue
            if cell in targets:
                return path + [cell]
            queue.append((cell, path + [cell]))
    return []


RETURNED = "tunnel return verified before local work"


def legacy_return_due(state):
    """Recognize exhausted checkpoints before floor, threat and landing fixes."""
    data = getattr(state, "custom_data", None) or {}
    rec = data.get("iron_stockpile")
    return (data.get("pearl_ascent_pending") is True and isinstance(rec, dict)
            and type(rec.get("return_attempts")) is int
            and (("return_pending" not in rec and rec["return_attempts"] == 2)
                 or (rec.get("return_pending") is False and rec["return_attempts"] == 5
                     and "return_transient_closed" not in rec)
                 or (rec.get("return_pending") is False and rec["return_attempts"] == 6
                     and rec.get("return_transient_closed") is True and "return_edge_checked" not in rec))
            and isinstance(rec.get("spine"), list)
            and type(rec.get("return_best_index")) is int
            and rec["return_best_index"] == len(rec["spine"]))


def _close_return(rec):
    rec["return_pending"] = False
    # Do not mistake new terminal outcomes for a pre-fix checkpoint.
    if rec.get("return_attempts") == 5:
        rec["return_transient_closed"] = True
    if rec.get("return_attempts") in (5, 6):
        rec["return_edge_checked"] = True


def resume_return(client, state, *, ready=None, key="iron_stockpile", make=None):
    """Before starting surface jobs, retry an interrupted return near its deep route."""
    from .tunnel_miner import TunnelMiner, MineAbort, MAX_TRAIL
    from .combat import ensure_alive
    from .tunnel_travel_defense import _valid_step

    rec = (getattr(state, "custom_data", None) or {}).get(key)
    legacy = key == "iron_stockpile" and legacy_return_due(state)
    if not legacy and (not isinstance(rec, dict) or rec.get("return_pending") is not True):
        return None
    raw = rec.get("spine")
    spine = ([tuple(p) for p in raw] if isinstance(raw, list)
             and all(isinstance(p, (list, tuple)) for p in raw) else [])
    if (not 2 <= len(spine) <= MAX_TRAIL or not all(_valid_step(a, b) for a, b in zip(spine, spine[1:]))
            or len(set(spine)) != len(spine)):
        _close_return(rec)
        return "tunnel return route invalid"
    miner = (make or TunnelMiner)(client, surface_y=spine[0][1], deadline=time.monotonic(), spine=spine)
    try:
        live = miner.state()
    except MineAbort:
        return "tunnel return position unavailable"
    ensure_alive(client, live)
    here = live["cell"]
    from .tunnel_spur import SpurWalk, anchor, plan, recenter

    interrupted = legacy and rec["return_attempts"] == 6
    if interrupted and ready is None:
        return None
    displaced = legacy and rec["return_attempts"] == 5 and here not in spine
    if displaced and ready is None:
        # A scheduler probe must leave this choice to the guarded ascent.
        return None
    if (live.get("dimension") != "minecraft:overworld" or here[1] >= spine[0][1]
            or (not displaced and not any(sum(abs(a-b) for a, b in zip(here, step)) <= 8 for step in spine))):
        _close_return(rec)
        return None
    landing = anchor(client, live, spine) if interrupted or (not legacy and here not in spine) else None
    if interrupted and (not landing or len(spine) - 1 - landing[0] < 4):
        _close_return(rec)
        return "interrupted tunnel return position unverified"
    edge = landing and landing[1]
    if edge and ready is None:
        return None
    if legacy and ((not displaced and not interrupted and here not in spine) or live.get("is_on_ground") is not True
                   or live.get("is_pathing") is not False or live.get("path_calculating") is not False):
        return None
    if legacy and ready is None:
        try:
            if not _supported_open_cell(here, miner.block):
                return None
        except MineAbort:
            return "tunnel return start unverified"
    if displaced:
        deadline = time.monotonic() + 90
        route = plan(client, here, spine, deadline)
        if not route:
            return None
    if ready is not None and not (ready(here, stair_lip=True) if edge else ready(here)):
        return "tunnel return start unverified"
    if legacy or edge:
        # An interrupted recenter must not start an endless stream of goals.
        _close_return(rec)
    if edge:
        recenter(SpurWalk(client, surface_y=spine[0][1], deadline=time.monotonic() + 20), spine, landing[0])
        here = spine[landing[0]]
        if not legacy:
            rec["return_pending"] = True
    if legacy:
        if interrupted and here not in spine:
            route = [spine[landing[0]]]
            deadline = time.monotonic() + 20
        if displaced or (interrupted and here not in spine):
            SpurWalk(client, surface_y=spine[0][1], deadline=deadline).walk(here, route)
            here = route[-1]
        emit_diagnostic("tunnel_return_rearmed", position=here, index=spine.index(here),
                        attempts=rec["return_attempts"])
    if miner.retreat():
        rec.pop("return_pending")
        rec["return_attempts"] = 0
        return RETURNED
    # A long return may be interrupted more than once. Persist the best
    # verified route index so back-and-forth displacement earns no retries.
    try:
        stop = miner.state()
    except MineAbort:
        return "tunnel return position unavailable"
    best = rec.get("return_best_index")
    if type(best) is not int or not 0 <= best < len(spine):
        best = len(spine)
    if here in spine:
        best = min(best, spine.index(here))
    reached = anchor(client, stop, spine)
    if landing and stop["cell"] not in spine:
        best = min(best, landing[0])
    if reached and best - reached[0] >= (1 if stop["cell"] in spine else 4):
        rec["return_pending"] = True
        rec["return_best_index"] = reached[0]
        rec["return_attempts"] = 0
        return "tunnel return advanced: " + miner.stats.retreat_reason
    # A permanently broken route must not trap the scheduler in endless retries.
    attempts = rec.get("return_attempts")
    rec["return_attempts"] = attempts + 1 if type(attempts) is int and attempts >= 0 else 1
    transient = any(word in miner.stats.retreat_reason for word in ("busy", "hostile mob", "defence", "combat"))
    if legacy or rec["return_attempts"] >= (5 if transient else 2):
        _close_return(rec)
        return "tunnel return exhausted: " + miner.stats.retreat_reason
    return "tunnel return pending: " + miner.stats.retreat_reason
