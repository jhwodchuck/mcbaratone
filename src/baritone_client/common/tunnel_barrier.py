"""Close exposed cave mouths beside a saved underground staircase on the way in."""

import time

from ..observability import emit_diagnostic
from . import home_surface, inventory, pearl_shelter
from .combat_action import exclusive_combat_action
from .path_lighting import INTERRUPTS, _read
from .tunnel_floor import AIR, COBBLE
from .tunnel_travel_defense import _supported_open_cell

ROCK = {COBBLE, "minecraft:stone", "minecraft:deepslate", "minecraft:tuff",
        "minecraft:andesite", "minecraft:granite", "minecraft:diorite", "minecraft:cobbled_deepslate"}
LIMIT = 6


def _survey(miner, here):
    """A sparse view only nominates openings. Never use it to authorize placement."""
    x, y, z = here
    seen = getattr(miner, "_wall_view", None)
    if not seen or max(abs(a-b) for a, b in zip(here, seen[0])) > 3:
        voxels = _read(miner.client, "get_view", radius=5)["voxels"]
        blocks = {(v["x"], v["y"], v["z"]): v["id"] for v in voxels}
        seen = miner._wall_view = here, blocks
    blocks = seen[1]
    for u, w in ((x+1, z), (x-1, z), (x, z+1), (x, z-1)):
        if any((u, k, w) in miner._route_steps for k in range(y-3, y+4)):
            continue
        if (u, y+1, w) in blocks:
            continue
        # A natural shelf, a one-step drop, or the foot of an incomplete wall.
        if blocks.get((u, y, w)) == COBBLE:
            yield u, y+1, w
        elif (u, y, w) not in blocks:
            if blocks.get((u, y-1, w)) in ROCK:
                yield u, y, w
            elif (u, y-1, w) not in blocks and blocks.get((u, y-2, w)) in ROCK:
                yield u, y-1, w


def _place(miner, here, target):
    client = miner.client
    x, y, z = target

    def block(cell):
        return pearl_shelter._block(client, cell)

    def safe():
        return (home_surface._read_break_setting(client) == "false"
                and _supported_open_cell(here, block)
                and block((x, y-1, z)) in ROCK
                and all(block((x, k, z)) in AIR for k in range(y, here[1]+2))
                and pearl_shelter._safe(client, here)
                and time.monotonic() < miner.deadline)

    with exclusive_combat_action(client, blocking=False, wait_seconds=.35) as owned:
        if not owned:
            return "busy"
        if miner._count(COBBLE) <= 32:
            return "reserve"
        if not safe():
            return "unsafe"
        if not inventory.select_item(client, COBBLE, allow_swap=True) or not safe():
            return "changed"
        _read(client, "place_block", x=x, y=y, z=z, block=COBBLE,
              expected_item=COBBLE, support_face="up")
        return "verified" if block(target) == COBBLE else "unverified"


def fortify(miner, here):
    """No movement, block breaking, or optional work on the return leg."""
    if (not hasattr(miner, "saved_route") or here not in miner.saved_route
            or here[1] > miner.surface_y - 8 or time.monotonic() >= miner.deadline
            or getattr(miner, "_wall_attempts", 0) >= LIMIT):
        return
    target = None
    try:
        for x, bottom, z in _survey(miner, here):
            for y in range(bottom, here[1]+2):
                if getattr(miner, "_wall_attempts", 0) >= LIMIT:
                    return
                target = x, y, z
                miner._wall_attempts = getattr(miner, "_wall_attempts", 0) + 1
                outcome = _place(miner, here, target)
                emit_diagnostic("tunnel_barrier", position=here, target=target, reason=outcome)
                if outcome != "verified":
                    if outcome in ("reserve", "unverified"):
                        miner._wall_attempts = LIMIT
                    return
                miner._wall_view[1][target] = COBBLE
    except INTERRUPTS:
        raise
    except Exception as exc:
        miner._wall_attempts = LIMIT
        emit_diagnostic("tunnel_barrier", position=here, target=target, reason=type(exc).__name__)
