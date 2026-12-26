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
from dataclasses import dataclass
from math import isfinite
from typing import Any, Callable, Mapping, Sequence

#: Closest each target may be when shot. A creeper walks about four blocks
#: while the bow draws, so it is shot only from ten blocks out and evaded closer.
MIN_RANGE = {
    "skeleton": 4.0, "stray": 4.0, "bogged": 4.0, "pillager": 4.0, "witch": 4.0,
    "creeper": 10.0, "phantom": 3.0,
    "zombie": 4.0, "husk": 4.0, "drowned": 4.0, "zombie_villager": 4.0,
    "spider": 4.0, "cave_spider": 4.0,
    "blaze": 4.0, "ghast": 10.0,
}
_FLYING_RANGED_TARGETS = {"blaze", "ghast"}
MAX_RANGE = 24.0
MIN_HEALTH = 14.0
MIN_ARMOR = 4
#: More hostiles than this within ``CROWD_RADIUS`` means evade instead.
MAX_NEARBY = 2
CROWD_RADIUS = 16.0
MAX_ARROWS_PER_TARGET = 6
MAX_SHOTS_WITHOUT_PROGRESS = 2
#: How long to wait for the bow release and the arrow's flight.
RELEASE_WAIT = 2.5
FLIGHT_WAIT = 0.6
_SHOTS = "_ranged_defense_shots"


@dataclass
class _ShotHistory:
    attempted: int = 0
    without_progress: int = 0


def _shots(client: Any) -> dict[Any, _ShotHistory]:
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
    if state.get("eyes_in_water") or state.get("is_in_water"):
        return "underwater"
    if float(state.get("health", 0) or 0) < MIN_HEALTH:
        return "health too low"
    if int(state.get("armor_count", 0) or 0) < MIN_ARMOR:
        return "armour incomplete"
    nearby = sum(1 for a in assessments
                 if a.distance <= CROWD_RADIUS and a.entity_type not in _PROJECTILE_TYPES)
    if nearby > MAX_NEARBY:
        return "too many hostiles"
    if primary.entity_type in _FLYING_RANGED_TARGETS and any(
        threat is not primary and threat.distance <= CROWD_RADIUS for threat in assessments
    ):
        return "flying target is not isolated"
    return ""


def _observed_health(entity: Mapping[str, Any]) -> float | None:
    health = entity.get("health")
    if type(health) not in (int, float) or not isfinite(health) or health < 0:
        return None
    return float(health)


def _shot_outcome(
    client: Any, target: Mapping[str, Any]
) -> tuple[str, Mapping[str, Any] | None]:
    """Classify evidence from a post-shot observation of the same target."""
    from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    try:
        response = client.transport.dispatch("get_entities", {"radius": 48})
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return "unknown", None
    if not isinstance(response, Mapping) or response.get("error"):
        return "unknown", None
    entities = response.get("entities")
    skipped = response.get("skipped_count")
    if (
        not isinstance(entities, list)
        or type(skipped) is not int
        or skipped != 0
        or response.get("serialization_errors")
        or response.get("count", len(entities)) != len(entities)
        or any(not isinstance(entity, Mapping) or entity.get("id") is None
               for entity in entities)
    ):
        return "unknown", None
    uuid = target.get("uuid")
    for entity in entities:
        if entity.get("id") != target["id"]:
            continue
        if uuid and entity.get("uuid") != uuid:
            continue
        before, after = _observed_health(target), _observed_health(entity)
        if after is None:
            return "unknown", entity
        if after == 0:
            return "target_dead", entity
        if before is None:
            return "unknown", entity
        return ("damage_observed" if after < before else "no_damage"), entity
    return "target_disappeared", None


def _await_hit(client: Any, sleep: Callable[[float], None]) -> bool:
    from .combat_ranged import ranged_attack_in_flight

    waited = 0.0
    while ranged_attack_in_flight(client) and waited < RELEASE_WAIT:
        sleep(0.1)
        waited += 0.1
    if ranged_attack_in_flight(client):
        return False
    sleep(FLIGHT_WAIT)
    return True


