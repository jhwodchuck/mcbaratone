"""Stationary Enderman combat. Only a dead target can trigger a short loot walk."""

import math
import time

from ..inventory_evidence import carried_output_capacity, inventory_counts, observed_free_slots
from . import combat_loadout, combat_telemetry, navigation, pearl_shelter
from .combat_action import exclusive_combat_action
from .defense import assess_threats
from .path_lighting import _read
from .tasks import (IncrementalProgressRequired, PacingHoldRequired, PlayerDeathDetected,
                    ProgressRecoveryRequired, SurvivalRecoveryRequired)
from .tunnel_travel_defense import _finite_vector, _numeric

_END = "minecraft:enderman"
_PEARL = "minecraft:ender_pearl"
_ITEM = "minecraft:item"
_INTERRUPTS = (PlayerDeathDetected, SurvivalRecoveryRequired, ProgressRecoveryRequired,
               PacingHoldRequired, IncrementalProgressRequired)
_AIR = {"minecraft:air", "minecraft:cave_air"}


def _frame(client, radius=32):
    data = _read(client, "get_combat_snapshot", radius=radius)
    entities = data["entities"]
    if (type(data["snapshot_version"]) is not int or data["snapshot_version"] != 1 or type(data["tick"]) is not int or data["tick"] < 0
            or type(data["skipped_count"]) is not int or data["radius"] != radius or data["skipped_count"] != 0 or data.get("serialization_errors")
            or not isinstance(entities, list) or type(data["count"]) is not int or data["count"] != len(entities)):
        raise ValueError("incomplete combat snapshot")
    if _finite_vector(data["player"]["position"]) is None:
        raise ValueError("missing player")
    seen = set()
    for row in entities:
        if (type(row["id"]) is not int or row["id"] in seen or not isinstance(row["type"], str)
                or not row["type"] or not isinstance(row["uuid"], str) or not row["uuid"]
                or _finite_vector(row["position"]) is None or _numeric(row["distance"]) is None
                or not 0 <= row["distance"] <= radius or type(row["is_living"]) is not bool):
            raise ValueError("invalid entity")
        seen.add(row["id"])
        if row["type"] == _END and (not row["is_living"] or _numeric(row["health"]) is None
                                    or not 0 <= row["health"] <= 40
                                    or type(row["can_see_player"]) is not bool):
            raise ValueError("unverified Enderman")
    return data["player"], entities


def _in_reach(player, entity):
    # Vanilla entity interaction range is 3 m from the eye to the hitbox,
    # not between feet. An Enderman is 0.6 m wide and 2.9 m tall.
    px, py, pz = _finite_vector(player["position"])
    x, y, z = _finite_vector(entity["position"])
    dy = max(0, y - (py + 1.62), py + 1.62 - (y + 2.9))
    return math.hypot(max(0, abs(px - x) - .3), dy, max(0, abs(pz - z) - .3)) <= 3


def targets(client, radius=32):
    """Visible living vanilla Endermen only. An unreadable scan is not an empty one."""
    try:
        player, entities = _frame(client, radius)
        return sorted((e for e in entities if e["type"] == _END and e["health"] > 0
                       and (e["can_see_player"] or _in_reach(player, e))), key=lambda e: e["distance"])
    except _INTERRUPTS:
        raise
    except Exception:
        return None


def _safe(player, entities):
    return (player["dimension"] == "minecraft:overworld" and player["is_dead"] is False
            and 16 <= player["health"] <= 20 and 12 <= player["food_level"] <= 20 and player["screen"] == "none"
            and player["eyes_in_water"] is False and player["on_fire"] is False
            and not any(e["type"] == "minecraft:player" and e["distance"] <= 8 for e in entities)
            and not any(threat.distance <= 16 or threat.closing_speed > .1
                        or threat.entity.get("is_aggressive") is True
                        or threat.entity.get("owner_id") is not None
                        or (threat.style.value == "ranged" and threat.entity.get("can_see_player"))
                        for threat in assess_threats(entities, player)))


def _cell(row):
    return tuple(map(math.floor, _finite_vector(row["position"])))


def _inventory(client):
    inventory = _read(client, "get_inventory")
    if observed_free_slots(inventory) is None:
        raise ValueError("incomplete inventory")
    return inventory_counts(inventory).get(_PEARL, 0), carried_output_capacity(inventory, _PEARL, 16)


def _clear_path(client, center, goal):
    """Require a flat clear rectangle, including both possible diagonal step orders."""
    if center[1] != goal[1] or math.dist(center, goal) > 3.6:
        return False
    for x in range(min(center[0], goal[0]), max(center[0], goal[0]) + 1):
        for z in range(min(center[2], goal[2]), max(center[2], goal[2]) + 1):
            for dy in (-1, 0, 1):
                block = _read(client, "get_block", x=x, y=center[1] + dy, z=z)
                if block.get("loaded") is not True or block["id"] not in (pearl_shelter.SOLID if dy == -1 else _AIR):
                    return False
    return True


