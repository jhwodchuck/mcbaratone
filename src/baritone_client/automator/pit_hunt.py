"""One bounded trip from the iron mine to Endermen trapped in a cave pit."""

from functools import partial
import time

from ..common import pearl_pit
from ..common.combat import ensure_alive
from ..common.path_lighting import INTERRUPTS, _read
from ..common.pearl_combat import _PEARL, _frame
from ..common.pearl_telemetry import Hunt
from ..common.tunnel_miner import (MAX_TRAIL, MineAbort, own_cells_of, route_travel_seconds, saved_route)
from ..common.tunnel_travel_defense import _valid_step
from ..observability import emit_diagnostic
from .mining_checkpoint import checkpoint_progress

KEY = "pearl_pit"
SCAN_RADIUS = 60
RETRY = 1800.0
EMPTY_REST = 6 * 3600.0
MAX_FAILURES = 4
DIG_SECONDS = 1500.0


def _point(value):
    return tuple(value) if (isinstance(value, (list, tuple)) and len(value) == 3
                            and all(type(n) is int for n in value)) else None


def _record(state):
    data = state.custom_data.get(KEY)
    if not isinstance(data, dict):
        data = state.custom_data[KEY] = {}
    if not isinstance(data.get("pits"), dict):
        data["pits"] = {}
    return data


def _route(value):
    cells = [_point(c) for c in value] if isinstance(value, list) else []
    if (2 <= len(cells) <= MAX_TRAIL and None not in cells and len(set(cells)) == len(cells)
            and all(_valid_step(a, b) for a, b in zip(cells, cells[1:]))):
        return cells
    return []


def _saved_strike(row):
    """The cell dug on an earlier trip, whose rock can no longer be surveyed."""
    try:
        stand, approach, openings = row["strike"]
        cells = [_point(c) for c in (stand, approach, *openings)]
    except (KeyError, TypeError, ValueError):
        return None
    if len(cells) < 3 or None in cells:
        return None
    return pearl_pit.Strike(cells[0], cells[1], tuple(cells[2:]))


def survey(client, state, *, entities=None, height=None, now=None):
    """Remember pits seen from here. A missing observation removes nothing."""
    try:
        if entities is None:
            player, entities = _frame(client, SCAN_RADIUS)
            height = player["position"]["y"]
        found = pearl_pit.groups(entities, height)
        now = time.time() if now is None else now
        pits = _record(state)["pits"]
        for cell, count in found[:4]:
            row = pits.setdefault(",".join(map(str, cell)), {"cell": list(cell)})
            row.update(count=count, seen=now)
        for name in sorted(pits, key=lambda n: pits[n].get("seen", 0))[:-6]:
            del pits[name]
        return found
    except INTERRUPTS:
        raise
    except Exception as exc:
        emit_diagnostic("pearl_pit", stage="survey", reason=type(exc).__name__)
        return []


def _choose(state, spine, now):
    """The nearest known pit that is not resting, and where to leave the mine."""
    options = []
    for row in _record(state)["pits"].values():
        cell = _point(row.get("cell")) if isinstance(row, dict) else None
        if not cell or now < row.get("retry_at", 0) or row.get("failures", 0) >= MAX_FAILURES:
            continue
        saved = _route(row.get("spine"))
        if saved and saved[0] == spine[0]:
            options.append((-1, cell, row, saved))  # finish the tunnel already begun
            continue
        x, y, z = cell

        def digging(i):
            a, b, c = spine[i]
            return max(abs(a - x) + abs(c - z), abs(b - y + 2)) + .1 * i

        # A failed start may face a cave. The next trip leaves elsewhere.
        starts = sorted(range(1, len(spine)), key=digging)
        start = starts[min(row.get("failures", 0) * 2, len(starts) - 1)]
        options.append((digging(start), cell, row, spine[:start + 1]))
    return min(options, key=lambda o: o[0])[1:] if options else None


def resume(client, state):
    """Climb out first when the previous trip could not finish its return."""
    from ..common.tunnel_return import resume_return

    data = (getattr(state, "custom_data", None) or {}).get(KEY)
    if not isinstance(data, dict) or data.get("return_pending") is not True:
        return None
    # The group still in the pit must not read as a threat to the way out.
    pit = _point(data.get("pit"))
    make = partial(pearl_pit.PitMiner, pit=pit) if pit else None
    return resume_return(client, state, key=KEY, make=make)


