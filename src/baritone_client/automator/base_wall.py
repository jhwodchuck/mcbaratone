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

The wall is polished stone refined from the raw stone banked at home (see
``refined_stone``). A pass places a bounded batch of blocks, by day only,
and re-checks the ring later so holes get mended. Baritone is told to avoid
breaking polished stone, so routes use the doors rather than tunnel through.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .base_lighting import _AIRLIKE, base_points, lighting_zone
from .refined_stone import REFINED, fetch_refined, material_available, refined_counts

KEY = "base_wall"
HEIGHT = 2
#: Wall material: polished stone, refined from raw stone in home storage.
#: It never generates on its own, so avoiding it in Baritone protects only
#: what the bot built and leaves natural cobblestone free to mine through.
MATERIALS = REFINED
#: Baritone's own default break-avoid list, plus everything the base builds.
AVOID_BREAKING = ("minecraft:crafting_table", "minecraft:furnace", "minecraft:chest",
                  "minecraft:trapped_chest", *REFINED)
DOORS = ("minecraft:oak_door", "minecraft:spruce_door", "minecraft:birch_door",
         "minecraft:jungle_door", "minecraft:acacia_door", "minecraft:dark_oak_door")
#: Blocks placed per pass: bounded work, the rest follows next time.
BATCH = 24
#: Ring columns read per pass, about 12 block reads each.
SEGMENT = 32
#: Close the perimeter before optional gold mining. Yield to kit and food work.
SCORE = 180
MAINTENANCE_SCORE = 140
#: Ground more than this far from the base's level is a cliff, not a wall site.
MAX_DROP = 10
#: The wall is laid only in daylight: it stands on the dark edge of the base.
DAY_END = 11000
RECHECK_PENDING = 300.0
RECHECK_DONE = 1800.0
#: Gates keep this far from a corner, so the door has wall on both sides.
GATE_INSET = 2

Column = Tuple[int, int]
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


