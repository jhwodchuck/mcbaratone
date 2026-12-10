"""Re-clad the starter house in stone once the base has stone to spare.

The starter house is a cobblestone floor under plank walls and a plank roof,
built early from whatever wood was at hand. Nothing ever upgraded it: stone
construction exists only in CITY_BUILD, the last phase. Planks burn and have
half the blast resistance of stone, while the base hauls stone it has no use
for. Live A1 2026-12-10: about 260 stone blocks carried and 790 banked at home
(cobblestone, andesite, diorite, granite) beside a plank house.

The house stays where it is: the footprint, the door, the bed and the chests
along the walls are untouched. Each pass swaps up to ``BATCH`` plank blocks of
the walls and roof for stone, one verified block at a time. Decorative stone
goes first because nothing else uses it; cobblestone is spent only above the
iron trip's reserve. ``base._matches_house_role`` accepts stone in the walls
and roof, so house repair never swaps planks back in.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple

#: Placed in this order: the decorative stones have no other use.
RECLAD_MATERIALS = (
    "minecraft:andesite", "minecraft:diorite", "minecraft:granite",
    "minecraft:cobbled_deepslate", "minecraft:cobblestone",
)
#: Carried stone never spent: the iron-trip prep keeps 64 cobblestone.
RESERVE = {"minecraft:cobblestone": 64}
#: Plank blocks in the walls (70) and roof (49) of the 7x7 starter house.
SHELL_BLOCKS = 119
#: Stone on hand and banked at home, per plank block still to replace,
#: before a pass starts: the upgrade must not eat the last of the stone.
STOCK_PER_BLOCK = 2
BATCH = 12
#: Only work near the house, so a pass never pulls the bot home from afar.
NEAR_HOUSE = 64.0
DONE_RECHECK_SECONDS = 6 * 3600.0
FAIL_RETRY_SECONDS = 3600.0
SCORE = 100  # below house repair (110): a sound house first
KEY = "stone_house"


def _count(counts: Mapping[str, Any], item: str) -> int:
    value = counts.get(item, 0) if isinstance(counts, Mapping) else 0
    return max(0, value) if type(value) is int else 0


def spare_stone(counts: Mapping[str, Any]) -> Dict[str, int]:
    """Carried stone the re-clad may place, by material, in placing order."""
    spare = {item: _count(counts, item) - RESERVE.get(item, 0) for item in RECLAD_MATERIALS}
    return {item: n for item, n in spare.items() if n > 0}


def _record(state: Any) -> dict:
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        return {}
    record = custom.get(KEY)
    if not isinstance(record, dict):
        record = custom[KEY] = {}
    return record


def _number(record: Mapping[str, Any], key: str, default: float = 0.0) -> float:
    try:
        return float(record.get(key, default) or default)
    except (TypeError, ValueError):
        return default


def home_stone(state: Any, anchor) -> int:
    """Stone the catalog last saw in home containers (0 without a run directory)."""
    from ..common.storage_catalog import catalog_for
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    if anchor is None or not getattr(state, "checkpoint_dir", None):
        return 0
    try:
        catalog = catalog_for(None, state)
        rows = [row for item in RECLAD_MATERIALS for row in catalog.find_item(item)]
    except Exception:
        return 0  # the catalog is a hint; no hint, no upgrade
    total = 0
    for row in rows:
        try:
            x, y, z = int(row["x"]), int(row["y"]), int(row["z"])
            count = int(row.get("count") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if ("overworld" in str(row.get("dimension", "")) and abs(y - anchor[1]) <= HOME_VERTICAL
                and math.hypot(x - anchor[0], z - anchor[2]) <= HOME_RADIUS):
            total += count
    return total


def reclad_wanted(state: Any, *, now: Optional[float] = None) -> bool:
    """Whether the record allows a pass: not backed off, not recently finished."""
    record = _record(state)
    current = time.time() if now is None else float(now)
    if _number(record, "next_attempt") > current:
        return False
    return not (record.get("done") and current - _number(record, "checked_at") < DONE_RECHECK_SECONDS)


def work_window(signals: Any, origin) -> bool:
    """Overworld daylight within ``NEAR_HOUSE`` of the house: building time."""
    try:
        position = signals.position
        near = math.hypot(position[0] - origin[0], position[2] - origin[2]) <= NEAR_HOUSE
        daylight = int(signals.world_time) % 24000 < 11000
    except (AttributeError, IndexError, TypeError, ValueError):
        return False
    return near and daylight and "overworld" in str(getattr(signals, "dimension", ""))


def reclad_due(state: Any, signals: Any, origin, *, now: Optional[float] = None) -> bool:
    """Offer a pass: overworld daylight near the house, with stone to spare."""
    from ..common.food_supply import _base_anchor

    if origin is None or not reclad_wanted(state, now=now) or not work_window(signals, origin):
        return False
    left = int(_number(_record(state), "planks_left", SHELL_BLOCKS))
    carried = sum(spare_stone(getattr(signals, "inventory", {}) or {}).values())
    wanted = STOCK_PER_BLOCK * max(1, left)
    return carried >= wanted or carried + home_stone(state, _base_anchor(state)) >= wanted


def shell_targets(x: int, y: int, z: int) -> List[Tuple[int, int, int]]:
    """Walls bottom course first, then the roof: each block rests on stone."""
    from ..common.base import _good_house_plan

    return [(tx, ty, tz) for tx, ty, tz, role in _good_house_plan(x, y, z) if role != "floor"]


def plank_blocks(client: Any, origin) -> List[Tuple[int, int, int]]:
    """Shell and roof cells that still hold planks, in placing order."""
    from ..common.base import _ALL_PLANKS, _house_block_id

    return [cell for cell in shell_targets(*origin) if _house_block_id(client, *cell) in _ALL_PLANKS]


def fetch_stone(client: Any, state: Any, wanted: int) -> None:
    """Withdraw decorative stone (then cobblestone) from home storage."""
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.inventory import get_inventory
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    anchor = _base_anchor(state)
    if anchor is None:
        return
    for item in RECLAD_MATERIALS:
        counts = get_inventory(client)
        short = wanted - sum(spare_stone(counts).values())
        if short <= 0:
            return
        withdraw_from_home_containers(
            client, state, item, _count(counts, item) + short,
            origin=anchor, radius=HOME_RADIUS, max_vertical=HOME_VERTICAL, recovery=True,
        )


def _swap(client: Any, cell, material: str) -> Tuple[bool, bool]:
    """Replace one plank block with ``material``: ``(stone_placed, hole_left)``."""
    from ..common import base, harness_ops
    from ..common.house_clearing import STONE_SHELL_BLOCKS, break_house_block

    here = client.transport.dispatch("get_state", {})
    try:
        position = here.get("position", {})
        distance = math.dist((float(position["x"]), float(position["y"]), float(position["z"])),
                             tuple(axis + 0.5 for axis in cell))
    except (AttributeError, KeyError, TypeError, ValueError):
        distance = math.inf
    if distance > 4.0 and not harness_ops.move_near(client, *cell, timeout=20.0):
        return False, False  # nothing broken yet
    if not break_house_block(client, *cell):
        return False, False
    if base.robust_place(client, *cell, material) and base._house_block_id(client, *cell) in STONE_SHELL_BLOCKS:
        return True, False
    plank = base.first_available_item(client, base._ALL_PLANKS)  # the one just broken
    patched = plank is not None and base.robust_place(client, *cell, plank)
    return False, not patched


def run_stone_reclad(client: Any, state: Any, origin, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """Swap one batch of plank shell blocks for stone; the scheduler's result contract.

    ``before``/``after`` count the walls and roof already in stone. A batch
    stops at the first failure so it never opens a second hole.
    """
    from ..common.build_safety import has_build_survival_margin
    from ..common.inventory import get_inventory
    from ..common.navigation import goto
    from .house_upkeep import _house_origin

    record = _record(state)
    current = time.time() if now is None else float(now)
    x, y, z = origin
    if not goto(client, x + 3, y + 1, z - 2, timeout=60, tolerance=4.0):
        record["next_attempt"] = current + FAIL_RETRY_SECONDS
        return False, "could not reach the starter house to re-clad it", 0, 0
    planks = plank_blocks(client, origin)
    before = SHELL_BLOCKS - len(planks)
    record.update(planks_left=len(planks), checked_at=current)
    if not planks:
        record["done"] = True
        return False, "starter house walls and roof are already stone", before, before
    record["done"] = False
    fetch_stone(client, state, min(BATCH, len(planks)))
    placed, hole, reason = 0, False, ""
    client.transport.dispatch("chat", {"message": "#set allowBreak false"})
    try:
        for cell in planks[:BATCH]:
            material = next(iter(spare_stone(get_inventory(client))), None)
            if material is None:
                reason = "out of spare stone"
                break
            if not has_build_survival_margin(client):
                reason = "health or hunger fell below the construction margin"
                break
            ok, hole = _swap(client, cell, material)
            if not ok:
                reason = f"could not swap {cell} for {material.split(':')[-1]}"
                break
            placed += 1
    finally:
        client.transport.dispatch("cancel", {})
        client.transport.dispatch("chat", {"message": "#set allowBreak true"})
    if hole and _house_origin(state) is not None:
        # A wall left open: let house repair re-survey on its next pass.
        state.custom_data.get("structures", {}).get("starter_house", {}).pop("repaired", None)
    record["planks_left"] = len(planks) - placed
    record["replaced"] = int(_number(record, "replaced")) + placed
    if placed == 0:
        record["next_attempt"] = current + FAIL_RETRY_SECONDS
    detail = f"re-clad {placed} block(s) in stone; {len(planks) - placed} plank block(s) left"
    if reason:
        detail += f" ({reason}{'; a hole is left for house repair' if hole else ''})"
    print(f"STONE HOUSE: {detail}")
    return placed > 0, detail, before, before + placed


__all__ = [
    "RECLAD_MATERIALS", "RESERVE", "SHELL_BLOCKS", "fetch_stone", "home_stone", "plank_blocks",
    "reclad_due", "reclad_wanted", "run_stone_reclad", "spare_stone", "work_window",
]
