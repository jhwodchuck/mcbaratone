"""Walk over to useful drops after a ranged kill, while the area is quiet.

A melee kill drops at the bot's feet and is picked up in passing. A bow kill
leaves its drops 6-24 blocks away, and nothing walked over to them: every
skeleton shot would cost arrows without returning any. Only items worth the
walk are collected (arrows, bows, string, gunpowder, feathers, flint), along
with the bot's own arrows stuck in the ground near the kill. Rotten flesh and
bones alone are not worth a trip. Drops last five minutes, so a busy moment
loses nothing.
"""

from __future__ import annotations

from math import hypot
from typing import Any, List, Mapping, Tuple

#: Display names of item entities worth a walk.
WANTED = frozenset({"arrow", "bow", "string", "gunpowder", "feather", "flint"})
#: Drops lie close to where the mob died.
DROP_RADIUS = 5.0
#: Missed arrows can land further off.
ARROW_RADIUS = 12.0
MAX_WALK = 24.0
MAX_VERTICAL = 6.0
MAX_ITEMS = 6
#: Any hostile this close postpones collection.
QUIET_RADIUS = 10.0
_NAV_DEFENSE_GUARD = "_navigation_defense_callback_active"

Point = Tuple[float, float, float]


def _point(value: Any) -> Point | None:
    try:
        return (float(value["x"]), float(value["y"]), float(value["z"]))
    except (KeyError, TypeError, ValueError):
        return None


def _own_spent_arrow(entity: Mapping[str, Any]) -> bool:
    if str(entity.get("type", "")) != "minecraft:arrow":
        return False
    if "player" not in str(entity.get("owner_type", "")):
        return False  # a skeleton's arrow can never be picked up
    velocity = entity.get("velocity") or {}
    try:
        return all(abs(float(velocity.get(a, 0) or 0)) < 0.01 for a in ("x", "y", "z"))
    except (TypeError, ValueError):
        return False


def wanted_drops(entities: List[Mapping[str, Any]], spot: Point, here: Point) -> List[Point]:
    """Reachable wanted items near the kill, nearest to the player first."""
    found = []
    for entity in entities:
        position = _point(entity.get("position"))
        if position is None:
            continue
        if entity.get("type") == "minecraft:item":
            if str(entity.get("name", "")).strip().lower() not in WANTED:
                continue
            reach = DROP_RADIUS
        elif _own_spent_arrow(entity):
            reach = ARROW_RADIUS
        else:
            continue
        if (hypot(position[0] - spot[0], position[2] - spot[2]) <= reach
                and hypot(position[0] - here[0], position[2] - here[2]) <= MAX_WALK
                and abs(position[1] - here[1]) <= MAX_VERTICAL):
            found.append(position)
    found.sort(key=lambda p: hypot(p[0] - here[0], p[2] - here[2]))
    return found[:MAX_ITEMS]


def _quiet(entities: List[Mapping[str, Any]], state: Mapping[str, Any]) -> bool:
    from .defense import _PROJECTILE_TYPES, assess_threats

    return not any(
        a.distance <= QUIET_RADIUS and a.entity_type not in _PROJECTILE_TYPES
        for a in assess_threats(entities, dict(state))
    )


def collect_kill_drops(client: Any, spot_value: Any) -> int:
    """Walk to wanted drops around ``spot_value``; return how many were visited."""
    from .combat import get_nearby_entities
    from .navigation import goto

    spot = _point(spot_value)
    if spot is None or getattr(client, _NAV_DEFENSE_GUARD, False):
        return 0  # never start a walk inside another walk's defence tick
    try:
        state = client.transport.dispatch("get_state", {})
        entities = get_nearby_entities(client, radius=32, raise_on_error=True)
    except Exception:
        return 0
    here = _point(state.get("position") or state.get("block_position"))
    if here is None or not _quiet(entities, state):
        return 0
    visited = 0
    for x, y, z in wanted_drops(entities, spot, here):
        if not goto(client, int(x // 1), int(y // 1), int(z // 1),
                    timeout=12, check_interval=0.25, tolerance=0.75):
            break
        visited += 1
    if visited:
        print(f"DROPS: collected around a kill ({visited} pickup spot(s))")
    return visited


__all__ = ["WANTED", "collect_kill_drops", "wanted_drops"]