def _lap_start(state, bounds, ring):
    """Begin near the mine. Freeze the offset for the entire survey."""
    mine = _custom(state).get("iron_stockpile")
    entrance = mine.get("entrance") if isinstance(mine, Mapping) else None
    if not isinstance(entrance, (list, tuple)) or len(entrance) != 3:
        return 0
    x, _, z = entrance
    x0, z0, x1, z1 = bounds[:4]
    if type(x) is not int or type(z) is not int or not (x0 < x < x1 and z0 < z < z1):
        return 0
    nearest = min(range(len(ring)), key=lambda i: (ring[i][0] - x)**2 + (ring[i][1] - z)**2)
    return (nearest - BATCH // (2 * HEIGHT)) % len(ring)


def _barrier(block: str) -> bool:
    from ..common.tunnel_planner import is_support

    return (block in MATERIALS or is_support(block)
            or block.endswith(("_log", "_wood", "_leaves", "_stem", "_planks")))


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
        return y if _barrier(block) else None
    return None  # a cliff or a pit deeper than the base's level allows


def wall_cells(client: Any, column: Column, y_hint: int,
               ground: Optional[int] = None, height: int = HEIGHT) -> Optional[List[Tuple[int, int, int]]]:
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
    if not _barrier(_block(client, x, ground, z)):
        return None  # saved ground can be lost or become fluid
    needed = []
    for y in range(ground + 1, ground + 1 + height):
        block = _block(client, x, y, z)
        if not block or block == "minecraft:void_air":
            return None
        if block in _AIRLIKE:
            needed.append((x, y, z))
        elif not _barrier(block):
            return None
    return needed


def _outer_height(client, column, bounds, ground):
    """An uphill approach must still face a two-block rise. Flag cliffs."""
    x, z = column
    x0, z0, x1, z1 = bounds[:4]
    outside = []
    if x in (x0, x1):
        outside.append((x - 1 if x == x0 else x + 1, z))
    if z in (z0, z1):
        outside.append((x, z - 1 if z == z0 else z + 1))
    height = HEIGHT
    for ox, oz in outside:
        for dy in (1, 2, 3):
            block = _block(client, ox, ground + dy, oz)
            if block in _AIRLIKE:
                continue
            if not _barrier(block) or dy == 3:
                return None
            height = max(height, HEIGHT + dy)
    return height


def _daylight_work(live):
    clock = live.get("world_time")
    food = live.get("food_level")
    health = live.get("health")
    return (type(clock) is int and clock >= 0 and clock % 24000 < DAY_END
            and live.get("dimension") == "minecraft:overworld"
            and live.get("is_dead") is False and type(health) in (int, float) and health >= 16
            and type(food) is int and 14 <= food <= 20)


def ready_at_wall(client, state, *, interior):
    """Only walk once. A movement acknowledgement cannot prove arrival."""
    from . import wall_debris
    from ..common.path_lighting import INTERRUPTS

    bounds = wall_bounds(state)
    if bounds is None:
        return False
    x0, z0, x1, z1, level = bounds

    def nearby(cell):
        x, y, z = cell
        margin = -1 if interior else 3
        return (x0 - margin <= x <= x1 + margin and z0 - margin <= z <= z1 + margin
                and abs(y - level) <= 4)

    try:
        here = wall_debris.safe_stand(client, None)
        if nearby(here):
            return True
        center = ((x0 + x1) // 2, level, (z0 + z1) // 2)
        if not wall_debris.walk(client, center, timeout=60, radius=4, route_guard=wall_debris._day):
            return False
        return nearby(wall_debris.safe_stand(client, bounds if interior else None))
    except INTERRUPTS:
        raise
    except Exception:
        return False


def _safe_to_place(client):
    """Preparing materials can take a long time. Refresh before placement."""
    try:
        return _daylight_work(client.transport.dispatch("get_state", {}))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def wall_due(state: Any, signals: Any, *, now: Optional[float] = None) -> bool:
    """A pass is due by day, once the base can be ringed and the re-check is up."""
    record = _custom(state).get(KEY, {})
    try:
        next_check = float(record.get("next_check", 0) or 0) if isinstance(record, Mapping) else 0.0
    except (TypeError, ValueError):
        next_check = 0.0
    clock = getattr(signals, "world_time", None)
    daylight = type(clock) is int and clock >= 0 and clock % 24000 < DAY_END
    if not daylight or (time.time() if now is None else float(now)) < next_check or wall_bounds(state) is None:
        return False
    # A completed ring still needs a survey. A new or unfinished build should
    # yield the scheduler to mining when storage contains only mixed scraps.
    counts = getattr(signals, "inventory", None)
    return (counts is None or _survey_only(record) or material_available(state, counts))


def _survey_only(record):
    return isinstance(record, Mapping) and (record.get("finished") or (
        record.get("last_lap_open") == 0 and not record.get("lap_open")))


def _count(client: Any, item: str) -> int:
    from ..common.inventory import count_item

    try:
        return max(0, int(count_item(client, item) or 0))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return 0


def _material(client: Any, state: Any, wanted: int) -> Optional[str]:
    """Carry enough polished stone, refining raw stone from home when short."""
    from ..common.inventory import get_inventory

    try:
        fetch_refined(client, state, wanted)
        carried = refined_counts(get_inventory(client))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"BASE WALL: could not prepare polished stone ({exc})")
        return None
    return next(iter(carried), None)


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
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            print(f"BASE WALL: could not fetch a door ({exc})")
        if getattr(client, "_storage_survival_abort", False):
            raise SurvivalRecoveryRequired("wall door withdrawal interrupted by survival recovery")
        if _count(client, DOORS[0]) > 0:
            return DOORS[0]
    try:
        if _count(client, "minecraft:oak_planks") >= 6 and craft(client, DOORS[0], 1):
            return DOORS[0] if _count(client, DOORS[0]) > 0 else None
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"BASE WALL: could not craft a door ({exc})")
    return None


def _avoid_breaking_the_wall(client: Any) -> None:
    try:
        client.transport.dispatch(
            "chat", {"message": "#set blocksToAvoidBreaking " + ",".join(AVOID_BREAKING)})
    except Exception as exc:
        print(f"BASE WALL: could not protect the wall from Baritone ({exc})")


def _gate_closed(client, x, y, z):
    """Prove both halves exist and the gate actually closes the passage."""
    try:
        for dy, half in enumerate(("lower", "upper")):
            block = client.transport.dispatch("get_block", {"x": x, "y": y + dy, "z": z})
            props = block.get("state", {})
            if (block.get("id") not in DOORS or props.get("half") != half
                    or props.get("facing") not in ("north", "south")
                    or str(props.get("open")).lower() != "false"):
                return False
            if dy == 0:
                lower = block["id"], props["facing"]
            elif lower != (block["id"], props["facing"]):
                return False
    except Exception:
        return False
    return _barrier(_block(client, x, y - 1, z))


