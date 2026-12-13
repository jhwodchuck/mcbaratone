"""Shoot a threat the defence would otherwise flee, when that is safe.

Skeletons, creepers and phantoms were evade-only: A1 ran from them about 590
times in one day (2026-12-12/13) and creepers alone ended 18 mining trips.
Its bow code already existed but only fired inside melee fights that these
mobs never start. A bow lets the bot answer from where it stands: a creeper
can die before it reaches fuse range, and a skeleton trades arrows with a
player in full iron instead of driving it off.

This never replaces evasion on a weak or crowded footing. The bot needs
health, a full armour set, a bow and arrows, a clear line of sight, and at
most two threats close by. Each target gets a bounded number of arrows; after
that the ordinary evade runs again. A target that dies leaves its drops for
``kill_drops`` to collect while the area is still quiet.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Mapping, Sequence

#: Closest each target may be when shot. A creeper walks about four blocks
#: while the bow draws, so it is shot only from ten blocks out and evaded closer.
MIN_RANGE = {
    "skeleton": 4.0, "stray": 4.0, "bogged": 4.0, "pillager": 4.0, "witch": 4.0,
    "creeper": 10.0, "phantom": 3.0,
    "zombie": 4.0, "husk": 4.0, "drowned": 4.0, "zombie_villager": 4.0,
    "spider": 4.0, "cave_spider": 4.0,
}
MAX_RANGE = 24.0
MIN_HEALTH = 14.0
MIN_ARMOR = 4
#: More hostiles than this within ``CROWD_RADIUS`` means evade instead.
MAX_NEARBY = 2
CROWD_RADIUS = 16.0
MAX_ARROWS_PER_TARGET = 6
#: How long to wait for the bow release and the arrow's flight.
RELEASE_WAIT = 2.5
FLIGHT_WAIT = 0.6
_SHOTS = "_ranged_defense_shots"


def _shots(client: Any) -> dict:
    shots = getattr(client, _SHOTS, None)
    if not isinstance(shots, dict):
        shots = {}
        setattr(client, _SHOTS, shots)
    return shots


def shot_allowed(primary: Any, assessments: Sequence[Any], state: Mapping[str, Any]) -> str:
    """Why this target may not be shot now, or "" when it may."""
    from .defense import _PROJECTILE_TYPES

    floor = MIN_RANGE.get(primary.entity_type)
    if floor is None:
        return "not a bow target"
    if not floor <= primary.distance <= MAX_RANGE:
        return "out of bow range"
    if primary.entity.get("can_see_player") is not True:
        return "no line of sight"
    if float(state.get("health", 0) or 0) < MIN_HEALTH:
        return "health too low"
    if int(state.get("armor_count", 0) or 0) < MIN_ARMOR:
        return "armour incomplete"
    nearby = sum(1 for a in assessments
                 if a.distance <= CROWD_RADIUS and a.entity_type not in _PROJECTILE_TYPES)
    if nearby > MAX_NEARBY:
        return "too many hostiles"
    return ""


def _target_alive(client: Any, target_id: Any) -> bool:
    """True while the target is still listed with health; unknown counts as alive."""
    from .combat import get_nearby_entities

    try:
        entities = get_nearby_entities(client, radius=48, raise_on_error=True)
    except Exception:
        return True
    for entity in entities:
        if entity.get("id") == target_id:
            return float(entity.get("health", 1) or 0) > 0
    return False


def _await_hit(client: Any, sleep: Callable[[float], None]) -> None:
    from .combat_ranged import ranged_attack_in_flight

    waited = 0.0
    while ranged_attack_in_flight(client) and waited < RELEASE_WAIT:
        sleep(0.1)
        waited += 0.1
    sleep(FLIGHT_WAIT)


def shoot_instead_of_evading(
    client: Any,
    decision: Any,
    assessments: Sequence[Any],
    state: Mapping[str, Any],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Fire one arrow at the evade target; True when the tick was spent shooting."""
    from .combat_ranged import fire_best_ranged_attack, ranged_loadout_ready
    from .kill_drops import collect_kill_drops

    primary = getattr(decision, "primary", None)
    if primary is None or shot_allowed(primary, assessments, state):
        return False
    target_id = primary.entity.get("id")
    shots = _shots(client)
    if shots.get(target_id, 0) >= MAX_ARROWS_PER_TARGET:
        return False
    if not ranged_loadout_ready(client):
        return False
    if not fire_best_ranged_attack(client, primary.entity):
        return False
    shots[target_id] = shots.get(target_id, 0) + 1
    print(f"DEFENSE: shot {primary.entity_type} at {primary.distance:.1f}m "
          f"(arrow {shots[target_id]}/{MAX_ARROWS_PER_TARGET})")
    _await_hit(client, sleep)
    if not _target_alive(client, target_id):
        shots.pop(target_id, None)
        print(f"DEFENSE: {primary.entity_type} gone after a bow hit")
        collect_kill_drops(client, primary.entity.get("position") or {})
    return True


__all__ = ["MAX_ARROWS_PER_TARGET", "MIN_RANGE", "shoot_instead_of_evading", "shot_allowed"]
