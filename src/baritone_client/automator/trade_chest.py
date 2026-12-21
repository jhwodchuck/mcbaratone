"""A trade-only standing point for a single chest behind a row of chests."""

import time

from ..common import home_surface, navigation, pearl_shelter
from ..common.chest_pairs import _FACING
from ..common.path_lighting import _read
from ..common.tasks import SurvivalRecoveryRequired
from ..common.tunnel_travel_defense import _finite_vector

# Tell the loader to require a single chest again after opening.
OVER_RIM = object()


def _facing(block):
    state = block.get("state")
    if (block.get("loaded") is True and block.get("id") == "minecraft:chest"
            and isinstance(state, dict) and state.get("type") == "single"
            and state.get("waterlogged") == "false" and state.get("facing") in _FACING):
        return state["facing"]


def _layout(client, target, facing, front):
    for point in (target, front):
        block = _read(client, "get_block", **dict(zip("xyz", point)))
        direction = _facing(block)
        if not direction or (point == target and direction != facing):
            return False
        x, y, z = point
        for height in (1, 2):
            air = _read(client, "get_block", x=x, y=y+height, z=z)
            if air.get("loaded") is not True or air.get("id") not in pearl_shelter.AIR:
                return False
    return True


def _clear(client):
    screen = _read(client, "get_screen")
    if (type(screen.get("sync_id")) is not int or screen["sync_id"] != 0
            or screen.get("cursor_empty") is not True):
        raise ValueError("busy_screen")


def _landed(live, front):
    # The feet cell is the chest itself, one lower than Baritone's goal.
    feet = _finite_vector(live.get("position"))
    return (feet is not None and _finite_vector(live.get("block_position")) == front
            and abs(feet[1] - front[1] - .875) < .001
            and all(.0625 < feet[i] - front[i] < .9375 for i in (0, 2))
            and live.get("is_on_ground") is True and live.get("is_pathing") is False
            and live.get("path_calculating") is False)


def approach(client, pos, block):
    """Only move under village travel guards. Leave opening and transfer to the loader."""
    facing = _facing(block)
    if not facing:
        return False
    dx, dz = _FACING[facing]
    x, y, z = pos
    front = x+dx, y, z+dz
    if not _layout(client, pos, facing, front):
        return False
    _clear(client)
    if any(home_surface._read_route_setting(client, key) != "false" for key in ("allowBreak", "allowPlace")):
        raise ValueError("unprotected_chest_approach")

    def guard(live):
        return (live.get("dimension") == "minecraft:overworld" and live.get("game_mode") == "survival"
                and all(live.get(k) is False for k in ("is_dead", "on_fire", "eyes_in_water", "has_gui"))
                and 16 <= live.get("health", 0) <= 20 and 12 <= live.get("food_level", 0) <= 20)

    live = _read(client, "get_state")
    if not guard(live) or live.get("is_pathing") is not False or live.get("path_calculating") is not False:
        raise ValueError("unsafe_chest_approach")
    if not _landed(live, front):
        arrived = navigation.goto(client, x+dx, y+1, z+dz, timeout=10, tolerance=.1,
                                  check_interval=.15, route_guard=guard)
        if (getattr(client, "_last_navigation_survival_abort", False)
                or getattr(client, "_storage_survival_abort", False)):
            raise SurvivalRecoveryRequired("trade stand interrupted")
        # If a poll missed the jump, a grounded player at y+.875 can
        # look one block short of the integer goal after the path ends.
        if not arrived and getattr(client, "_last_navigation_outcome", None) != "stalled":
            raise ValueError("chest_route_unverified")
    for attempt in range(6):
        if attempt:
            time.sleep(.1)
        live = _read(client, "get_state")
        if not guard(live):
            raise ValueError("unsafe_chest_approach")
        if _landed(live, front):
            _clear(client)
            if not _layout(client, pos, facing, front):
                raise ValueError("chest_layout_changed")
            return OVER_RIM
    raise ValueError("chest_landing_unverified")
