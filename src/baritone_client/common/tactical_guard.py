"""Bounded offhand shield intervention for observed, blockable threats."""

import math
import time

from .combat_action import dispatch_held_item_use, exclusive_combat_action
from .combat_loadout import expedition_shield_status
from .combat_telemetry import record_combat_action
from .defense import AttackStyle, assess_threats, normalize_entity_type
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

GUARD_MS = 900
MIN_HEALTH = 12.0
_GUARD_READY_AT = "_mcbaratone_tactical_guard_ready_at"
_PROJECTILES = {"arrow", "spectral_arrow", "trident"}
_ARCHERS = {"skeleton", "stray", "bogged", "pillager"}
_MELEE = {"zombie", "husk", "drowned", "zombie_villager", "spider", "cave_spider"}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _point(value):
    if not isinstance(value, dict):
        return None
    coordinates = tuple(value.get(axis) for axis in ("x", "y", "z"))
    return coordinates if all(map(_number, coordinates)) else None


def complete_tactical_snapshot(snapshot):
    """Require the bridge's versioned and complete entity observation."""
    if not isinstance(snapshot, dict) or snapshot.get("error"):
        return False
    entities = snapshot.get("entities")
    return (
        type(snapshot.get("snapshot_version")) is int and snapshot["snapshot_version"] == 1
        and all(snapshot.get(flag, True) is True for flag in ("complete", "success", "snapshot_valid"))
        and type(snapshot.get("tick")) is int
        and type(snapshot.get("skipped_count")) is int
        and snapshot["skipped_count"] == 0
        and not snapshot.get("serialization_errors")
        and isinstance(snapshot.get("player"), dict)
        and isinstance(entities, list)
        and type(snapshot.get("count")) is int and snapshot["count"] == len(entities)
        and all(isinstance(entity, dict) and type(entity.get("id")) is int
                for entity in entities)
        and len({entity["id"] for entity in entities}) == len(entities)
    )


def _on_safe_footing(player):
    health = player.get("health")
    armor = player.get("armor_count")
    return (
        _number(health) and health >= MIN_HEALTH
        and type(armor) is int and armor >= 2
        and player.get("is_on_ground") is True
        and player.get("is_using_item") is False
        and not any(player.get(flag) for flag in ("is_dead", "on_fire", "eyes_in_water"))
        and isinstance(player.get("dimension"), str)
        and _point(player.get("position")) is not None
    )


def identified_player(player):
    world = player.get("world_identity")
    dimension = player.get("dimension")
    uuid = player.get("entity_uuid")
    if (not isinstance(dimension, str) or not dimension or not isinstance(uuid, str) or not uuid
            or not isinstance(world, dict) or type(world.get("version")) is not int
            or world["version"] != 1 or world.get("dimension_context") != dimension):
        return False
    if world.get("scope") == "multiplayer":
        return isinstance(world.get("server_address"), str) and bool(world["server_address"].strip())
    return world.get("scope") == "singleplayer" and type(world.get("seed")) is int


def _player_scope(player):
    world = player.get("world_identity")
    uuid = player.get("entity_uuid")
    entity_id = player.get("entity_id")
    dimension = player.get("dimension")
    if not identified_player(player) or type(entity_id) is not int:
        return None
    return dimension, world, uuid, entity_id


def _intercepting_projectile(entity, player, owner=None):
    owner_id = entity.get("owner_id")
    owner_type = normalize_entity_type(entity.get("owner_type"))
    position = _point(entity.get("position"))
    velocity = _point(entity.get("velocity"))
    feet = _point(player.get("position"))
    allowed_owners = {"drowned"} if normalize_entity_type(entity.get("type")) == "trident" else _ARCHERS
    if (
        owner_id is None or owner_type not in allowed_owners
        or owner_id == player.get("entity_id", player.get("player_id"))
        or (owner is not None and owner_id != owner)
        or position is None or velocity is None or feet is None
    ):
        return False
    toward = (feet[0] - position[0], feet[1] + 0.9 - position[1], feet[2] - position[2])
    speed_squared = sum(step * step for step in velocity)
    if speed_squared < 0.04:
        return False
    ticks = sum(gap * step for gap, step in zip(toward, velocity)) / speed_squared
    # Shields take several ticks to activate. Only cover a volley whose
    # predicted arrival is inside the hold, allowing for aim/dispatch delay.
    return 7 <= ticks <= 15 and math.dist(toward, tuple(v * ticks for v in velocity)) <= 0.8