def _hang_gate(client: Any, state: Any, column: Column, bounds: Sequence[int]) -> str:
    """A gate cannot grow taller to compensate for an outside ledge."""
    from ..common.base import _place_north_wall_door

    x, z = column
    y_hint = bounds[4]
    for y in range(y_hint + MAX_DROP, y_hint - MAX_DROP - 1, -1):
        block = _block(client, x, y, z)
        if not block or block == "minecraft:void_air":
            return "gap"
        if block.endswith("_door"):
            lower = y - 1 if _block(client, x, y - 1, z).endswith("_door") else y
            if _outer_height(client, column, bounds, lower - 1) != HEIGHT:
                return "exterior_unsafe"
            return "done" if _gate_closed(client, x, lower, z) else "open"
        if block in _AIRLIKE or any(token in block for token in _STANDING):
            continue
        if not _barrier(block) or any(_block(client, x, y + dy, z) not in (
                "minecraft:air", "minecraft:cave_air") for dy in (1, 2)):
            return "gap"
        if _outer_height(client, column, bounds, y) != HEIGHT:
            return "exterior_unsafe"
        door = _door_item(client, state)
        if door is None or not _safe_to_place(client):
            return "open"
        try:
            placed = _place_north_wall_door(client, x, y + 1, z, door)
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            print(f"BASE WALL: gate door at {(x, y + 1, z)} failed ({exc})")
            placed = False
        return "done" if placed and _gate_closed(client, x, y + 1, z) else "open"
    return "gap"


