"""Select local crafting workstations using full observed XYZ distance."""

import math
import time

#: Tables tried in one craft before giving up. Each failed open costs about
#: half a minute of approach and retries.
MAX_TABLES_TRIED = 3
#: A table that would not open is tried after the others for this long.
BLOCKED_TABLE_SECONDS = 1800.0


def remember_blocked_table(client, table) -> None:
    """Try ``table`` after every other local table for a while.

    Live A1 2026-12-13: the nearest table in the house stood where no ray
    could reach its face, so every iron-pickaxe craft opened that one, failed
    and gave up, though two tables a few blocks away opened fine.
    """
    blocked = getattr(client, "_blocked_crafting_tables", None)
    if not isinstance(blocked, dict):
        blocked = {}
        client._blocked_crafting_tables = blocked
    blocked[tuple(table)] = time.monotonic() + BLOCKED_TABLE_SECONDS


def local_crafting_tables(client, found_tables, *, maximum_distance: float = 12.0):
    """Every local table, nearest first, with recently blocked ones last."""
    blocked = getattr(client, "_blocked_crafting_tables", None)
    blocked = blocked if isinstance(blocked, dict) else {}
    now = time.monotonic()
    tables = _local_tables(client, found_tables, maximum_distance)
    return [table for _distance, table in sorted(
        tables, key=lambda entry: (float(blocked.get(entry[1], 0)) > now, entry[0]))]


def open_local_table(client, found_tables) -> bool:
    """Open the nearest local table that opens, trying a few in turn."""
    from . import harness_ops

    for table in local_crafting_tables(client, found_tables)[:MAX_TABLES_TRIED]:
        if harness_ops.ensure_crafting_table_open(client, table_pos=table):
            return True
        print(f"  [Craft Debug] crafting table at {table} would not open; trying another")
        remember_blocked_table(client, table)
        client.transport.dispatch("close_screen", {})
    return False


def nearest_local_crafting_table(
    client,
    found_tables,
    *,
    maximum_distance: float = 12.0,
):
    """Reject loaded tables that require a survival-expensive commute."""
    tables = _local_tables(client, found_tables, maximum_distance)
    return min(tables)[1] if tables else None


def _local_tables(client, found_tables, maximum_distance):
    try:
        state = client.transport.dispatch("get_state", {})
        position = state.get("block_position", state.get("position", {}))
        coordinates = [position[axis] for axis in ("x", "y", "z")]
        if any(isinstance(value, bool) for value in coordinates):
            return []
        px = float(position["x"])
        py = float(position["y"])
        pz = float(position["z"])
        if not all(math.isfinite(value) for value in (px, py, pz)):
            return []
    except (KeyError, TypeError, ValueError):
        return []

    candidates = []
    for table in found_tables:
        try:
            x = int(table["x"])
            y = int(table["y"])
            z = int(table["z"])
        except (KeyError, TypeError, ValueError):
            continue
        distance = ((x - px) ** 2 + (y - py) ** 2 + (z - pz) ** 2) ** 0.5
        if distance <= float(maximum_distance):
            candidates.append((distance, (x, y, z)))
    return candidates
