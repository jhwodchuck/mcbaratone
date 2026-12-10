"""Plant a grove around home so charcoal wood regrows where it is looked for.

Live A1 2026-12-10: no tree stood within 43 m of home and none had been
replanted. House building, the farm and charcoal work cut them down, and the
only harvest-and-replant loop (``forestry.run_wood_cycle``) runs for a fleet
wood supplier, which a lone balanced bot never is. The charcoal harvester
replants only with a carried sapling, and iron preparation banks saplings as
clutter, so it never had one. 83 saplings sat in home chests while every iron
trip waited on torches: charcoal needs logs, and the harvester looks for
trunks 10-64 m from home within a few blocks of its height.

This step plants saplings from home storage in a ring 12-36 m from home,
inside that height band, until a dozen trees or saplings stand there. Each
column is observed before planting: natural ground, open sky for the trunk,
no farmland or water beside it, and clear of the farm and the mine entrance.
Most land around a home on a rise lies below the band; on A1's terrain the
ring still held 23 plantable columns.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple

from .charcoal_wood import AIR, BAND_ABOVE, BAND_BELOW, GROUND, _block, _safe, _travel

Cell = Tuple[int, int, int]

KEY = "home_grove"
#: Saplings that grow a single-trunk tree the charcoal harvester recognises.
SAPLINGS = (
    "minecraft:oak_sapling", "minecraft:birch_sapling", "minecraft:spruce_sapling",
    "minecraft:acacia_sapling", "minecraft:cherry_sapling", "minecraft:jungle_sapling",
)
#: The ring keeps the house, its door and yard clear and stays well inside
#: the harvester's 64 m reach.
RING_MIN, RING_MAX = 12.0, 36.0
SPACING = 4
#: Trees or saplings in band within ``NEAR`` of home before planting stops.
#: Older trees farther out do not count: the grove is for wood near home.
TARGET = 12
NEAR = RING_MAX + SPACING
BATCH = 8
#: Columns observed per attempt; rejected ones are skipped for a day.
PROBES = 40
REJECT_SECONDS = 86400.0
RETRY_SECONDS = 3600.0
FULL_RETRY_SECONDS = 6 * 3600.0
#: Open cells a young tree needs above its sapling.
CLEAR_ABOVE = 6
#: Small plants a sapling may replace (broken first, they drop nothing useful).
PLANTS = frozenset("minecraft:" + name for name in (
    "short_grass", "tall_grass", "fern", "large_fern", "leaf_litter", "dead_bush", "snow",
    "dandelion", "poppy", "cornflower", "oxeye_daisy", "azure_bluet", "wildflowers",
))
KEEP_CLEAR = frozenset({"minecraft:farmland", "minecraft:water"})
#: Horizontal distance kept from base features (farm plots, food source,
#: bed) and from the mine entrance and the start of its route.
BASE_CLEARANCE = 6.0
MINE_CLEARANCE = 4.0


def _in_band(y: int, anchor) -> bool:
    return anchor[1] - BAND_BELOW <= y <= anchor[1] + BAND_ABOVE


def standing_wood(found_logs: Iterable[dict], found_saplings: Iterable[dict], anchor) -> int:
    """Trunks (3+ stacked logs on one column) and saplings in band near home."""
    columns: dict = {}
    for row in found_logs:
        try:
            columns.setdefault((int(row["x"]), int(row["z"])), []).append(int(row["y"]))
        except (KeyError, TypeError, ValueError):
            continue
    count = 0
    for (x, z), ys in columns.items():
        if (len(ys) >= 3 and 10 < math.hypot(x - anchor[0], z - anchor[2]) <= NEAR
                and _in_band(min(ys), anchor)):
            count += 1
    for row in found_saplings:
        try:
            x, y, z = int(row["x"]), int(row["y"]), int(row["z"])
        except (KeyError, TypeError, ValueError):
            continue
        if 10 < math.hypot(x - anchor[0], z - anchor[2]) <= NEAR and _in_band(y, anchor):
            count += 1
    return count


def ring_columns(anchor) -> List[Tuple[int, int]]:
    """Grid columns in the planting ring, nearest first."""
    ax, _ay, az = anchor
    reach = int(RING_MAX)
    columns = []
    for dx in range(-reach, reach + 1, SPACING):
        for dz in range(-reach, reach + 1, SPACING):
            distance = math.hypot(dx, dz)
            if RING_MIN <= distance <= RING_MAX:
                columns.append((distance, ax + dx, az + dz))
    return [(x, z) for _distance, x, z in sorted(columns)]


def planting_cell(block: Callable[[Cell], str], x: int, z: int, anchor) -> Optional[Cell]:
    """The sapling cell on column ``(x, z)``, or None.

    Scans down through the height band for the first solid block. It must be
    natural ground with an open column above and no farmland or water beside.
    """
    top = anchor[1] + BAND_ABOVE
    if block((x, top, z)) not in AIR | PLANTS:
        return None  # a hillside or a building: the trunk would sit above the band
    ground = None
    for y in range(top - 1, anchor[1] - BAND_BELOW - 2, -1):
        seen = block((x, y, z))
        if seen not in AIR | PLANTS:
            ground = (y, seen)
            break
    if ground is None or ground[1] not in GROUND:
        return None
    plant = (x, ground[0] + 1, z)
    # Cells up to ``top`` were read on the way down; only those above need a look.
    if any(block((x, y, z)) not in AIR for y in range(max(plant[1] + 1, top + 1), plant[1] + CLEAR_ABOVE)):
        return None
    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        if block((x + dx, ground[0], z + dz)) in KEEP_CLEAR:
            return None
    return plant


def _cells(values: Iterable[Any]) -> List[Cell]:
    cells = []
    for value in values:
        if isinstance(value, (list, tuple)) and len(value) == 3:
            try:
                cells.append(tuple(int(v) for v in value))
            except (TypeError, ValueError):
                continue
    return cells


def keep_clear(state: Any) -> List[Tuple[Cell, float]]:
    """Base features and the mine's mouth, each with the distance kept from it."""
    from .base_lighting import base_points

    custom = getattr(state, "custom_data", {}) or {}
    record = custom.get("iron_stockpile", {}) if isinstance(custom, dict) else {}
    mine = []
    if isinstance(record, dict):
        mine = _cells([record.get("entrance")] + list(record.get("spine") or [])[:6])
    return ([(cell, BASE_CLEARANCE) for cell in _cells(base_points(state))]
            + [(cell, MINE_CLEARANCE) for cell in mine])