def build_wall(client: Any, state: Any, *, now: Optional[float] = None) -> Tuple[int, int, str]:
    """Work one segment of the ring; return ``(placed, still_open, detail)``.

    A pass reads at most ``SEGMENT`` columns from a saved cursor and places
    up to ``BATCH`` blocks, so one pass stays a few hundred block reads. A
    lap that finds nothing open and both doors hung is a finished wall.
    """
    from ..common import harness_ops
    from ..observability import emit_diagnostic

    current = time.time() if now is None else float(now)
    record: Dict[str, Any] = _custom(state).setdefault(KEY, {})
    bounds = wall_bounds(state)
    if bounds is None:
        record.update(next_check=current + RECHECK_DONE, finished=False)
        return 0, 0, "base wall: no ring that leaves every base feature inside"
    from .refined_stone import _inventory

    if not _survey_only(record) and not material_available(state, _inventory(client)):
        record.update(next_check=current + RECHECK_PENDING, finished=False)
        detail = "base wall needs polished stone or four matching raw blocks"
        emit_diagnostic("base_wall_pass", scanned=0, placed=0, finished=False, reason="insufficient_stone")
        return 0, int(record.get("lap_open") or 0), detail
    y_hint = bounds[4]
    ring = ring_columns(bounds)
    gates = gate_columns(state, bounds)
    if record.get("ring") != list(bounds[:4]) or "offset" not in record:
        # Recheck legacy laps from the mine, retaining previously measured ground.
        record.update(ring=list(bounds[:4]), cursor=0, lap_open=0, lap_gaps=0, lap_placed=0,
                      gates={}, issues={}, offset=_lap_start(state, bounds, ring))
        record.pop("finished", None)
        record.pop("stalled", None)
    cursor = int(record.get("cursor", 0) or 0) % len(ring)
    offset = int(record["offset"]) % len(ring)
    ring = ring[offset:] + ring[:offset]
    gate_states = dict(record.get("gates") or {}) if cursor else {}
    issues = dict(record.get("issues") or {})
    #: Ground under each wall column, kept across laps and ring changes.
    grounds: Dict[str, Any] = record.setdefault("grounds", {})
    needed: List[Tuple[int, int, int]] = []
    gaps = scanned = 0
    while cursor + scanned < len(ring) and scanned < SEGMENT and len(needed) < BATCH:
        column = ring[cursor + scanned]
        scanned += 1
        key = f"{column[0]},{column[1]}"
        issues.pop(key, None)
        if column in gates:
            gate_states[key] = _hang_gate(client, state, column, bounds)
            if gate_states[key] != "done":
                issues[key] = "gate_" + gate_states[key]
            continue
        ground = grounds.get(key)
        if not isinstance(ground, int):
            ground = column_ground(client, column, y_hint)  # before any wall stands on it
            if ground is not None:
                grounds[key] = ground
        height = None if ground is None else _outer_height(client, column, bounds, ground)
        cells = None if height is None else wall_cells(client, column, y_hint, ground, height)
        if cells is None:
            gaps += 1
            issues[key] = "ground_or_barrier_unverified"
        else:
            needed.extend(cells)
    placed = 0
    pending = set(needed)
    if needed:
        _avoid_breaking_the_wall(client)
        material = _material(client, state, min(BATCH, len(needed)))
        for cell in needed[:BATCH]:
            if material is None:
                break
            if _count(client, material) < 1:
                # One fetch per pass. Reopening stale catalog entries cannot
                # make a second batch, but another carried type may be ready.
                material = next(iter(refined_counts(_inventory(client))), None)
                if material is None:
                    break
            if not _safe_to_place(client):
                break
            try:
                if (harness_ops.place_block_exact(client, *cell, material, allow_break=False)
                        and _block(client, *cell) == material):
                    placed += 1
                    pending.discard(cell)
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
            except Exception as exc:
                print(f"BASE WALL: block at {cell} failed ({exc})")
    for x, _, z in sorted(pending):
        issues[f"{x},{z}"] = "open_cell"
    still_open = len(pending)
    lap_open = int(record.get("lap_open", 0) or 0) + still_open
    lap_gaps = int(record.get("lap_gaps", 0) or 0) + gaps
    lap_placed = int(record.get("lap_placed", 0) or 0) + placed
    cursor += scanned
    lap_done = cursor >= len(ring)
    finished = (lap_done and lap_open == 0 and lap_gaps == 0 and not issues
                and all(gate_states.get(f"{x},{z}") == "done" for x, z in gates))
    # A whole lap that placed nothing cannot be finished now (no door to be
    # had, cells that refuse placement): wait the long re-check, so the
    # storehouse and re-clad behind it still get their turn.
    stalled = lap_done and not finished and lap_placed == 0
    record.update(
        gates=gate_states, issues=issues, last_run=current,
        built_total=int(record.get("built_total", 0) or 0) + placed,
        cursor=0 if lap_done else cursor,
        lap_open=0 if lap_done else lap_open, lap_gaps=0 if lap_done else lap_gaps,
        lap_placed=0 if lap_done else lap_placed,
        next_check=current + (RECHECK_DONE if finished or stalled else RECHECK_PENDING),
    )
    if not lap_done and "finished" in record:
        record["finished"] = False
    if lap_done:
        record.update(last_lap_open=lap_open, last_lap_gaps=lap_gaps, last_lap_placed=lap_placed,
                      finished=finished, stalled=stalled)
    gates_text = "/".join(gate_states.get(f"{x},{z}", "unchecked") for x, z in gates)
    first = next(iter(issues), None)
    emit_diagnostic("base_wall_pass", scanned=scanned, checked=cursor, total=len(ring),
                    placed=placed, open_cells=still_open, gaps=gaps, unresolved=len(issues),
                    gates=gates_text, lap_done=lap_done, finished=finished, stalled=stalled,
                    first_issue=first, reason=issues.get(first))
    detail = (f"base wall placed {placed} block(s), {still_open} left open, {gaps} gap column(s) "
              f"in columns {cursor - scanned}-{cursor - 1} of {len(ring)}; gates {gates_text}"
              f"; {len(issues)} unresolved, {len(ring) - cursor} unchecked"
              f"{'; first ' + first + ' ' + issues[first] if first else ''}"
              f"{'; ring finished' if finished else ''}{'; lap stalled, backing off' if stalled else ''}")
    print(f"BASE WALL: {detail}")
    return placed, still_open, detail


def wall_due_now(client: Any, state: Any, *, now: Optional[float] = None) -> bool:
    """``wall_due`` against the live clock, for the pass that runs the work."""
    try:
        clock = client.transport.dispatch("get_state", {}).get("world_time")
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        clock = None
    return wall_due(state, SimpleNamespace(world_time=clock), now=now)


__all__ = [
    "KEY", "SCORE", "MAINTENANCE_SCORE", "build_wall", "column_ground", "gate_columns",
    "ready_at_wall", "ring_columns", "wall_bounds", "wall_cells", "wall_due",
    "wall_due_now",
]
