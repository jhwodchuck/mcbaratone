"""Fetch the cane machine's one starter stalk from wild cane near home.

The cane machine's last step plants one sugar cane, and nothing else in the
controller gathers cane, so a home with no cane in storage stopped at that
step forever ("missing machine materials", supplier ``external_supply``).
This takes one stalk from a natural patch close to home. It prefers an upper
stalk so the patch keeps its root and grows back, and it never touches the
machine's own column. One bounded attempt per call, verified by the carried
count rising, with no speculative retries.
"""

from __future__ import annotations

import math
import time
from typing import Any, Iterable, List, Optional, Sequence, Tuple

from ..common.combat import scan_for_threats
from ..common.home_surface import protect_home_route
from ..common.inventory import count_item, free_inventory_slots
from ..common.navigation import goto
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..observability import emit_diagnostic

CANE = "minecraft:sugar_cane"
AIR = {"minecraft:air", "minecraft:cave_air"}
#: Horizontal reach from home, and how far above or below it a patch may be.
RADIUS = 48
VERTICAL = 6
#: Stalks to try per call. Each costs a short walk and one break.
MAX_TRIES = 2

Cell = Tuple[int, int, int]


def _cells(found: Iterable[Any]) -> List[Cell]:
    cells = []
    for row in found:
        try:
            cells.append((int(row["x"]), int(row["y"]), int(row["z"])))
        except (KeyError, TypeError, ValueError):
            continue
    return cells


def candidates(found: Iterable[Any], anchor: Sequence[float], here: Sequence[float],
               keep_out: Iterable[Tuple[int, int, int, int]] = ()) -> List[Tuple[Cell, Cell]]:
    """(stalk to break, root below it) pairs, upper stalks first, nearest first.

    ``keep_out`` holds (x0, z0, x1, z1) rectangles whose cane is not wild,
    such as the cane machine's own column.
    """
    cells = set(_cells(found))
    boxes = list(keep_out)
    picks = []
    for x, y, z in cells:
        if (math.hypot(x - anchor[0], z - anchor[2]) > RADIUS or abs(y - anchor[1]) > VERTICAL
                or any(x0 <= x <= x1 and z0 <= z <= z1 for x0, z0, x1, z1 in boxes)):
            continue
        root = y
        while (x, root - 1, z) in cells:
            root -= 1
        upper = root != y
        picks.append((not upper, math.hypot(x - here[0], z - here[2]), -y, (x, y, z), (x, root, z)))
    picks.sort()
    return [(cell, root) for *_, cell, root in picks]


@protect_home_route(surface_work=True, safe_movement=True)
def _walk(client: Any, x: int, y: int, z: int, tolerance: float) -> bool:
    return goto(client, x, y, z, timeout=40, check_interval=0.5, tolerance=tolerance)


def _block(client: Any, cell: Cell) -> str:
    reply = client.transport.dispatch("get_block", dict(zip("xyz", cell)))
    return str((reply or {}).get("id", ""))


def _here(client: Any) -> Optional[Tuple[float, float, float]]:
    state = client.transport.dispatch("get_state", {}) or {}
    position = state.get("block_position") or state.get("position") or {}
    try:
        if state.get("dimension") != "minecraft:overworld" or state.get("is_dead") is True:
            return None
        if float(state.get("health", 0)) < 12:
            return None
        return float(position["x"]), float(position["y"]), float(position["z"])
    except (KeyError, TypeError, ValueError):
        return None


def _take(client: Any, cell: Cell, root: Cell, before: int) -> bool:
    if not _walk(client, *cell, tolerance=2.5):
        return False
    if _block(client, cell) != CANE or scan_for_threats(client, radius=12):
        return False
    client.transport.dispatch("break_block", dict(zip("xyz", cell)))
    deadline = time.monotonic() + 8.0
    while _block(client, cell) == CANE:
        if time.monotonic() > deadline:
            client.transport.dispatch("cancel", {})
            return False
        time.sleep(0.2)
    # The drop falls onto the root column. Standing in it picks it up.
    _walk(client, *root, tolerance=0.8)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if count_item(client, CANE) > before:
            return True
        time.sleep(0.25)
    return count_item(client, CANE) > before


def fetch(client: Any, anchor: Sequence[int],
          keep_out: Iterable[Tuple[int, int, int, int]] = ()) -> Tuple[bool, str]:
    """Carry one more sugar cane than before. Return (gained, reason)."""
    before = count_item(client, CANE)
    reason = "no wild cane near home"
    try:
        here = _here(client)
        if here is None:
            reason = "unsafe or unknown player state"
        elif not free_inventory_slots(client) and not before:
            reason = "no pack space for cane"
        elif scan_for_threats(client, radius=12):
            reason = "hostile nearby"
        else:
            found = (client.transport.dispatch(
                "find_blocks", {"blocks": [CANE], "radius": RADIUS + 24, "limit": 4096}) or {}).get("found", [])
            picks = candidates(found, anchor, here, keep_out)[:MAX_TRIES]
            for cell, root in picks:
                if _take(client, cell, root, before):
                    emit_diagnostic("starter_cane", outcome="gathered", cell=cell)
                    return True, "gathered starter cane"
                reason = f"could not take cane at {cell}"
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:  # noqa: BLE001 - one bounded attempt; the caller retries later
        reason = f"{type(exc).__name__}: {exc}"[:100]
    emit_diagnostic("starter_cane", outcome="blocked", reason=reason)
    return False, reason


__all__ = ["CANE", "RADIUS", "candidates", "fetch"]
