"""Keep mine defense within reach and shield when terrain prevents escape."""

import math
import time

from . import combat_telemetry, tunnel_work
from .airborne_threat_confirmation import _complete, _number, _vector
from .combat_action import dispatch_held_item_use, exclusive_combat_action
from .combat_loadout import equip_expedition_shield
from .defense import AttackStyle, DefenseDecision, DefenseMode, assess_threats
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .tunnel_travel_defense import _CURRENT_STEP, _player_failure, _stationary_occluded_creeper

_SHOOTERS = {"skeleton", "stray", "bogged", "pillager"}
_PROJECTILES = {"arrow", "spectral_arrow", "trident"}


def active(client):
    """Include foreground corridor hops and ambient defense on the mining transport."""
    step = _CURRENT_STEP.get()
    return tunnel_work.active(client) or (step is not None and step.client is client)


def incidental(client, snapshot, assessments, target):
    """Pass a single idle ground mob outside the miner's own stop radius."""
    if len(assessments) != 1 or not active(client):
        return False
    from .tunnel_miner import HOSTILE_RADIUS

    primary = assessments[0]
    mob = primary.entity
    if (primary.style is not AttackStyle.MELEE or primary.always_evade
            or mob.get("type") not in {"minecraft:zombie", "minecraft:husk",
                                       "minecraft:zombie_villager", "minecraft:drowned"}
            or target.get("id") != mob.get("id") or target.get("type") != mob.get("type")
            or mob.get("is_aggressive") is not False or type(mob.get("can_see_player")) is not bool
            or any(mob.get(k) is not None for k in ("target_id", "target_type", "target_uuid"))
            or any(mob.get(k, False) is not False for k in ("is_attacking", "angry_at_player", "hostile"))
            or not _complete(snapshot) or snapshot["radius"] < 16 or snapshot.get("error")
            or snapshot.get("serialization_errors") or snapshot.get("complete") is False
            or snapshot.get("snapshot_valid") is False or snapshot.get("success") is False):
        return False
    state = snapshot["player"]
    here = _vector(state.get("position"))
    if (here is None or _vector(state.get("block_position")) != tuple(map(math.floor, here))
            or state.get("dimension") != "minecraft:overworld" or state.get("is_dead") is not False
            or state.get("on_fire") is not False or state.get("eyes_in_water") is not False
            or not 16 <= (_number(state.get("health")) or 0) <= 20
            or not 14 <= (_number(state.get("food_level")) or 0) <= 20
            or not 3 <= (_number(state.get("armor_count")) or 0) <= 4):
        return False
    step = _CURRENT_STEP.get()
    if step is not None and step.client is client:
        if _player_failure(state, step.origin, step.target, step.beyond, step.landing):
            return False
    elif state.get("is_on_ground") is not True:
        return False
    distance = math.dist(here, _vector(mob["position"]))
    vx, vy, vz = _vector(mob["velocity"])
    # The miner's own walking velocity makes even a motionless mob appear to
    # close. Require a stationary mob and reassess before every adjacent hop.
    return (HOSTILE_RADIUS < distance <= snapshot["radius"]
            and HOSTILE_RADIUS < primary.distance <= snapshot["radius"]
            and abs(distance - primary.distance) <= 0.1
            and math.hypot(vx, vz) <= 0.05 and -0.1 <= vy <= 0.05)


def _hidden_creeper(frame, mob_id):
    """Require the corridor's occlusion proof and a complete, slow stair step."""
    from .tunnel_miner import HOSTILE_RADIUS

    if (not _complete(frame) or frame["radius"] != 16 or frame.get("error")
            or frame.get("serialization_errors") or frame.get("complete") is False
            or frame.get("snapshot_valid") is False or frame.get("success") is False):
        return None
    player = frame["player"]
    here = _vector(player.get("position"))
    velocity = _vector(player.get("velocity"))
    fall = _number(player.get("fall_distance"))
    if (not here or not velocity or tuple(map(math.floor, here)) != _vector(player.get("block_position"))
            or type(player.get("entity_id")) is not int or type(player.get("is_on_ground")) is not bool
            or player.get("dimension") != "minecraft:overworld" or player.get("is_dead") is not False
            or player.get("on_fire") is not False or player.get("eyes_in_water") is not False
            or not 16 <= (_number(player.get("health")) or 0) <= 20
            or fall is None or not 0 <= fall <= 1.0 or not -0.7 <= velocity[1] <= 0.6
            or math.hypot(velocity[0], velocity[2]) > 0.65):
        return None
    matches = [e for e in frame["entities"] if e["id"] == mob_id]
    if len(matches) != 1:
        return None
    mob = matches[0]
    if (not _stationary_occluded_creeper(mob, player)
            or any(mob.get(k) is not None for k in ("target_type", "target_uuid"))
            or mob.get("hostile", False) is not False
            or not HOSTILE_RADIUS < mob["distance"] <= frame["radius"]
            or not HOSTILE_RADIUS < math.dist(here, _vector(mob["position"])) <= frame["radius"]
            or any(t.entity is not mob for t in assess_threats(frame["entities"], player))):
        return None
    return mob


