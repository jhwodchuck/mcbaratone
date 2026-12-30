"""Get a submerged player's head into air before its breath runs out.

Every bridge read costs 0.1 to 0.14 s and a player without a movement goal
sinks, so a movement command always comes before a search. Live A1
2026-12-30 drowned twice inside a rescue that was still reading blocks.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from .movement_recovery import block_position
from .surface_recovery_helpers import _state_has_breathing_air

_UP, _FALLBACK = "up", "surface"
_SHORE_RETRY_SECONDS = 10.0


def reach_breathing_air(
    client: Any,
    *,
    timeout: float,
    ensure_alive: Callable[[Any, Optional[dict]], None],
    require_stable_support: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Swim up, then look for a shore; optionally go on until footing is stable."""
    from . import surface_recovery as water

    timeout = max(0.0, float(timeout))
    deadline = clock() + timeout
    state = client.transport.dispatch("get_state", {})
    initial = block_position(state)
    water._configure_surface_pathing(client, sleep=sleep)
    if require_stable_support:
        # Loaded flooded shafts need several seconds to swim a vertical
        # column before the supported-air-pocket logic can run. The emergency
        # breathing path keeps its fast fallback; stable recovery can spend a
        # bounded larger slice of its own timeout on the upward goal.
        window = min(12.0, max(4.0, timeout * 0.35))
    else:
        window = min(3.0, max(1.0, timeout * 0.4))
    # A search from the lake bed ranks wet slopes first, so it does not delay
    # the one made afloat. After a search afloat fails, or a submerged scan
    # finds no air above, wait before repeating it.
    route, stable, rescan_at, bed_searched, shore_at = None, False, 0.0, False, 0.0
    first_y = highest_y = None
    surfaced = False  # breathed at some point on the current route
    progress_deadline = deadline

    def head_dry(live: dict, position: tuple[int, int, int]) -> bool:
        # Bobbing puts the feet a block lower while the eyes stay dry, so the
        # head's block is only a stand-in for bridges that do not report eyes.
        eyes = live.get("eyes_in_water")
        return not eyes if isinstance(eyes, bool) else water._head_is_dry(client, position)

    def ascend(position: tuple[int, int, int]) -> bool:
        # Looking for a two-high space is worth little time: nothing swims meanwhile.
        return water._start_loaded_column_ascent(
            client, position, require_stable_support=stable, clock=clock,
            deadline=min(deadline, clock() + 1.5) if stable else deadline,
        )

    def swim_ashore(position: tuple[int, int, int]) -> bool:
        return water._swim_to_loaded_dry_shore(
            client, position, timeout=timeout, deadline=deadline, clock=clock, sleep=sleep,
        ) is not None

    def started(kind: str, height: Optional[int] = None) -> None:
        # Time and height count from the command. Reading a column takes
        # seconds and the player sinks meanwhile, so a climb has no height
        # until the next poll.
        nonlocal route, first_y, highest_y, progress_deadline, surfaced
        route, first_y, highest_y, surfaced = kind, height, height, False
        progress_deadline = min(deadline, clock() + (window if stable else min(window, 5.0)))

    try:
        # Under water always aim for the nearest breath. The two-high level is
        # above the surface, where Baritone has no footing and plans no route.
        dry = head_dry(state, initial)
        if not dry and ascend(initial):
            started(_UP)
        if route is None:
            if not dry:
                rescan_at = clock() + 4.0
            bed_searched = not dry
            if swim_ashore(initial):
                return True
            if dry:
                shore_at = clock() + _SHORE_RETRY_SECONDS
        while True:
            now = clock()
            if now >= deadline:
                return False
            state = client.transport.dispatch("get_state", {})
            ensure_alive(client, state)
            current = block_position(state)
            dry = head_dry(state, current)
            if not dry and (surfaced or stable):
                # Baritone drops a goal on arrival, and the player sinks again.
                route = None
            surfaced = surfaced or dry
            if dry:
                aquatic = water.position_is_aquatic(client, current)
                if aquatic and now >= shore_at:
                    if swim_ashore(current):
                        return True
                    shore_at = clock() + _SHORE_RETRY_SECONDS
                    # The search took time without a goal: look again.
                    route = None
                    state = client.transport.dispatch("get_state", {})
                    ensure_alive(client, state)
                    current = block_position(state)
                    if not head_dry(state, current):
                        continue
                    aquatic = water.position_is_aquatic(client, current)
                if _state_has_breathing_air(state) and (
                    not require_stable_support
                    or (not aquatic and water._has_stable_support(client, current))
                ):
                    return True
                if require_stable_support and not aquatic:
                    ledge = water._excavate_supported_breathing_ledge(client, current)
                    if ledge is not None:
                        print(f"SURVIVAL: excavated supported breathing ledge at {ledge}")
                        return True
                    if water._place_support_below_breathing_position(client, current):
                        print(
                            "SURVIVAL: stabilized breathing air with carried "
                            f"support at {current}"
                        )
                        return True
                if require_stable_support and route == _UP and not stable:
                    route = None  # reach for footing while the head is dry
            if route is None:
                stable = require_stable_support and dry
                if (dry or now >= rescan_at) and ascend(current):
                    started(_UP)
                else:
                    if not dry and now >= rescan_at:
                        rescan_at = clock() + 4.0
                    client.transport.dispatch("chat", {"message": "#surface"})
                    started(_FALLBACK, current[1])
            else:
                if first_y is None:
                    first_y = highest_y = current[1]
                if current[1] < first_y - 2:
                    print("SURVIVAL: surface route moved downward; aborting it")
                    return False
                if current[1] > highest_y:
                    # Vertical progress earns another bounded progress window,
                    # while the overall drowning timeout remains unchanged.
                    progress_deadline = min(deadline, now + window)
                highest_y = max(highest_y, current[1]) if current[1] >= first_y else current[1]
                if now >= progress_deadline:
                    print(f"SURVIVAL: {route} route made no vertical progress; trying another")
                    client.transport.dispatch("chat", {"message": "#stop"})
                    client.transport.dispatch("cancel", {})
                    if route == _FALLBACK:
                        route = None
                    elif not dry and not bed_searched:
                        bed_searched, route = True, None
                        if swim_ashore(current):
                            return True
                        continue
                    else:
                        client.transport.dispatch("chat", {"message": "#surface"})
                        started(_FALLBACK, current[1])
            sleep(0.5)
    finally:
        client.transport.dispatch("chat", {"message": "#stop"})
        client.transport.dispatch("cancel", {})