def choose_cells(block: Callable[[Cell], str], anchor, avoid: Sequence[Tuple[Cell, float]],
                 rejected: dict, wanted: int, now: float) -> List[Cell]:
    """Up to ``wanted`` planting cells from at most ``PROBES`` observed columns.

    Returned in walking order around home, so one pass circles the ring once.
    """
    chosen: List[Cell] = []
    probed = 0
    for x, z in ring_columns(anchor):
        if len(chosen) >= wanted or probed >= PROBES:
            break
        key = f"{x},{z}"
        if rejected.get(key, 0) > now:
            continue
        if any(math.hypot(x - cell[0], z - cell[2]) < radius for cell, radius in avoid):
            continue
        probed += 1
        cell = planting_cell(block, x, z, anchor)
        if cell is None:
            rejected[key] = now + REJECT_SECONDS
        else:
            chosen.append(cell)
    return sorted(chosen, key=lambda c: math.atan2(c[2] - anchor[2], c[0] - anchor[0]))


def _carried(client: Any) -> List[str]:
    from ..common.inventory import count_item

    return [item for item in SAPLINGS for _ in range(count_item(client, item))]


def fetch_saplings(client: Any, state: Any, anchor, wanted: int,
                   kinds: Sequence[str] = SAPLINGS) -> None:
    """Withdraw saplings from home storage until ``wanted`` are carried, ``kinds`` in order."""
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.inventory import count_item

    for item in kinds:
        short = wanted - len(_carried(client))
        if short <= 0:
            return
        withdraw_from_home_containers(
            client, state, item, count_item(client, item) + short,
            origin=anchor, radius=32.0, max_vertical=8.0, recovery=True,
        )


