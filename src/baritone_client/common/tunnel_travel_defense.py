"""Fail-closed defense exception for one verified tunnel-corridor hop."""

from __future__ import annotations

import math
from contextvars import ContextVar
from itertools import count
from typing import Any, Callable, Dict, Optional, Tuple

from .. import observability
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .tunnel_planner import is_support

Cell = Tuple[int, int, int]
_OPEN = frozenset({"minecraft:air", "minecraft:cave_air", "minecraft:torch"})
_CREEPER_CLEARANCE = 6.0
_CORRIDOR_TOLERANCE = 1.0
_CURRENT_STEP = ContextVar("corridor_step", default=None)
_DEFENSE_IDS = count(1)


def note_corridor_snapshot(client, snapshot, error=None):
    """Keep the raw frame until validation, even if the combat API returns None."""
    step = _CURRENT_STEP.get()
    if step is not None and step.client is client:
        if isinstance(error, (PlayerDeathDetected, SurvivalRecoveryRequired)):
            raise error
        step.frame = snapshot
        step.read_error = type(error).__name__ if error is not None else None


def note_corridor_action(client, decision, state):
    """Only the actual chosen action starts a pair, never a clear or alert tick."""
    step = _CURRENT_STEP.get()
    if step is None or step.client is not client or step.pending is not None:
        return
    try:
        primary = decision.primary
        step.prior_cancel = getattr(client, "_last_navigation_cancel", None)
        step.pending = dict(defense_id=next(_DEFENSE_IDS), action=decision.mode.value,
                            entity_type=str(primary.entity.get("type"))[:80],
                            distance_m=round(primary.distance, 2))
        step.report("tunnel_defense_start", state, **step.pending)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        pass  # Diagnostics cannot interrupt combat.


def _finite_vector(value: Any) -> Optional[Tuple[float, float, float]]:
    if not isinstance(value, dict):
        return None
    components = tuple(value.get(axis) for axis in ("x", "y", "z"))
    if any(
        isinstance(component, bool) or not isinstance(component, (int, float))
        for component in components
    ):
        return None
    vector = tuple(float(component) for component in components)
    if not all(math.isfinite(component) for component in vector):
        return None
    return vector


