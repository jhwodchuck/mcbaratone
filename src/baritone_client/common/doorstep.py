"""Put back the block outside the saved house's front door.

Live A1 2026-12-30: an explosion took the doorstep. The bot stood in the
one-block hole and jumped at its own closed door until each walk timed out:
nine minutes in one stretch, with its chest, its table and its bread behind
that door. House repair looks only at the house, and the door code will not
open a door from a stand with no floor.
"""

from __future__ import annotations

import math
import time
from typing import Any, Optional, Tuple

from .home_surface import protect_home_route
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

Cell = Tuple[int, int, int]

MATERIALS = tuple("minecraft:" + name for name in (
    "cobblestone", "cobbled_deepslate", "polished_andesite", "stone",
    "andesite", "diorite", "granite", "dirt",
))
_AIR = frozenset({"minecraft:air", "minecraft:cave_air"})
#: Wait after a pass that did not end with a step, so no caller loops on it.
RETRY_SECONDS = 300.0
_RETRY = "_doorstep_retry"


def _cell(client: Any, cell: Cell) -> str:
    from .farming import _block_data

    data = _block_data(client, *cell)
    return "" if data.get("loaded") is False else str(data.get("id", ""))


def _stands(step: Cell):
    """Cells near the hole, level with the door first, then one lower.

    The lower ones are two blocks off only: right beside the hole at that
    height the body can overlap the new block, which Minecraft refuses.
    """
    x, y, z = step
    for level, away in ((y + 1, 1), (y + 1, 2), (y, 2)):
        for dx, dz in ((0, -away), (-away, 0), (away, 0)):
            yield (x + dx, level, z + dz)


@protect_home_route(surface_work=True, safe_movement=True)
def _place(client: Any, x: int, y: int, z: int, item: str) -> bool:
    from . import harness_ops
    from .house_door_travel import _safe_door_stand, _state
    from .navigation import goto
    from .survival_farm import _hostile_close

    step = (x, y, z)
    tried = 0
    for stand in _stands(step):
        if not _safe_door_stand(client, stand):
            continue
        if tried == 2:
            break
        tried += 1
        fresh = _state(client)
        if fresh is None:
            return False
        if tuple(math.floor(v) for v in fresh[1]) != stand:
            goto(client, *stand, timeout=30, tolerance=0.5, radius=0)
            fresh = _state(client)
            if fresh is None:
                return False
            if tuple(math.floor(v) for v in fresh[1]) != stand:
                continue
        # The offhand helper also refuses for low food or any bat nearby, and a
        # bot locked out of its own bread must not wait for either to pass.
        for offhand in (True, False):
            fresh = _state(client)
            if (fresh is None or tuple(math.floor(v) for v in fresh[1]) != stand
                    or _hostile_close(client, fresh[0]) or _cell(client, step) not in _AIR):
                break
            harness_ops.place_block_exact(client, *step, item, allow_break=False, offhand=offhand)
        return _cell(client, step) == item
    return False


def mend_doorstep(client: Any, origin: Optional[Cell]) -> bool:
    """Fill a missing doorstep from outside. True only when a block was placed.

    Only positively observed air is filled, so an unloaded chunk or a step of
    any other block is left alone. From inside, the hole does no harm yet.
    """
    from .house_door_travel import _in_house, _state
    from .inventory import count_item

    if origin is None:
        return False
    ox, oy, oz = origin
    step = (ox + 3, oy, oz - 1)
    try:
        if _cell(client, step) not in _AIR or time.monotonic() < getattr(client, _RETRY, 0.0):
            return False
        fresh = _state(client)
        if fresh is None or _in_house(fresh[1], origin) or math.dist(fresh[1], step) > 32:
            return False
        item = next((name for name in MATERIALS if count_item(client, name) > 0), None)
        if item is None:
            return False
        client._doorstep_retry = time.monotonic() + RETRY_SECONDS
        placed = _place(client, *step, item) is True
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"DOORSTEP: repair deferred ({exc})")
        return False
    if placed:
        client._doorstep_retry = 0.0
    print(f"DOORSTEP: {'replaced' if placed else 'could not replace'} the block at {step}")
    return placed


__all__ = ["MATERIALS", "mend_doorstep"]
