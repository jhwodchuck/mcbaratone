"""Keep a short downward step from turning a separated cave mob into a pursuit."""

import math

from .airborne_threat_confirmation import _complete, _eligible, _number, _vector
from .defense import DefenseDecision, DefenseMode, assess_threats
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired


# Full cubes only. Unknowns, voids, foliage and partial blocks prove nothing.
_SOLID = frozenset("minecraft:" + name for name in (
    "stone", "deepslate", "dirt", "grass_block", "cobblestone", "granite",
    "diorite", "andesite", "tuff", "calcite", "bedrock",
))


def _separated(frame, mob):
    player = frame["player"]
    pos = _vector(player.get("position"))
    block = _vector(player.get("block_position"))
    target = _vector(mob.get("position"))
    if not pos or not target or not block or tuple(map(math.floor, pos)) != block:
        return False
    return (
        player.get("dimension") == "minecraft:overworld"
        and player.get("is_dead") is False and player.get("on_fire") is False
        and player.get("eyes_in_water") is False and player.get("is_pathing") is True
        and (_number(player.get("health")) or 0) >= 16
        and pos[1] - target[1] >= 10
        and math.hypot(pos[0] - target[0], pos[2] - target[2]) <= 5
        and 10 < mob["distance"] <= frame["radius"]
        and abs(math.dist(pos, target) - mob["distance"]) < 0.1
        and mob.get("type") == "minecraft:creeper"
        and mob.get("can_see_player") is False and mob.get("is_aggressive") is False
        and all(mob.get(key) is None for key in ("target_id", "target_uuid", "target_type"))
        and all(mob.get(key, False) is False for key in ("is_attacking", "angry_at_player", "hostile"))
        and math.hypot(*_vector(mob.get("velocity"))) <= 0.05
    )


def _barrier(view, first, second, below):
    """Require a broad floor plus double thickness across the direct approach.

    On stairs a layer above the floor can be open on the downhill side.
    Check the full rectangle to the mob at both heights, requiring the
    additional margin around the moving player at one of those heights.
    """
    cells = {}
    for voxel in view["voxels"]:
        cell = tuple(voxel[k] for k in ("x", "y", "z"))
        if any(type(v) is not int for v in cell) or cell in cells:
            return False
        cells[cell] = voxel["id"]
    x, y, z = first
    a, b, c = second
    u, _, w = below
    if max(abs(x - a), abs(z - c), abs(y - b)) > 3:
        return False
    for top in range(min(y, b) - 1, max(y, b) - 5, -1):
        layers = (top, top - 1)
        if not all(cells.get((i, j, k)) in _SOLID
                   for i in range(min(x, a, u), max(x, a, u) + 1)
                   for k in range(min(z, c, w), max(z, c, w) + 1) for j in layers):
            continue
        if any(all(cells.get((i, j, k)) in _SOLID
                   for i in range(min(x, a) - 1, max(x, a) + 2)
                   for k in range(min(z, c) - 1, max(z, c) + 2)) for j in layers):
            return True
    return False


def check_buried_creeper(client, decision, snapshot, assessments):
    """Recheck before cancel. Do not substitute a general distance exemption."""
    if decision.mode is not DefenseMode.EVADE or decision.primary is None:
        return decision
    try:
        mob = decision.primary.entity
        if not _eligible(snapshot, decision.primary, assessments) or not _separated(snapshot, mob):
            return decision
        view = client.transport.dispatch("get_view", {"radius": 5})
        fresh = client.transport.dispatch("get_combat_snapshot", {"radius": snapshot["radius"]})
        if (not _complete(fresh) or fresh["radius"] != snapshot["radius"]
                or not 0 < fresh["tick"] - snapshot["tick"] <= 10):
            return decision
        matches = [e for e in fresh["entities"] if e["id"] == mob["id"]]
        if len(matches) != 1 or not _separated(fresh, matches[0]):
            return decision
        player = fresh["player"]
        velocity = _vector(player.get("velocity"))
        if (type(player.get("entity_id")) is not int or player["entity_id"] != snapshot["player"]["entity_id"]
                or not velocity or not isinstance(player.get("is_on_ground"), bool)
                or not 0 <= _number(player.get("fall_distance")) <= 1.25
                or abs(velocity[1]) > 0.8 or math.hypot(velocity[0], velocity[2]) > 0.65
                or player["health"] < snapshot["player"]["health"]
                or math.dist(_vector(mob["position"]), _vector(matches[0]["position"])) > 0.1
                or any(t.entity is not matches[0] for t in assess_threats(fresh["entities"], player))):
            return decision
        positions = [tuple(map(math.floor, _vector(p["position"]))) for p in (snapshot["player"], player)]
        if _barrier(view, *positions, tuple(map(math.floor, _vector(mob["position"])))):
            return DefenseDecision(DefenseMode.ALERT, "stationary creeper below verified solid layers",
                                   decision.primary)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        pass  # Retain the original decision on any incomplete evidence.
    return decision
