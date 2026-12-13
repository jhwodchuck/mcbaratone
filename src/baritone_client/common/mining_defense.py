"""Keep background defense from leaving the tunnel for a distant hidden mob."""

import math

from ..inventory_evidence import _carried_slots
from .airborne_threat_confirmation import _complete, _vector
from .combat_loadout import choose_best_weapon
from .defense import DefenseDecision, DefenseMode
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .tunnel_work import active


def mining_alert(client, assessments, snapshot, health, armor_count):
    """Watch a lone hidden melee mob outside the miner's own stop radius."""
    if (len(assessments) != 1 or not 16 <= health <= 20 or armor_count < 3
            or not _complete(snapshot) or not active(client)):
        return None
    from .tunnel_miner import HOSTILE_RADIUS

    primary = assessments[0]
    mob, player = primary.entity, snapshot["player"]
    if (mob.get("type") not in {"minecraft:zombie", "minecraft:husk", "minecraft:zombie_villager"}
            or not HOSTILE_RADIUS < primary.distance <= 10
            or mob.get("can_see_player") is not False or mob.get("is_aggressive") is not False
            or any(mob.get(key) is not None for key in ("target_id", "target_type", "target_uuid"))
            or any(mob.get(key, False) is not False for key in ("is_attacking", "angry_at_player", "hostile"))
            or player.get("dimension") != "minecraft:overworld" or player.get("is_dead") is not False
            or player.get("on_fire") is not False or player.get("eyes_in_water") is not False):
        return None
    here, there = _vector(player.get("position")), _vector(mob.get("position"))
    if (not here or not there or math.dist(here, there) <= HOSTILE_RADIUS
            or abs(math.dist(here, there) - primary.distance) > 0.1):
        return None
    # Keep the pick selected during a pending dig. A missing or spent loadout
    # must still take the usual defense path, including any necessary escape.
    try:
        slots = _carried_slots(client.transport.dispatch("get_inventory", {}))
        if not slots or not choose_best_weapon([s for s in slots if s["count"]], primary.entity_type):
            return None
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None
    return DefenseDecision(DefenseMode.ALERT, "hidden melee mob outside mining radius", primary)