def shoot_instead_of_evading(
    client: Any,
    decision: Any,
    assessments: Sequence[Any],
    state: Mapping[str, Any],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Fire one arrow at the evade target; True when the tick was spent shooting."""
    return try_ranged_defense(client, decision, assessments, state, sleep=sleep) is True


def try_ranged_defense(
    client: Any,
    decision: Any,
    assessments: Sequence[Any],
    state: Mapping[str, Any],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> bool | None:
    """Report dispatched (True), preflight refusal (False), or uncertain (None)."""
    from .combat_telemetry import record_combat_action
    from .combat_ranged import fire_best_ranged_attack, ranged_loadout_ready
    from .kill_drops import collect_kill_drops

    primary = getattr(decision, "primary", None)
    if primary is None or shot_allowed(primary, assessments, state):
        return False
    target = primary.entity
    target_id = target.get("id")
    if target_id is None or _observed_health(target) == 0:
        return False
    target_key = target.get("uuid") or target_id
    shots = _shots(client)
    history = shots.get(target_key) or _ShotHistory()
    if (history.attempted >= MAX_ARROWS_PER_TARGET
            or history.without_progress >= MAX_SHOTS_WITHOUT_PROGRESS):
        return False
    if not ranged_loadout_ready(client):
        return False
    shots[target_key] = history
    history.attempted += 1
    if not fire_best_ranged_attack(client, target):
        history.without_progress += 1
        return None
    print(f"DEFENSE: shot {primary.entity_type} at {primary.distance:.1f}m "
          f"(attempt {history.attempted}/{MAX_ARROWS_PER_TARGET})")
    outcome, observed = (
        _shot_outcome(client, target) if _await_hit(client, sleep) else ("unknown", None)
    )
    record_combat_action(client, "ranged_attack_observation", outcome=outcome,
                         target=target, observed_health=_observed_health(observed or {}))
    if outcome == "target_dead":
        shots.pop(target_key, None)
        print(f"DEFENSE: observed {primary.entity_type} dead after shooting")
        if primary.entity_type not in _FLYING_RANGED_TARGETS:
            collect_kill_drops(client, (observed or {}).get("position") or target.get("position") or {})
    elif outcome == "damage_observed":
        history.without_progress = 0
    else:
        history.without_progress += 1
    return True


def shoot_from_here(
    client: Any,
    target: Mapping[str, Any],
    state: Mapping[str, Any],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Open on a hunted target with arrows from where the bot stands.

    Never moves the bot. Fires at most ``MAX_ARROWS_PER_TARGET`` arrows and
    stops after ``MAX_SHOTS_WITHOUT_PROGRESS`` shots with no observed damage,
    or as soon as health, range or line of sight no longer allow a shot.
    Returns True only when the target was observed dead.
    """
    from .combat_ranged import fire_best_ranged_attack, ranged_loadout_ready
    from .combat_telemetry import record_combat_action
    from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    entity_type = str(target.get("type") or "").split(":")[-1]
    floor = MIN_RANGE.get(entity_type)
    if floor is None or target.get("id") is None or not ranged_loadout_ready(client):
        return False
    current, current_state = dict(target), state
    without_progress = 0
    for fired in range(1, MAX_ARROWS_PER_TARGET + 1):
        distance = current.get("distance")
        if (type(distance) not in (int, float) or not floor <= distance <= MAX_RANGE
                or current.get("can_see_player") is not True
                or float(current_state.get("health", 0) or 0) < MIN_HEALTH
                or int(current_state.get("armor_count", 0) or 0) < MIN_ARMOR):
            return False
        if not fire_best_ranged_attack(client, current):
            return False
        print(f"HUNT: shot {entity_type} at {float(distance):.1f}m from cover "
              f"(arrow {fired}/{MAX_ARROWS_PER_TARGET})")
        outcome, observed = _shot_outcome(client, current) if _await_hit(client, sleep) else ("unknown", None)
        record_combat_action(client, "ranged_attack_observation", outcome=outcome,
                             target=current, observed_health=_observed_health(observed or {}))
        if outcome == "target_dead":
            return True
        if outcome == "damage_observed":
            without_progress = 0
        else:
            without_progress += 1
        if observed is None or without_progress >= MAX_SHOTS_WITHOUT_PROGRESS:
            return False
        current = dict(observed)
        try:
            current_state = client.transport.dispatch("get_state", {}) or {}
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            return False
    return False


def open_hunt_with_arrows(client: Any, target: Mapping[str, Any], state: Mapping[str, Any],
                          purpose: str) -> bool:
    """Arrows first in a blaze hunt, so a blaze does not pull the bot into the open."""
    if purpose != "hostile_hunt" or "blaze" not in str(target.get("type") or ""):
        return False
    return shoot_from_here(client, target, state)


__all__ = [
    "MAX_ARROWS_PER_TARGET", "MIN_RANGE", "open_hunt_with_arrows", "shoot_from_here",
    "shoot_instead_of_evading", "shot_allowed", "try_ranged_defense",
]