def plant_home_grove(client: Any, state: Any, anchor, *, now: Optional[float] = None) -> int:
    """Plant up to ``BATCH`` saplings around home; return how many were verified."""
    from ..common.harness_ops import place_block_exact
    from ..common.resources import LOG_TO_PLANKS
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    if anchor is None or getattr(client, "_protected_home_anchor", None) is None:
        return 0
    anchor = tuple(int(v) for v in client._protected_home_anchor)  # home, not a zone centre
    current = time.time() if now is None else float(now)
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        return 0
    record = custom.setdefault(KEY, {})
    if float(record.get("next_attempt", 0) or 0) > current:
        return 0
    record["next_attempt"] = current + RETRY_SECONDS
    rejected = record.setdefault("rejected_until", {})
    for key in [k for k, until in rejected.items() if until <= current]:
        rejected.pop(key)
    planted = 0
    moved = False
    try:
        if not _safe(client, anchor):
            return 0
        radius = int(NEAR) + 8  # centred on the player, who may stand a little off home
        logs = client.transport.dispatch(
            "find_blocks", {"blocks": list(LOG_TO_PLANKS), "radius": radius, "limit": 1000})
        saplings = client.transport.dispatch(
            "find_blocks", {"blocks": list(SAPLINGS), "radius": radius, "limit": 200})
        standing = standing_wood(logs.get("found", []), saplings.get("found", []), anchor)
        record["standing"] = standing
        if standing >= TARGET:
            record["next_attempt"] = current + FULL_RETRY_SECONDS
            return 0
        cells = choose_cells(lambda cell: _block(client, cell), anchor, keep_clear(state),
                             rejected, min(BATCH, TARGET - standing), current)
        if not cells:
            print(f"HOME GROVE: no plantable ground {RING_MIN:.0f}-{RING_MAX:.0f} m from home "
                  f"({standing} tree(s) standing)")
            return 0
        if len(_carried(client)) < len(cells):
            moved = True  # storage visits walk inside the house
            fetch_saplings(client, state, anchor, len(cells))
        carried = _carried(client)
        if not carried:
            print("HOME GROVE: no saplings carried or stored near home")
            return 0
        for item, cell in zip(carried, cells):
            if not _safe(client, anchor):
                break
            moved = True
            # Walk there on supervised navigation, as the harvester's replant
            # does; the placement helper's own move is a short unsupervised step.
            if not _travel(client, *cell):
                continue
            current_block = _block(client, cell)
            if current_block not in AIR | PLANTS:
                continue
            if place_block_exact(client, *cell, item, allow_break=current_block in PLANTS) \
                    and _block(client, cell) == item:
                planted += 1
        record["planted"] = int(record.get("planted", 0) or 0) + planted
        print(f"HOME GROVE: planted {planted} of {len(cells)} sapling(s); "
              f"{standing + planted} tree(s) or sapling(s) near home")
        return planted
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"HOME GROVE: planting stopped ({exc})")
        return planted
    finally:
        if moved:
            try:
                if not client.transport.dispatch("get_state", {}).get("is_dead", True):
                    _travel(client, *anchor)
            except Exception as exc:
                print(f"HOME GROVE: return could not be verified ({exc})")


__all__ = [
    "BATCH", "NEAR", "RING_MAX", "RING_MIN", "SAPLINGS", "TARGET",
    "choose_cells", "fetch_saplings", "keep_clear", "plant_home_grove", "planting_cell",
    "ring_columns",
    "standing_wood",
]