def _prepare(client, state, entrance):
    from ..common.defence_walks import walk_resuming
    from ..common.house_door_travel import prepare_house_door_for_departure
    from ..common.navigation import goto
    from . import iron_stockpile as trips
    from .armor_recovery import _home
    from .mining_departure import prepare_reserve

    anchor = _home(state)
    if anchor is None or (not trips._near(client, anchor, trips.HOME_RANGE) and not trips._walk_home(client, anchor)):
        return "not at home"
    if trips._count(client, trips.TORCH) < trips.WANT_TORCHES:
        from .base_lighting import ensure_torches

        ensure_torches(client, state, trips.WANT_TORCHES, anchor)
    if trips._count(client, trips.TORCH) < trips.MIN_TORCHES:
        return "no torches"
    if reason := prepare_reserve(client, state, "iron"):
        return reason
    if not prepare_house_door_for_departure(client, state, anchor):
        return "house doorway unsafe"
    if (not walk_resuming(client, lambda t: goto(client, *entrance, timeout=t, tolerance=0.8), 150,
                          label="pit tunnel approach") or not trips._at_cell(client, entrance)):
        return "could not reach the mine entrance"
    return ""


def attempt(client, state, target, *, now=None):
    """Return True once a trip entered the mine, whatever it collected."""
    from ..common.inventory import count_item
    from . import iron_stockpile as trips

    now = time.time() if now is None else now
    data = _record(state)
    if now < data.get("retry_at", 0) or data.get("return_pending") is True:
        return False
    iron = trips._record(state)
    spine = _route(iron.get("spine"))
    if not spine or iron.get("return_pending") is True:
        return False
    survey(client, state, now=now)
    choice = _choose(state, spine, now)
    if not choice:
        return False
    pit, row, route = choice
    data["retry_at"] = now + RETRY  # an interrupted trip is paced as well
    if reason := _prepare(client, state, route[0]):
        emit_diagnostic("pearl_pit", stage="prepare", reason=reason, position=pit)
        return False

    before = count_item(client, _PEARL)
    hunt = Hunt(client, target, before)
    save = checkpoint_progress(client, state, data)

    def progress(trail):
        data["spine"] = saved_route(trail)
        save(trail)

    miner = pearl_pit.PitMiner(client, pit, surface_y=route[0][1], spine=route, entrance=route[0],
                               deadline=time.monotonic() + route_travel_seconds(route), on_progress=progress)
    miner.reserve_escape_pick = True
    miner.protect_floors(spine)  # never cut into the iron route beyond the branch
    miner.own |= own_cells_of(spine)
    # Any interruption from here on, even a restart, leads back up the tunnel.
    data.update(pit=list(pit), spine=saved_route(route), return_pending=True, return_attempts=0, return_best_index=len(route))
    outcome = "interrupted"
    fought = False
    try:
        try:
            miner.descend(route)
            miner.check()
            miner.deadline = time.monotonic() + DIG_SECONDS
            strike = _saved_strike(row)
            if strike is None or miner.cell() != strike.stand:
                row.pop("strike", None)
                strike = miner.approach()
            row["strike"] = [strike.stand, strike.approach, list(strike.openings)]
            hunt.record("arrival", position=strike.stand)
            miner.open(strike)
            fought = True
            outcome = pearl_pit.fight(client, pit, strike, target, hunt)
            miner.close(strike)
            pearl_pit.calm(client)
        except MineAbort as exc:
            outcome = exc.reason
        except INTERRUPTS:
            raise
        except Exception as exc:  # Doubtful telemetry: stop and climb out now.
            outcome = type(exc).__name__
        ensure_alive(client, _read(client, "get_state"))
        data["spine"] = saved_route(miner.trail)
        data["return_best_index"] = len(data["spine"])
        if miner.retreat():
            data.pop("return_pending")
        final = count_item(client, _PEARL)
    except BaseException as exc:
        hunt.finish(None, type(exc).__name__)
        raise
    hunt.finish(final, outcome)
    if fought:
        row["spine"] = saved_route(miner.trail)
        row["failures"] = 0 if hunt.counts["encounter"] else row.get("failures", 0) + 1
        row["retry_at"] = now + (EMPTY_REST if outcome == "cleared" else RETRY)
    else:
        # Keep a partial tunnel only while the obstacle is time or supplies.
        blocked = outcome in ("no sealed route to the pit", "pit tunnel too long") or "floor" in outcome
        if blocked:
            row.pop("spine", None)
            row.pop("strike", None)
        elif len(miner.trail) > len(route):
            row["spine"] = saved_route(miner.trail)
        row["failures"] = row.get("failures", 0) + 1
        row["retry_at"] = now + RETRY
    emit_diagnostic("pearl_pit", stage="trip", reason=outcome, position=pit, pearls=final,
                    gained=max(0, final - before), returned="return_pending" not in data)
    return True