def _numeric(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _valid_cell(cell: Any) -> bool:
    return (
        isinstance(cell, (tuple, list))
        and len(cell) == 3
        and all(isinstance(value, int) and not isinstance(value, bool) for value in cell)
    )


def _valid_step(origin: Cell, target: Cell) -> bool:
    if not _valid_cell(origin) or not _valid_cell(target):
        return False
    dx, dy, dz = (target[i] - origin[i] for i in range(3))
    return abs(dx) + abs(dz) == 1 and abs(dy) <= 1


def _supported_open_cell(cell: Cell, get_block: Callable[[Cell], str]) -> bool:
    x, y, z = cell
    floor = get_block((x, y - 1, z))
    feet = get_block(cell)
    head = get_block((x, y + 1, z))
    return is_support(floor) and feet in _OPEN and head in _OPEN


#: Preflight's reason when the next saved step lost its floor or headroom.
TARGET_UNSUPPORTED = "tunnel corridor target is no longer supported and open"
_UNREAD = frozenset({"", "minecraft:void_air"})


def broken_step(cell: Cell, get_block: Callable[[Cell], str]) -> bool:
    """A saved step that real blocks prove broken; an unread one is not."""
    x, y, z = cell
    try:
        floor, feet, head = (get_block((x, y + dy, z)) for dy in (-1, 0, 1))
    except Exception:
        return False
    if _UNREAD & {floor, feet, head}:
        return False
    return not (is_support(floor) and feet in _OPEN and head in _OPEN)


def intact_route_start(spine, get_block: Callable[[Cell], str], *, max_skip: int = 16, run: int = 3) -> int:
    """Where a saved route can be re-entered past a lost prefix; 0 keeps it.

    Live A1 2026-10-16..20: a pit near the entrance took the floor from the
    first four steps of a 283-step tunnel. All 63 trips refused that first
    unsupported step and mined no iron, while the tunnel from step 5 down
    was intact. Only a short prefix is skipped, and only onto a run of
    supported, open steps; anything else keeps the route and its abort.
    """
    cells = [tuple(cell) for cell in spine]
    try:
        broken = next((index for index, cell in enumerate(cells[: max_skip + run])
                       if not _supported_open_cell(cell, get_block)), None)
        if broken is None:
            return 0
        for start in range(broken + 1, min(max_skip, len(cells) - run) + 1):
            if all(_supported_open_cell(cell, get_block) for cell in cells[start:start + run]):
                return start
    except Exception:
        return 0  # unknown terrain is not evidence the route moved
    return 0


def _distance_to_segment(point, start, end) -> float:
    direction = tuple(end[i] - start[i] for i in range(3))
    length_squared = sum(component * component for component in direction)
    if length_squared == 0:
        return math.dist(point, start)
    fraction = sum((point[i] - start[i]) * direction[i] for i in range(3)) / length_squared
    fraction = min(1.0, max(0.0, fraction))
    projection = tuple(start[i] + fraction * direction[i] for i in range(3))
    return math.dist(point, projection)


def _hop_cells(origin, target, beyond):
    cells = [tuple(origin), tuple(target)]
    if beyond is not None and _valid_step(target, beyond):
        cells.append(tuple(beyond))
    return cells


def turn_landing(origin, target, beyond) -> Optional[Cell]:
    """Where momentum carries a stair hop down when the route turns at its target.

    The bot keeps going the way the stair went, one block on and one lower.
    Live A1 2026-12-15: the second step out of the mine entrance turned beside
    an open pocket; every hop rolled into it and the corridor guard called it
    off route, so 11 trips in a morning mined nothing.
    """
    if beyond is None or not _valid_step(origin, target) or not _valid_step(target, beyond):
        return None
    if origin[1] != target[1] + 1:
        return None
    step = (target[0] - origin[0], target[2] - origin[2])
    if step == (beyond[0] - target[0], beyond[2] - target[2]):
        return None  # a straight stair: its next step already covers the overshoot
    return (target[0] + step[0], target[1] - 1, target[2] + step[1])


def _hop_deviation(position, cells, landing) -> float:
    deviation = _deviation(position, cells)
    if landing is not None:
        ends = [(x + 0.5, float(y), z + 0.5) for x, y, z in (cells[1], landing)]
        deviation = min(deviation, _distance_to_segment(position, *ends))
    return deviation


def _deviation(position, cells):
    points = [(x + 0.5, float(y), z + 0.5) for x, y, z in cells]
    return min(_distance_to_segment(position, start, end) for start, end in zip(points, points[1:]))


def _player_failure(player, origin, target, beyond, landing=None):
    """Prove the player is on this hop, or overshot onto the route's next step.

    ``landing`` is a proven :func:`turn_landing` cell, also allowed.

    Live A1 2026-10-21: every downward hop of a 1-wide staircase carried the
    bot one step past its target before it settled. That put it a block
    lower, about 1.4 blocks off the hop and up to 2 blocks into a fall, so
    each snapshot was rejected and the trip retreated with 0 iron.
    """
    if not isinstance(player, dict):
        return "missing player"
    cells = _hop_cells(origin, target, beyond)
    overshoot_drop = max(0, cells[1][1] - min(cell[1] for cell in cells[1:] + ([landing] if landing else [])))
    position = _finite_vector(player.get("position"))
    block_position = _finite_vector(player.get("block_position"))
    velocity = _finite_vector(player.get("velocity"))
    health = _numeric(player.get("health"))
    fall_distance = _numeric(player.get("fall_distance"))
    if position is None:
        return "invalid player position"
    if block_position is None:
        return "invalid player block position"
    if velocity is None:
        return "invalid player velocity"
    if health is None or health <= 0:
        return "invalid or depleted health"
    if fall_distance is None:
        return "invalid fall distance"
    if not 0 <= fall_distance <= 1.0 + overshoot_drop:
        return f"fall distance {fall_distance:.2f} m outside 0..{1 + overshoot_drop} m"
    if player.get("is_dead") is not False:
        return "dead or missing alive flag"
    if not isinstance(player.get("is_on_ground"), bool):
        return "invalid ground flag"
    if player.get("dimension") != "minecraft:overworld":
        return "unexpected dimension"
    if any(math.floor(position[i]) != block_position[i] for i in range(3)):
        return "position and block position disagree"
    horizontal_speed = math.hypot(velocity[0], velocity[2])
    if horizontal_speed > 0.65:
        return f"horizontal speed {horizontal_speed:.3f} exceeds 0.65"
    if not -0.7 <= velocity[1] <= 0.6:
        return f"vertical velocity {velocity[1]:.3f} outside -0.7..0.6"
    if _hop_deviation(position, cells, landing) > _CORRIDOR_TOLERANCE:
        return "off route"
    low_y = min(cell[1] for cell in cells + ([landing] if landing else []))
    high_y = max(cell[1] for cell in cells)
    if not low_y - 0.25 <= position[1] <= high_y + 1.25:
        return "outside corridor height"
    return None


def _snapshot_failure(snapshot, origin, target, beyond, landing=None):
    if not isinstance(snapshot, dict):
        return "missing combat snapshot"
    tick = snapshot.get("tick")
    count = snapshot.get("count")
    skipped = snapshot.get("skipped_count")
    entities = snapshot.get("entities")
    if isinstance(snapshot.get("snapshot_version"), bool) or snapshot.get("snapshot_version") != 1:
        return "invalid snapshot version"
    if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
        return "invalid snapshot tick"
    if not isinstance(entities, list):
        return "missing entities"
    if isinstance(count, bool) or not isinstance(count, int) or count != len(entities):
        return "entity count mismatch"
    if isinstance(skipped, bool) or not isinstance(skipped, int):
        return "missing or invalid skipped count"
    if skipped != 0:
        return f"skipped entities {skipped}"
    failure = _player_failure(snapshot.get("player"), origin, target, beyond, landing)
    if failure:
        return failure
    for index, entity in enumerate(entities):
        if not isinstance(entity, dict):
            return f"invalid entity row {index}"
        if not isinstance(entity.get("type"), str) or not entity["type"]:
            return f"invalid entity {index} type"
        if isinstance(entity.get("id"), bool) or not isinstance(entity.get("id"), int):
            return f"invalid entity {index} id"
        if _numeric(entity.get("distance")) is None:
            return f"invalid entity {index} distance"
        for key in ("position", "velocity"):
            if _finite_vector(entity.get(key)) is None:
                return f"invalid entity {index} {key}"
    return None


def _stationary_occluded_creeper(entity: Dict[str, Any], player: Dict[str, Any]) -> bool:
    if (
        entity["type"] != "minecraft:creeper"
        or entity.get("can_see_player") is not False
        or entity.get("is_aggressive") is not False
        or entity.get("target_id") is not None
        or any(
            key in entity and entity[key] is not False
            for key in ("is_attacking", "angry_at_player")
        )
    ):
        return False
    velocity = _finite_vector(entity.get("velocity"))
    player_position = _finite_vector(player.get("position"))
    mob_position = _finite_vector(entity.get("position"))
    reported_distance = _numeric(entity.get("distance"))
    if (
        velocity is None
        or player_position is None
        or mob_position is None
        or reported_distance is None
        or math.sqrt(sum(component * component for component in velocity)) > 0.05
    ):
        return False
    observed_distance = math.dist(player_position, mob_position)
    return (
        reported_distance > _CREEPER_CLEARANCE
        and observed_distance > _CREEPER_CLEARANCE
        and abs(reported_distance - observed_distance) <= 0.75
    )


def corridor_snapshot(snapshot: Any, origin: Cell, target: Cell, beyond: Optional[Cell] = None,
                      landing: Optional[Cell] = None):
    """Return a fresh snapshot with only a proven harmless travel creeper omitted."""
    if not _valid_step(origin, target) or _snapshot_failure(snapshot, origin, target, beyond, landing):
        return None
    player = snapshot["player"]
    suppressed = [
        entity for entity in snapshot["entities"]
        if _stationary_occluded_creeper(entity, player)
    ]
    if not suppressed:
        return snapshot
    filtered = dict(snapshot)
    filtered["entities"] = [
        entity for entity in snapshot["entities"]
        if not _stationary_occluded_creeper(entity, player)
    ]
    # Keep raw count/tick/skipped metadata: these describe the captured frame.
    return filtered


class CorridorStepDefense:
    """Navigation callback scoped to one freshly verified adjacent hop."""

    def __init__(self, client: Any, origin: Cell, target: Cell, get_block, beyond: Optional[Cell] = None):
        self.client = client
        self.origin = tuple(origin)
        self.target = tuple(target)
        self.beyond = tuple(beyond) if beyond is not None else None
        self.get_block = get_block
        self.landing: Optional[Cell] = None
        self._landing_read = False
        self.abort_reason: Optional[str] = None
        self.frame = self.read_error = None
        self.pending = self.prior_cancel = None
        self.displaced = None

    def report(self, event, player=None, **details):
        """Publish only bounded fields from the current step, never the full frame."""
        try:
            player = player if isinstance(player, dict) else {}
            position = _finite_vector(player.get("position"))
            block = _finite_vector(player.get("block_position"))
            point = position or ((block[0] + 0.5, block[1], block[2] + 0.5) if block else None)
            cells = _hop_cells(self.origin, self.target, self.beyond)
            deviation = round(_deviation(point, cells), 3) if point else None
            where = tuple(round(v, 3) for v in (position or block)) if point else None
            details.update(origin=self.origin, target=self.target, position=where,
                           position_source="position" if position else "block_center" if block else None,
                           deviation_m=deviation)
            if event == "tunnel_corridor_refused":
                message = f"refused {details['reason']}"
            else:
                message = (f"#{details['defense_id']} {details['action']} "
                           f"{details['entity_type']} at {details['distance_m']} m")
                message += " ended" if event.endswith("_end") else " started"
            location = f"{deviation} m from corridor at {where}" if point else "position unknown"
            print(f"TUNNEL CORRIDOR {self.origin} -> {self.target} {message}, {location}")
            observability.emit_event(event, **details)
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            pass

    def finish(self, live=None):
        """Use the hop's existing arrival or cancellation read, never an earlier hop."""
        if self.pending is None:
            return
        action, self.pending = self.pending, None
        if live is None:
            cancel = getattr(self.client, "_last_navigation_cancel", None)
            if isinstance(cancel, dict) and cancel is not self.prior_cancel:
                live = cancel.get("stop_state")
        self.report("tunnel_defense_end", live, **action, abort_reason=self.abort_reason)

    def _environment_is_safe(self) -> bool:
        from .home_surface import _read_break_setting

        if not _valid_step(self.origin, self.target):
            self.abort_reason = "invalid tunnel corridor step"
            return False
        try:
            if _read_break_setting(self.client) != "false":
                self.abort_reason = "tunnel corridor digging is not verified disabled"
                return False
            if not _supported_open_cell(self.origin, self.get_block):
                self.abort_reason = "tunnel corridor origin is no longer supported and open"
                return False
            if not _supported_open_cell(self.target, self.get_block):
                self.abort_reason = TARGET_UNSUPPORTED
                return False
            if not self._landing_read:
                # Read once per hop: only a landing with a floor and room counts.
                self._landing_read = True
                landing = turn_landing(self.origin, self.target, self.beyond)
                if landing is not None and _supported_open_cell(landing, self.get_block):
                    self.landing = landing
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            self.abort_reason = "tunnel corridor support or setting is unknown"
            return False
        return True

    def preflight(self) -> bool:
        """Prove the exact step before starting its navigation goal."""
        self.abort_reason = None
        safe = self._environment_is_safe()
        if not safe:
            self.report("tunnel_corridor_refused", reason=self.abort_reason)
        return safe

    def __call__(self) -> bool:
        from . import combat

        if not self._environment_is_safe():
            self.report("tunnel_corridor_refused", reason=self.abort_reason)
            return True
        self.frame = self.read_error = None
        token = _CURRENT_STEP.set(self)
        try:
            snapshot = combat._get_combat_snapshot(self.client, radius=16)
            filtered = corridor_snapshot(snapshot, self.origin, self.target, self.beyond, self.landing)
            if filtered is None:
                self.abort_reason = "tunnel corridor combat observation is incomplete or unsafe"
                frame = snapshot if isinstance(snapshot, dict) else self.frame
                if self.read_error:
                    reason = f"snapshot read failed ({self.read_error})"
                elif isinstance(frame, dict) and not isinstance(frame.get("entities"), list):
                    reason = "missing entities"
                elif isinstance(frame, dict) and not isinstance(frame.get("player"), dict):
                    reason = "missing player"
                else:
                    reason = _snapshot_failure(frame, self.origin, self.target, self.beyond, self.landing)
                player = frame.get("player") if isinstance(frame, dict) else None
                if reason == "off route" and snapshot is not None:
                    self.displaced = snapshot
                self.report("tunnel_corridor_refused", player, reason=reason or "snapshot unavailable")
                return True
            return combat.defend_or_flee(self.client, observed_snapshot=filtered)
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            self.abort_reason = "tunnel corridor defense observation failed"
            self.report("tunnel_corridor_refused", reason=f"defense failed ({type(exc).__name__})")
            return True
        finally:
            _CURRENT_STEP.reset(token)
            self.frame = None