def _choose_guard(primary, assessments, player):
    if not _on_safe_footing(player):
        return None
    owner = primary.entity.get("id") if primary.entity_type in _ARCHERS else None
    projectiles = [
        a for a in assessments
        if a.entity_type in _PROJECTILES
        and (owner is not None or a.entity.get("id") == primary.entity.get("id"))
        and _intercepting_projectile(a.entity, player, owner)
    ]
    if primary.entity_type in _PROJECTILES | _ARCHERS:
        if len(projectiles) != 1:
            return None
        target = projectiles[0]
    elif (primary.entity_type in _MELEE and primary.distance <= 3
          and primary.entity.get("is_aggressive") is True
          and primary.entity.get("can_see_player") is True):
        target = primary
    else:
        return None
    return target if not _other_danger(assessments, target.entity["id"]) else None


def _other_danger(assessments, target_id):
    return any(a.entity.get("id") != target_id and (
        a.style in (AttackStyle.BOSS, AttackStyle.EXPLOSIVE)
        or a.distance <= 5
        or (a.entity_type in _PROJECTILES and a.distance <= 16)
    ) for a in assessments)


def _matching_primary(primary, assessments):
    uuid = primary.entity.get("uuid")
    return next((a for a in assessments if a.entity.get("id") == primary.entity.get("id")
                 and a.entity_type == primary.entity_type
                 and (not uuid or a.entity.get("uuid") == uuid)), None)


def try_shield_guard(client, decision, assessments, state, snapshot) -> bool | None:
    """Report verified intervention, clean refusal, or unverified attempted action."""
    from .combat import ensure_alive
    from .combat_melee import _verified_shield_hold

    primary = decision.primary
    transport = client.transport
    scope = _player_scope(state)
    if (
        primary is None or scope is None or not complete_tactical_snapshot(snapshot)
        or _player_scope(snapshot["player"]) != scope
        or not _choose_guard(primary, assessments, state)
        or time.monotonic() < getattr(transport, _GUARD_READY_AT, 0.0)
    ):
        return False
    attempted = False
    try:
        with exclusive_combat_action(client, blocking=False) as acquired:
            if not acquired or time.monotonic() < getattr(transport, _GUARD_READY_AT, 0.0):
                return False
            shield = expedition_shield_status(client)
            if shield is None or not shield[0]:
                return False
            fresh = transport.dispatch("get_combat_snapshot", {"radius": 24})
            if not complete_tactical_snapshot(fresh) or fresh["tick"] < snapshot["tick"]:
                return False
            player = fresh["player"]
            ensure_alive(client, player)
            if _player_scope(player) != scope:
                return False
            threats = assess_threats(fresh["entities"], player)
            current = _matching_primary(primary, threats)
            target = _choose_guard(current, threats, player) if current else None
            point = _point(target.entity.get("position")) if target else None
            if point is None:
                return False
            setattr(transport, _GUARD_READY_AT, time.monotonic() + 2.5)
            attempted = True
            faced = transport.dispatch("look_at", {
                "x": point[0], "y": point[1] + (0.9 if target.entity_type in _MELEE else 0),
                "z": point[2],
            })
            if not isinstance(faced, dict) or faced.get("error"):
                return None
            angles = faced.get("data", faced)
            if not isinstance(angles, dict) or not all(_number(angles.get(axis)) for axis in ("yaw", "pitch")):
                return None
            result = dispatch_held_item_use(client, GUARD_MS, hand="OFF_HAND")
            after = transport.dispatch("get_combat_snapshot", {"radius": 24})
            complete = complete_tactical_snapshot(after) and after["tick"] > fresh["tick"]
            observed = after.get("player") if isinstance(after, dict) else None
            if isinstance(observed, dict):
                ensure_alive(client, observed)
            safe = (
                complete and _on_safe_footing(observed)
                and _player_scope(observed) == scope
                and observed["health"] >= player["health"]
                and not _other_danger(assess_threats(after["entities"], observed), target.entity["id"])
            )
            verified = _verified_shield_hold(result) and safe
            record_combat_action(client, "tactical_shield_guard",
                                 outcome="verified_intervention" if verified else "unverified",
                                 target=target.entity)
            return True if verified else None
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        record_combat_action(client, "tactical_shield_guard", outcome="error",
                             target=primary.entity, error=str(exc))
        return None if attempted else False