def _collect(client, center, dead, old_items, before, hunt):
    # The bridge only exposes dropped entity type. Never infer loot from a model or XP.
    time.sleep(0.65)
    if _inventory(client)[0] > before:
        return "gained"
    player, entities = _frame(client)
    drops = [e for e in entities if e["type"] == _ITEM and e["uuid"] not in old_items
             and math.dist(_finite_vector(dead["position"]), _finite_vector(e["position"])) <= 1.5]
    if not drops or _cell(player) != center:
        return "confirmed_kill"
    goal = _cell(min(drops, key=lambda e: e["distance"]))
    if not _clear_path(client, center, goal):
        return "confirmed_kill"

    def guard(state):
        if not all(min(a, b) <= c <= max(a, b) for a, b, c in zip(center, goal, _cell(state))):
            return False
        live, nearby = _frame(client)
        others = [e for e in nearby if e["uuid"] != dead["uuid"] or e.get("health") != 0]
        return _safe(live, others) and not any(e["type"] == _END and e["distance"] < 8 for e in others)

    def walk(cell):
        return navigation.goto(client, *cell, timeout=4, tolerance=0.5, check_interval=0.2,
                               on_defense=lambda: False, route_guard=guard)

    if not guard(player):
        return "unsafe"
    with pearl_shelter.movement_guard(client):
        client._last_navigation_outcome = None
        if not walk(goal):
            if getattr(client, "_last_navigation_outcome", None) in ("stalled", "timeout"):
                walk(center)
            return "unsafe"
        time.sleep(0.4)
        if not walk(center) or not pearl_shelter.covered(client, center):
            return "unsafe"
    gained = _inventory(client)[0] > before
    if hunt:
        hunt.record("pickup", position=list(goal), success=gained)
    return "gained" if gained else "confirmed_kill"


def _fight(client, entity, center, hunt):
    before, space = _inventory(client)
    if not space:
        return "pack_full"
    if not combat_loadout.equip_best_weapon(client, _END):
        return "no_weapon"
    deadline = time.monotonic() + 24
    attacks = 0
    old_items = None
    gazes = 0
    for _ in range(120):
        if time.monotonic() >= deadline:
            break
        if not pearl_shelter.covered(client, center):
            return "unsafe"
        player, rows = _frame(client)
        match = next((e for e in rows if e["id"] == entity["id"] and e["uuid"] == entity["uuid"]
                      and e["type"] == _END), None)
        if match is None:
            return "lost"
        others = [e for e in rows if e is not match]
        if (not _safe(player, others) or _cell(player) != center or not player["is_on_ground"]
                or player["is_pathing"] or player["path_calculating"] or player["is_using_item"]
                or not player["main_hand"].endswith(("_sword", "_axe"))):
            return "unsafe"
        if match["health"] == 0:
            if not attacks:
                return "lost"
            return _collect(client, center, match, old_items, before, hunt)
        if old_items is None:
            old_items = {e["uuid"] for e in rows if e["type"] == _ITEM}
        if not _in_reach(player, match):
            # Sustained staring freezes an angry Enderman. Break eye contact
            # after the initial look to let it walk to the edge of the canopy.
            if gazes == 3:
                _read(client, "look_at", x=center[0] + .5, y=center[1], z=center[2] + .5)
            if gazes >= 3:
                gazes += 1
                time.sleep(0.2)
                continue
            if gazes == 0 and not match["can_see_player"]:
                return "lost"
            x, y, z = _finite_vector(match["position"])
            # EntityTypes.ENDERMAN in 26.2 has an eye height of 2.55 blocks.
            _read(client, "look_at", x=x, y=y + 2.55, z=z)
            gazes += 1
        elif 0.95 <= player["attack_cooldown"] <= 1.0:
            if any(e["is_living"] and e["distance"] <= 6 for e in others):
                return "unsafe"
            # The Java route takes an ID only. Nothing may precede this call
            # after matching the fresh UUID, type and ID in the same snapshot.
            result = _read(client, "attack_entity", entity_id=match["id"], min_cooldown=0.95)
            combat_telemetry.record_melee_attack(client, match, result)
            if result.get("entity_type") != _END or result.get("entity_id") != match["id"]:
                return "unverified"
            if result.get("attacked") is True:
                attacks += 1
            elif result.get("reason") != "cooldown":
                return "unverified"
        time.sleep(0.2)
    return "timeout"


def engage(client, entity, center, *, hunt=None):
    """Never follow a live target. Only confirmed death permits a pickup walk."""
    try:
        if (entity.get("type") != _END or type(entity.get("id")) is not int or not entity.get("uuid")
                or not pearl_shelter.covered(client, center)):
            return "unsafe"
        with exclusive_combat_action(client, blocking=False) as acquired:
            if not acquired:
                return "busy"
            return _fight(client, entity, tuple(center), hunt)
    except _INTERRUPTS:
        raise
    except Exception:
        return "unverified"