def _confirm_occlusion(client, snapshot, primary):
    """Ambient defense has no hop context. Check again before cancelling a walk."""
    if (primary.entity_type != "creeper" or not tunnel_work.active(client)
            or _CURRENT_STEP.get() is not None):
        return False
    try:
        mob = _hidden_creeper(snapshot, primary.entity.get("id"))
        if mob is None:
            return False
        time.sleep(0.06)
        fresh = client.transport.dispatch("get_combat_snapshot", {"radius": 16})
        if not _complete(fresh) or not 0 < fresh["tick"] - snapshot["tick"] <= 10:
            return False
        from .combat import ensure_alive

        player = fresh["player"]
        ensure_alive(client, player)
        seen = _hidden_creeper(fresh, mob["id"])
        old = snapshot["player"]
        return (seen is not None and seen.get("uuid") == mob.get("uuid")
                and player["entity_id"] == old["entity_id"] and player["health"] >= old["health"]
                and math.dist(_vector(old["position"]), _vector(player["position"])) <= 2
                and math.dist(_vector(mob["position"]), _vector(seen["position"])) <= 0.1
                and tunnel_work.active(client))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def hold_corridor(client, decision, snapshot, assessments):
    if (decision.mode is DefenseMode.EVADE and len(assessments) == 1 and decision.primary is not None
            and _confirm_occlusion(client, snapshot, decision.primary)):
        return DefenseDecision(DefenseMode.ALERT, "confirmed hidden creeper outside mining radius", decision.primary)
    if (decision.mode is DefenseMode.ENGAGE and decision.primary is not None
            and incidental(client, snapshot, assessments, decision.primary.entity)):
        return DefenseDecision(DefenseMode.ALERT, "idle melee mob outside mining radius", decision.primary)
    return decision


def _facing_target(primary, assessments):
    if primary.entity_type in _SHOOTERS:
        if primary.distance >= 4.5 and primary.entity.get("can_see_player") is True:
            return primary.entity
    elif primary.entity_type in _PROJECTILES and primary.closing_speed > 0.05:
        owner = primary.entity.get("owner_id")
        for threat in assessments:
            if (owner is not None and threat.entity.get("id") == owner
                    and threat.entity_type in _SHOOTERS | {"drowned"}
                    and threat.entity.get("can_see_player") is True):
                return threat.entity
        return primary.entity
    return None


def _raise_shield(client, target):
    from .combat_melee import SHIELD_HOLD_MS, _verified_shield_hold
    from .combat_ranged import ranged_attack_in_flight

    position = _vector(target.get("position"))
    if position is None:
        return "invalid_position"
    with exclusive_combat_action(client, blocking=False) as owned:
        if not owned or ranged_attack_in_flight(client):
            return "busy"
        if not equip_expedition_shield(client):
            return "shield_unavailable"
        x, y, z = position
        result = client.transport.dispatch("look_at", {"x": x, "y": y + 1.0, "z": z})
        if not isinstance(result, dict) or result.get("error"):
            return "aim_unverified"
        aim = result.get("data", result)
        if not isinstance(aim, dict) or any(_number(aim.get(k)) is None for k in ("yaw", "pitch")):
            return "aim_unverified"
        result = dispatch_held_item_use(client, SHIELD_HOLD_MS, hand="OFF_HAND")
        return "started" if _verified_shield_hold(result) else "unverified"


def shield_if_cornered(client, primary, assessments):
    """One verified pulse after failed escape. Never consume the relocation retry."""
    if not active(client) or getattr(client, "_last_escape_failure_reason", None) != "no_safe_endpoint":
        return
    target = _facing_target(primary, assessments)
    if target is None:
        return
    try:
        outcome = _raise_shield(client, target)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        outcome = "bridge_error"
    combat_telemetry.record_combat_action(
        client, "shield_hold", outcome=outcome, target=target, reason="tunnel_no_safe_endpoint",
    )
