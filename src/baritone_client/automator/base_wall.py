"""Wall the base in, so mobs from the dark outside cannot walk up to it.

Torches stop monsters spawning inside the base, but nothing stopped the ones
that spawn in the dark just outside from walking in. Live A1 2026-12-12: the
base was lit, yet creepers, zombies and skeletons met it every night between
the house and its mine, while home storage held thousands of cobblestone.

The wall is a ring one block outside the lit zone. It follows the ground and
stands two blocks high, which no zombie, skeleton or creeper can climb. It
has a door in the north wall and one in the south wall, facing north/south
as the house door does. Logs, leaves and natural rock already in the ring
count as wall. Water, lava, unloaded chunks and cliffs are skipped and
reported as gaps, never guessed at.

A pass places a bounded batch of blocks, by day only, and re-checks the ring
later so holes get mended. Baritone is told to avoid breaking the wall
material, so routes use the doors rather than tunnel through.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .base_lighting import _AIRLIKE, base_points, lighting_zone

KEY = "base_wall"
HEIGHT = 2
#: Wall material, first choice first. Cobbled deepslate never generates on
#: its own, so avoiding it in Baritone protects only what was built.
MATERIALS = ("minecraft:cobbled_deepslate", "minecraft:cobblestone")
#: Baritone's own default break-avoid list, plus the wall.
AVOID_BREAKING = ("minecraft:crafting_table", "minecraft:furnace", "minecraft:chest",
                  "minecraft:trapped_chest", *MATERIALS)
DOORS = ("minecraft:oak_door", "minecraft:spruce_door", "minecraft:birch_door",
         "minecraft:jungle_door", "minecraft:acacia_door", "minecraft:dark_oak_door")
#: Blocks placed per pass: bounded work, the rest follows next time.
BATCH = 24
#: Ring columns read per pass, about 12 block reads each.
SEGMENT = 32
#: Stone fetched from home at once (a little over a pass).
FETCH = 64
#: Below base lighting (150), above house repair (110) and the storehouse.
SCORE = 140
#: Ground more than this far from the base's level is a cliff, not a wall site.
MAX_DROP = 10
#: The wall is laid only in daylight: it stands on the dark edge of the base.
DAY_END = 11000
RECHECK_PENDING = 300.0
RECHECK_DONE = 1800.0
#: Gates keep this far from a corner, so the door has wall on both sides.
GATE_INSET = 2

Column = Tuple[int, int]
_LIQUIDS = ("water", "lava", "bubble_column")
#: Already a barrier: trees and anything a mob cannot walk through.
_STANDING = ("log", "wood", "leaves", "stem")


def _custom(state: Any) -> dict:
    custom = getattr(state, "custom_data", None)
    return custom if isinstance(custom, dict) else {}


def wall_bounds(state: Any) -> Optional[Tuple[int, int, int, int, int]]:
    """``(x0, z0, x1, z1, y_hint)`` of the ring around the lit zone, or None.

    None when the zone had to be clamped so far that some base feature would
    sit on or outside the ring: a wall must never cut through the base.
    """
    zone = lighting_zone(state)
    if zone is None:
        return None
    x0, z0, x1, z1, y_hint = zone
    x0, z0, x1, z1 = x0 - 1, z0 - 1, x1 + 1, z1 + 1
    if any(not (x0 < p[0] < x1 and z0 < p[2] < z1) for p in base_points(state)):
        return None
    return x0, z0, x1, z1, y_hint


def ring_columns(bounds: Sequence[int]) -> List[Column]:
    """Every column of the ring once, walking round it."""
    x0, z0, x1, z1 = bounds[:4]
    return ([(x, z0) for x in range(x0, x1 + 1)]
            + [(x1, z) for z in range(z0 + 1, z1 + 1)]
            + [(x, z1) for x in range(x1 - 1, x0 - 1, -1)]
            + [(x0, z) for z in range(z1 - 1, z0, -1)])


def gate_columns(state: Any, bounds: Sequence[int]) -> List[Column]:
    """One north and one south gate, in line with the house door."""
    x0, z0, x1, z1 = bounds[:4]
    door = None
    structures = _custom(state).get("structures", {})
    house = structures.get("starter_house", {}) if isinstance(structures, Mapping) else {}
    if isinstance(house, Mapping) and isinstance(house.get("door"), (list, tuple)):
        try:
            door = int(house["door"][0])
        except (TypeError, ValueError, IndexError):
            door = None
    x = (x0 + x1) // 2 if door is None else door
    x = min(max(x, x0 + GATE_INSET), x1 - GATE_INSET)
    return [(x, z0), (x, z1)]


def _block(client: Any, x: int, y: int, z: int) -> str:
    try:
        return str(client.transport.dispatch("get_block", {"x": x, "y": y, "z": z}).get("id", ""))
    except Exception:
        return ""


def column_ground(client: Any, column: Column, y_hint: int) -> Optional[int]:
    """The top block that is neither open, a plant nor part of a tree; None if unbuildable."""
    x, z = column
    for y in range(y_hint + MAX_DROP, y_hint - MAX_DROP - 1, -1):
        block = _block(client, x, y, z)
        if not block or block == "minecraft:void_air":
            return None  # unloaded or unknown: never guess
        if block in _AIRLIKE or any(token in block for token in _STANDING):
            continue
        if any(token in block for token in _LIQUIDS):
            return None  # a wall cannot stand on water or lava
        return y
    return None  # a cliff or a pit deeper than the base's level allows


def wall_cells(client: Any, column: Column, y_hint: int,
               ground: Optional[int] = None) -> Optional[List[Tuple[int, int, int]]]:
    """The open cells this column still needs, lowest first; None if unbuildable.

    Pass the column's saved ``ground`` once a wall may stand on it: measured
    again, the wall's own top block would read as the ground and every lap
    would build it two blocks higher.
    """
    x, z = column
    if ground is None:
        ground = column_ground(client, column, y_hint)
        if ground is None:
            return None
    needed = []
    for y in range(ground + 1, ground + 1 + HEIGHT):
        block = _block(client, x, y, z)
        if not block or block == "minecraft:void_air":
            return None
        if block in _AIRLIKE or any(token in block for token in _LIQUIDS):
            needed.append((x, y, z))
    return needed


def wall_due(state: Any, signals: Any, *, now: Optional[float] = None) -> bool:
    """A pass is due by day, once the base can be ringed and the re-check is up."""
    record = _custom(state).get(KEY, {})
    try:
        next_check = float(record.get("next_check", 0) or 0) if isinstance(record, Mapping) else 0.0
    except (TypeError, ValueError):
        next_check = 0.0
    clock = getattr(signals, "world_time", None)
    night = type(clock) is int and clock > 0 and clock % 24000 >= DAY_END
    return (not night and (time.time() if now is None else float(now)) >= next_check
            and wall_bounds(state) is not None)


def _count(client: Any, item: str) -> int:
    from ..common.inventory import count_item

    try:
        return max(0, int(count_item(client, item) or 0))
    except Exception:
        return 0


def _material(client: Any, state: Any, wanted: int) -> Optional[str]:
    """Carry enough wall stone, fetching from home storage when short."""
    best = max(MATERIALS, key=lambda item: _count(client, item))
    if _count(client, best) >= wanted:
        return best
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    anchor = _base_anchor(state)
    if anchor is not None:
        for item in MATERIALS:
            try:
                withdraw_from_home_containers(
                    client, state, item, _count(client, item) + FETCH,
                    origin=anchor, radius=HOME_RADIUS, max_vertical=HOME_VERTICAL, recovery=True,
                )
            except Exception as exc:
                print(f"BASE WALL: could not fetch {item} ({exc})")
            if _count(client, item) >= wanted:
                return item
    best = max(MATERIALS, key=lambda item: _count(client, item))
    return best if _count(client, best) > 0 else None


def _door_item(client: Any, state: Any) -> Optional[str]:
    from ..common.inventory import craft

    for door in DOORS:
        if _count(client, door) > 0:
            return door
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    anchor = _base_anchor(state)
    if anchor is not None:
        try:
            withdraw_from_home_containers(
                client, state, DOORS[0], 2, origin=anchor, radius=HOME_RADIUS,
                max_vertical=HOME_VERTICAL, recovery=True,
            )
        except Exception as exc:
            print(f"BASE WALL: could not fetch a door ({exc})")
        if _count(client, DOORS[0]) > 0:
            return DOORS[0]
    try:
        if _count(client, "minecraft:oak_planks") >= 6 and craft(client, DOORS[0], 1):
            return DOORS[0] if _count(client, DOORS[0]) > 0 else None
    except Exception as exc:
        print(f"BASE WALL: could not craft a door ({exc})")
    return None


def _avoid_breaking_the_wall(client: Any) -> None:
    try:
        client.transport.dispatch(
            "chat", {"message": "#set blocksToAvoidBreaking " + ",".join(AVOID_BREAKING)})
    except Exception as exc:
        print(f"BASE WALL: could not protect the wall from Baritone ({exc})")


def _hang_gate(client: Any, state: Any, column: Column, y_hint: int) -> str:
    """'done', 'open' (no door yet, still passable) or 'gap' (unbuildable)."""
    from ..common.base import _house_door_aligned, _place_north_wall_door

    x, z = column
    for y in range(y_hint + MAX_DROP, y_hint - MAX_DROP - 1, -1):
        block = _block(client, x, y, z)
        if not block or block == "minecraft:void_air":
            return "gap"
        if block.endswith("_door"):
            lower = y - 1 if _block(client, x, y - 1, z).endswith("_door") else y
            return "done" if _house_door_aligned(client, x, lower, z) else "open"
        if block in _AIRLIKE or any(token in block for token in _STANDING):
            continue
        if any(token in block for token in _LIQUIDS):
            return "gap"
        door = _door_item(client, state)
        if door is None:
            return "open"
        try:
            placed = _place_north_wall_door(client, x, y + 1, z, door)
        except Exception as exc:
            print(f"BASE WALL: gate door at {(x, y + 1, z)} failed ({exc})")
            placed = False
        return "done" if placed else "open"
    return "gap"


def build_wall(client: Any, state: Any, *, now: Optional[float] = None) -> Tuple[int, int, str]:
    """Work one segment of the ring; return ``(placed, still_open, detail)``.

    A pass reads at most ``SEGMENT`` columns from a saved cursor and places
    up to ``BATCH`` blocks, so one pass stays a few hundred block reads. A
    lap that finds nothing open and both doors hung is a finished wall.
    """
    from ..common import harness_ops

    current = time.time() if now is None else float(now)
    record: Dict[str, Any] = _custom(state).setdefault(KEY, {})
    bounds = wall_bounds(state)
    if bounds is None:
        record["next_check"] = current + RECHECK_DONE
        return 0, 0, "base wall: no ring that leaves every base feature inside"
    y_hint = bounds[4]
    ring = ring_columns(bounds)
    gates = gate_columns(state, bounds)
    if record.get("ring") != list(bounds[:4]):  # the base grew: start a new lap
        record.update(ring=list(bounds[:4]), cursor=0, lap_open=0, lap_gaps=0, lap_placed=0, gates={})
    cursor = int(record.get("cursor", 0) or 0) % len(ring)
    gate_states = dict(record.get("gates") or {})
    #: Ground under each wall column, kept across laps and ring changes.
    grounds: Dict[str, Any] = record.setdefault("grounds", {})
    needed: List[Tuple[int, int, int]] = []
    gaps = scanned = 0
    while scanned < SEGMENT and len(needed) < BATCH:
        column = ring[(cursor + scanned) % len(ring)]
        scanned += 1
        if column in gates:
            gate_states[f"{column[0]},{column[1]}"] = _hang_gate(client, state, column, y_hint)
            continue
        key = f"{column[0]},{column[1]}"
        ground = grounds.get(key)
        if not isinstance(ground, int):
            ground = column_ground(client, column, y_hint)  # before any wall stands on it
            if ground is not None:
                grounds[key] = ground
        cells = None if ground is None else wall_cells(client, column, y_hint, ground)
        if cells is None:
            gaps += 1
        else:
            needed.extend(cells)
        if cursor + scanned >= len(ring):
            break  # a lap ends here, so the verdict below covers the whole ring
    placed = 0
    if needed:
        _avoid_breaking_the_wall(client)
        material = _material(client, state, len(needed))
        for cell in needed:
            if material is None or _count(client, material) < 1:
                material = _material(client, state, 1)
                if material is None:
                    break
            try:
                if harness_ops.place_block_exact(client, *cell, material, allow_break=False):
                    placed += 1
            except Exception as exc:
                print(f"BASE WALL: block at {cell} failed ({exc})")
    still_open = len(needed) - placed
    lap_open = int(record.get("lap_open", 0) or 0) + still_open
    lap_gaps = int(record.get("lap_gaps", 0) or 0) + gaps
    lap_placed = int(record.get("lap_placed", 0) or 0) + placed
    cursor += scanned
    lap_done = cursor >= len(ring)
    finished = lap_done and lap_open == 0 and set(gate_states.values()) <= {"done", "gap"}
    # A whole lap that placed nothing cannot be finished now (no door to be
    # had, cells that refuse placement): wait the long re-check, so the
    # storehouse and re-clad behind it still get their turn.
    stalled = lap_done and not finished and lap_placed == 0
    record.update(
        gates=gate_states, last_run=current,
        built_total=int(record.get("built_total", 0) or 0) + placed,
        cursor=0 if lap_done else cursor,
        lap_open=0 if lap_done else lap_open, lap_gaps=0 if lap_done else lap_gaps,
        lap_placed=0 if lap_done else lap_placed,
        next_check=current + (RECHECK_DONE if finished or stalled else RECHECK_PENDING),
    )
    if lap_done:
        record.update(last_lap_open=lap_open, last_lap_gaps=lap_gaps, last_lap_placed=lap_placed,
                      finished=finished, stalled=stalled)
    x0, z0, x1, z1 = bounds[:4]
    gates_text = "/".join(gate_states.get(f"{x},{z}", "unchecked") for x, z in gates)
    detail = (f"base wall placed {placed} block(s), {still_open} left open, {gaps} gap column(s) "
              f"in columns {cursor - scanned}-{cursor - 1} of {len(ring)}; gates {gates_text}"
              f"{'; ring finished' if finished else ''}{'; lap stalled, backing off' if stalled else ''}")
    print(f"BASE WALL: {detail}")
    return placed, still_open, detail


def wall_due_now(client: Any, state: Any, *, now: Optional[float] = None) -> bool:
    """``wall_due`` against the live clock, for the pass that runs the work."""
    try:
        clock = client.transport.dispatch("get_state", {}).get("world_time")
    except Exception:
        clock = None
    return wall_due(state, SimpleNamespace(world_time=clock), now=now)


__all__ = [
    "KEY", "SCORE", "build_wall", "column_ground", "gate_columns", "ring_columns", "wall_bounds", "wall_cells", "wall_due",
    "wall_due_now",
]
