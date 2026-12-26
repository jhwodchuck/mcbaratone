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


def open_local_table(client, found_tables, *, maximum_distance=12.0) -> bool:
    """Open the nearest local table that opens, trying a few in turn."""
    from . import harness_ops

    for table in local_crafting_tables(client, found_tables, maximum_distance=maximum_distance)[:MAX_TABLES_TRIED]:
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


_TABLE = "minecraft:crafting_table"
_AIR = {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}


def _table_state(client):
    from .crafting_grid import response_data

    state = response_data(client.transport.dispatch("get_state", {}))
    position = state.get("block_position", state.get("position"))
    if not isinstance(position, dict) or state.get("is_dead") is True:
        return None
    try:
        point = tuple(float(position[axis]) for axis in ("x", "y", "z"))
    except (TypeError, ValueError, KeyError):
        return None
    return point if all(math.isfinite(axis) for axis in point) else None


def _interact_with_table(client, target):
    from ..core.exceptions import BridgeResponseTimeout
    from .automation_utils import _block_at
    from .crafting_grid import open_player_grid, read_menu

    if not open_player_grid(client) or _block_at(client, *target) != _TABLE:
        return False
    payload = dict(zip(("x", "y", "z"), target))
    try:
        client.transport.dispatch("interact_block", {**payload, "expected_block": _TABLE})
    except BridgeResponseTimeout:
        raise
    except Exception:
        return False
    for _ in range(15):
        if read_menu(client, player=False) is not None:
            return True
        time.sleep(0.1)
    return False


def _open_table_at(client, target, point):
    from .automation_utils import _block_at, has_placement_support
    from .navigation import goto

    if _block_at(client, *target) != _TABLE:
        return False
    if math.dist(point, target) <= 4.5 and abs(point[1] - target[1]) <= 2:
        if _interact_with_table(client, target):
            return True

    x, y, z = target
    neighbors = sorted(
        ((x + dx, y + dy, z + dz) for dx, dz in ((1, 0), (0, 1), (-1, 0), (0, -1))
         for dy in (0, -1, 1)),
        key=lambda stand: math.dist(point, stand),
    )
    attempts = 0
    for stand in neighbors:
        sx, sy, sz = stand
        if (
            math.dist(point, stand) < 0.6
            or _block_at(client, *stand) not in _AIR
            or _block_at(client, sx, sy + 1, sz) not in _AIR
            or not has_placement_support(client, [stand])
        ):
            continue
        attempts += 1
        if goto(client, *stand, timeout=8, tolerance=0.6, check_interval=0.5):
            if _interact_with_table(client, target):
                return True
        if attempts >= 2:
            break
    return False


def reuse_table(client, *, retry_unknown=False):
    """True for open, False for blocked/unknown, None only for verified absence."""
    from .crafting_grid import response_data
    from .workstation_ledger import _snapshot, home_center

    home = home_center(client)
    if home is False:
        return False
    query = {"blocks": [_TABLE], "radius": 8, "limit": 16}
    if home:
        query.update(center=dict(zip("xyz", home)), radius=32, limit=128)
    raw = client.transport.dispatch("find_blocks", query)
    scan = response_data(raw)
    if any(isinstance(data, dict) and (data.get("success") is False
           or data.get("snapshot_valid") is False or data.get("status") in ("error", "failed", "failure"))
           for data in (raw, scan)):
        return False
    found = scan.get("found")
    if not isinstance(found, list):
        if retry_unknown:
            from .harness_ops import ensure_crafting_table_open
            return ensure_crafting_table_open(client)
        return False
    if home:
        if scan.get("dimension", "minecraft:overworld") != "minecraft:overworld":
            return False
        if any(not isinstance(row, dict) or type(row.get("y")) is not int for row in found):
            return False
        found = [row for row in found if abs(row["y"] - home[1]) <= 8]
    if found:
        return open_local_table(client, found, maximum_distance=40 if home else 12)
    if (scan.get("complete") is not True or len(scan["found"]) >= query["limit"]
            or type(scan.get("count")) is not int or scan["count"] != len(scan["found"])):
        return False
    # Only a complete scan of this exact site can authorize a new table.
    dimension, pos = _snapshot(client)
    if (not pos or not dimension or dimension != scan.get("dimension")
            or (home and dimension != "minecraft:overworld")):
        return False
    expected = dict(zip("xyz", home or map(math.floor, pos)))
    center = scan.get("center")
    if center != expected or any(type(n) is not int for n in center.values()):
        return False
    return None


def ensure_table_open(client, table_pos=None):
    """Verify a local table, or place a carried table on nearby supported air."""
    from .automation_utils import _block_at
    from .workstation_ledger import AIR, home_center, place_temporary, usable_floor
    from .crafting_grid import read_menu
    from .inventory import count_item

    if table_pos is None and read_menu(client, player=False) is not None:
        return True
    point = _table_state(client)
    if point is None:
        return False

    if isinstance(table_pos, dict):
        table_pos = tuple(table_pos.get(axis, int(value)) for axis, value in zip(("x", "y", "z"), point))
    if table_pos is not None:
        return _open_table_at(client, tuple(int(axis) for axis in table_pos), point)

    reused = reuse_table(client)
    if reused is not None:
        return reused
    if count_item(client, _TABLE) < 1:
        return False
    point = _table_state(client)
    if point is None:
        return False
    home = home_center(client)
    if home is False:
        return False
    px, py, pz = map(math.floor, point)
    offsets = sorted(
        ((dx, dz) for dx in range(-3, 4) for dz in range(-3, 4)
         if 0 < dx * dx + dz * dz <= 9),
        key=lambda offset: offset[0] ** 2 + offset[1] ** 2,
    )
    for dx, dz in offsets:
        for y in (py, py + 1, py - 1):
            target = (px + dx, y, pz + dz)
            if home and (abs(y - home[1]) > 8 or math.hypot(target[0] - home[0], target[2] - home[2]) > 32):
                continue
            if (
                _block_at(client, *target) in AIR
                and usable_floor(client, target)
            ):
                # Reconcile one attempted placement before the caller can retry.
                return place_temporary(client, target) and _open_table_at(client, target, point)
    return False
