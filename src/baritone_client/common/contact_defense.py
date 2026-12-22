"""Single stationary counterattacks against an observed contact threat."""

import math

from .airborne_threat_confirmation import _complete, _number, _vector
from .defense import assess_threats
from .combat_intent import current_combat_intent, exclude_authorized_threats
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..observability import emit_diagnostic

CONTACT = {"minecraft:spider", "minecraft:cave_spider", "minecraft:zombie", "minecraft:husk"}


def _valid(frame):
    if (not _complete(frame) or frame["radius"] < 16 or frame.get("error")
            or frame.get("serialization_errors") or frame.get("complete") is False
            or frame.get("snapshot_valid") is False or frame.get("success") is False):
        return False
    p = frame["player"]
    return (p.get("dimension") == "minecraft:overworld" and p.get("is_dead") is False
            and p.get("eyes_in_water") is False and p.get("on_fire") is False
            and p.get("is_using_item") is False and p.get("is_blocking") is False
            and p.get("path_calculating") is False
            and p.get("is_on_ground") is True and p.get("is_pathing") is False
            and 0 < (_number(p.get("health")) or 0) <= 20
            and .95 <= (_number(p.get("attack_cooldown")) or 0) <= 1
            and _vector(p.get("position")) is not None)


def _contact(mob, player):
    return (mob.get("type") in CONTACT and mob.get("can_see_player") is True
            and 0 < (_number(mob.get("health")) or 0)
            and 0 <= mob["distance"] <= 2.8
            and abs(math.dist(_vector(player["position"]), _vector(mob["position"])) - mob["distance"]) < .15)


def strike_first(client, frame, target):
    """One opening hit while ready, before a long shield pulse."""
    intent = current_combat_intent(client)
    if (not intent or intent.purpose != "hostile_defense" or not intent.authorizes(target)
            or not _valid(frame) or not _contact(target, frame["player"])):
        return False
    threats = assess_threats(frame["entities"], frame["player"])
    if len(threats) == 1:
        return threats[0].entity["id"] == target["id"]
    from .stationary_defense import stationary_defense_active

    # After a failed escape, take the ready swing against the original mob.
    # Do not extend the exception to a shooter, explosive or unknown threat.
    return (stationary_defense_active(client) and 2 <= len(threats) <= 3
            and any(t.entity is target for t in threats)
            and all(t.entity["type"] in CONTACT and not t.always_evade for t in threats))


def _pair(frame, creeper, attacker):
    if not _valid(frame):
        return None
    player = frame["player"]
    mobs = {e["id"]: e for e in frame["entities"]}
    if len(mobs) != frame["count"]:
        return None
    bomb, target = mobs.get(creeper["id"]), mobs.get(attacker["id"])
    if not bomb or not target or any(
        not old.get("uuid") or old["uuid"] != new.get("uuid") or old["type"] != new["type"]
        for old, new in ((creeper, bomb), (attacker, target))
    ):
        return None
    pos, below = _vector(player["position"]), _vector(bomb["position"])
    if (bomb["type"] != "minecraft:creeper" or bomb.get("can_see_player") is not False
            or bomb.get("is_aggressive") is not False
            or any(bomb.get(k) is not None for k in ("target_id", "target_type", "target_uuid"))
            or any(bomb.get(k, False) is not False for k in ("is_attacking", "angry_at_player", "hostile"))
            or pos[1] - below[1] < 5 or not 5 < bomb["distance"] <= frame["radius"]
            or abs(math.dist(pos, below) - bomb["distance"]) > .15
            or bomb["velocity"]["y"] > .05 or not _contact(target, player)):
        return None
    remaining = assess_threats([e for e in mobs.values() if e is not bomb], player)
    return target if len(remaining) == 1 and remaining[0].entity["id"] == target["id"] else None


def counter_before_relocation(client, primary, assessments):
    """On failed escape, strike once and yield for a new decision. Never chase."""
    from . import combat, combat_melee
    from .combat_action import exclusive_combat_action

    if primary.entity.get("type") != "minecraft:creeper" or len(assessments) != 2:
        return False
    other = next((a.entity for a in assessments if a.entity.get("type") in CONTACT and a.distance <= 2.8), None)
    if not other or not exclude_authorized_threats(client, [a for a in assessments if a.entity is other]):
        return False
    with exclusive_combat_action(client, blocking=False) as owned:
        if not owned:
            return False
        frame = combat._get_combat_snapshot(client)
        if frame:
            combat.ensure_alive(client, frame.get("player", {}))
        target = _pair(frame, primary.entity, other)
        if target is None:
            emit_diagnostic("contact_defense", outcome="unverified", target_id=other.get("id"))
            return False
        runtime = combat._defense_runtime(client)
        if runtime.contact_counter_used:
            emit_diagnostic("contact_defense", outcome="already_used", target_id=target["id"])
            return False
        runtime.contact_counter_used = True
        try:
            result = combat_melee.execute_melee_strike(client, target, frame["player"])
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            emit_diagnostic("contact_defense", outcome="strike_error", error_type=type(exc).__name__)
            return False
        hit = isinstance(result, dict) and result.get("attacked") is True
        emit_diagnostic("contact_defense", outcome="swing" if hit else "declined",
                        target_id=target["id"], mob=target["type"], health=frame["player"]["health"],
                        distance=target["distance"], primary_distance=primary.distance)
        return hit
