"""Keep mine defense within reach and shield when terrain prevents escape."""

import math

from . import combat_telemetry, tunnel_work
from .airborne_threat_confirmation import _complete, _number, _vector
from .combat_action import dispatch_held_item_use, exclusive_combat_action
from .combat_loadout import equip_expedition_shield
from .defense import AttackStyle, DefenseDecision, DefenseMode
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .tunnel_travel_defense import _CURRENT_STEP, _player_failure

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


def hold_corridor(client, decision, snapshot, assessments):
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
