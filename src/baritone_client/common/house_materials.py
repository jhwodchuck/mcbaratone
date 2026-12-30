"""Decide when a house pass must gather materials and when it can start placing.

Live A1 (2026-12-29): an explosion took 50 wall and roof blocks and the door.
The pack held 64 planks and 17 doors, which covers the whole repair. The builder
still reserved 18 planks to craft a door, asked for 68, and gave up when a full
pack could not take four more. A carried door now counts, and an upkeep repair
spends what it has before anyone walks off to gather more.

Inventory goes through ``base`` at call time, so the house code and its tests
share one implementation.
"""

from __future__ import annotations

import time

#: Kept for the table and chest that follow the shell.
FURNISHING_PLANKS = 8
#: The same reserve plus the planks a door is crafted from.
FURNISHING_AND_DOOR_PLANKS = 18
DOOR_PLANKS = 6
#: One upkeep pass shares the controller with every other job. It stops here,
#: and at dusk, and the next pass continues from what is standing.
UPKEEP_PASS_SECONDS = 300.0
UPKEEP_DAY_END = 11500


def _planks(client) -> int:
    from . import base

    return sum(base.count_item(client, item) for item in base._ALL_PLANKS)


def planks_ready(client, missing_shell: int, door_present: bool, upkeep: bool) -> bool:
    """Whether wall, roof and door work can start, gathering wood if it must.

    A build phase still waits for its full material list. An upkeep repair
    places what is carried: every block closes a hole, and the
    next pass finds the rest.
    """
    from . import base

    door_ready = door_present or base.first_available_item(client, base._ALL_DOORS) is not None
    required = missing_shell + (FURNISHING_PLANKS if door_ready else FURNISHING_AND_DOOR_PLANKS)
    if upkeep and not missing_shell and (door_ready or any(
            base.count_item(client, item) >= DOOR_PLANKS for item in base._ALL_PLANKS)):
        return True  # only the floor, the interior or the door is left
    carried = _planks(client)
    if carried >= required:
        return True
    if upkeep and missing_shell and carried > 0:
        print(f"Good house repair will place {carried} carried plank(s) of {required} wanted.")
        return True
    if not base._prepare_house_planks(client, required):
        return False
    carried = _planks(client)
    if carried < required:
        print(f"Good house needs {required} planks; only {carried} available")
    return carried >= required


def must_gather_stone(missing_floor: int, carried: int, required: int, upkeep: bool) -> bool:
    """An upkeep repair digs for stone only when a floor hole has nothing to fill it."""
    if upkeep:
        return missing_floor > 0 and carried <= 0
    return carried < required


def upkeep_limit(client, upkeep: bool):
    """Return a check that turns true, and stays true, once a pass must end.

    Live A1 (2026-12-29): slow placements kept the first repair outside for
    fourteen minutes, past sunset. Nothing looked at the clock between blocks.
    """
    deadline = time.monotonic() + UPKEEP_PASS_SECONDS
    over = False

    def check() -> bool:
        nonlocal over
        if upkeep and not over:
            clock = client.transport.dispatch("get_state", {}).get("world_time", 0)
            over = time.monotonic() >= deadline or int(clock or 0) % 24000 >= UPKEEP_DAY_END
            if over:
                print("Good house repair: out of time, the next pass continues here.")
        return over

    return check


def until(stop, items):
    """Yield items for as long as ``stop()`` is false."""
    for item in items:
        if stop():
            return
        yield item


def defer_failed(client, upkeep: bool, floor, shell, door_present: bool):
    """Leave out the cells that failed on the last upkeep pass, while others wait.

    Every pass starts with the floor, in the same order. A few cells that can
    never be placed could otherwise use up each pass and leave the walls open.
    A skipped cell gets its turn again on the pass after. Returns the cells to
    try and the set in which this pass records its own failures.
    """
    if not upkeep:
        return floor, shell, set()
    last = getattr(client, "_house_failed_cells", frozenset())
    client._house_failed_cells = failed = set()
    fresh = [[cell for cell in cells if tuple(cell[:3]) not in last] for cells in (floor, shell)]
    if any(fresh) or not door_present:
        floor, shell = fresh
    return floor, shell, failed


__all__ = ["defer_failed", "must_gather_stone", "planks_ready", "until", "upkeep_limit"]
