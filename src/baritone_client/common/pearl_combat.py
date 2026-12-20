"""Stationary Enderman combat. Short loot walks require a fresh nearby drop."""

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
_WATCH_RADIUS = 60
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
    uuids = set()
    for row in entities:
        if (type(row["id"]) is not int or row["id"] in seen or not isinstance(row["type"], str)
                or not row["type"] or not isinstance(row["uuid"], str) or not row["uuid"] or row["uuid"] in uuids
                or _finite_vector(row["position"]) is None or _numeric(row["distance"]) is None
                or not 0 <= row["distance"] <= radius or type(row["is_living"]) is not bool):
            raise ValueError("invalid entity")
        seen.add(row["id"])
        uuids.add(row["uuid"])
        if row["type"] == _ITEM and row["is_living"]:
            raise ValueError("invalid drop")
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


def scan_targets(client, radius=_WATCH_RADIUS):
    """Return living and eligible Endermen from the same verified observation."""
    try:
        player, entities = _frame(client, radius)
        living = [e for e in entities if e["type"] == _END and e["health"] > 0]
        eligible = sorted((e for e in living if e["can_see_player"] or _in_reach(player, e)),
                          key=lambda e: e["distance"])
        return living, eligible
    except _INTERRUPTS:
        raise
    except Exception:
        return None


def targets(client, radius=_WATCH_RADIUS):
    """An unreadable scan is not an empty one."""
    scan = scan_targets(client, radius)
    return scan[1] if scan is not None else None


def _safe(player, entities):
    return (player["dimension"] == "minecraft:overworld" and player["is_dead"] is False
            and player.get("is_using_item") is False and player.get("has_gui") is False
            and 16 <= player["health"] <= 20 and 12 <= player["food_level"] <= 20 and player["screen"] == "none"
            and player["eyes_in_water"] is False and player["on_fire"] is False
            and not any(e["type"] == "minecraft:player" and e["distance"] <= 8 for e in entities)
            and not any(threat.distance <= 16 or threat.closing_speed > .1
                        or threat.entity.get("is_aggressive") is True
                        or threat.entity.get("owner_id") is not None
                        or (threat.style.value == "ranged" and threat.entity.get("can_see_player"))
                        for threat in assess_threats(entities, player)
                        if threat.distance <= 32 or threat.entity.get("is_aggressive") is True))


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


def _collect(client, center, target, old_items, before, hunt):
    # ItemEntity has a UUID and position but no stack ID on this bridge.
    # Never equate a disappearing target, dropped item or swing with a kill.
    confirmed = target["health"] == 0
    no_gain = "confirmed_kill" if confirmed else "lost"
    success = "gained" if confirmed else "pickup_unconfirmed_kill"

    def finish(reason, outcome, position=center):
        if hunt:
            hunt.record("loot_check", reason=reason, mob_id=target["id"], position=list(position),
                        success=outcome == success)
        return outcome

    time.sleep(0.65)
    count, space = _inventory(client)
    if count > before:
        return finish("already_collected", success)
    if not space:
        return finish("pack_full", "pack_full")

    def safe(live, nearby):
        others = [e for e in nearby if not (e["uuid"] == target["uuid"] and e["type"] == _END
                                            and e["health"] == 0)]
        return (_safe(live, others) and not any(e["type"] == _END and
                (e["uuid"] == target["uuid"] or e["distance"] < 8) for e in others))

    player, entities = _frame(client)
    if (_cell(player) != center or player["is_on_ground"] is not True or player["is_pathing"] is not False
            or player["path_calculating"] is not False or not safe(player, entities)):
        return finish("unsafe_snapshot", "unsafe")
    drops = [e for e in entities if e["type"] == _ITEM and e["uuid"] not in old_items
             and math.dist(_finite_vector(target["position"]), _finite_vector(e["position"])) <= 1.5]
    if not drops:
        return finish("no_new_drop", no_gain)
    drop = min(drops, key=lambda e: e["distance"])
    goal = _cell(drop)
    if not _clear_path(client, center, goal):
        return finish("no_safe_path", no_gain, goal)

    def inside(state):
        return all(min(a, b) <= c <= max(a, b) for a, b, c in zip(center, goal, _cell(state)))

    def guard(state):
        if not inside(state):
            return False
        live, nearby = _frame(client)
        return inside(live) and safe(live, nearby)

    def walk(cell):
        return navigation.goto(client, *cell, timeout=4, tolerance=0.5, check_interval=0.2,
                               on_defense=lambda: False, route_guard=guard)

    if not pearl_shelter.covered(client, center):
        return finish("cover_lost", "unsafe")
    with pearl_shelter.movement_guard(client):
        # Path inspection and movement settings can take several seconds.
        # Confirm the same item is still here before leaving cover.
        live, nearby = _frame(client)
        if (_cell(live) != center or not safe(live, nearby) or live["is_on_ground"] is not True
                or live["is_pathing"] is not False or live["path_calculating"] is not False):
            return finish("unsafe_departure", "unsafe")
        if not any(e["type"] == _ITEM and e["uuid"] == drop["uuid"] and _cell(e) == goal for e in nearby):
            return finish("drop_moved", no_gain, goal)
        client._last_navigation_outcome = None
        if not walk(goal):
            if getattr(client, "_last_navigation_outcome", None) in ("stalled", "timeout"):
                walk(center)
            return finish("outbound_failed", "unsafe", goal)
        time.sleep(0.4)
        if not walk(center) or not pearl_shelter.covered(client, center):
            return finish("return_failed", "unsafe", goal)
    gained = _inventory(client)[0] > before
    return finish("inventory_gain" if gained else "no_inventory_gain", success if gained else no_gain, goal)


def _look(client, x, y, z):
    aim = _read(client, "look_at", x=x, y=y, z=z)
    if _numeric(aim.get("yaw")) is None or _numeric(aim.get("pitch")) is None:
        raise ValueError("unconfirmed gaze")


def _fight(client, entity, center, hunt):
    before, space = _inventory(client)
    if not space:
        return "pack_full"
    if not combat_loadout.equip_best_weapon(client, _END):
        return "no_weapon"
    deadline = time.monotonic() + 24
    attacks = 0
    old_items = set()
    gazes = 0
    last_strike = None
    for _ in range(120):
        if time.monotonic() >= deadline:
            break
        if not pearl_shelter.covered(client, center):
            return "unsafe"
        player, rows = _frame(client, _WATCH_RADIUS)
        match = next((e for e in rows if e["id"] == entity["id"] and e["uuid"] == entity["uuid"]
                      and e["type"] == _END), None)
        if match is None:
            if last_strike is None or time.monotonic() - last_strike[0] > 3:
                return "lost"
            if not _safe(player, rows) or any(e["uuid"] == entity["uuid"] or e["id"] == entity["id"] for e in rows):
                return "unsafe"
            return _collect(client, center, last_strike[1], old_items, before, hunt)
        others = [e for e in rows if e is not match]
        if (not _safe(player, others) or _cell(player) != center or player["is_on_ground"] is not True
                or player["is_pathing"] is not False or player["path_calculating"] is not False
                or not player["main_hand"].endswith(("_sword", "_axe"))):
            return "unsafe"
        if match["health"] == 0:
            if not attacks:
                return "lost"
            return _collect(client, center, match, old_items, before, hunt)
        if not _in_reach(player, match):
            last_strike = None  # observed retreat/teleport invalidates a previous loot location
            # Sustained staring freezes an angry Enderman. Break eye contact
            # after the initial look to let it walk to the edge of the canopy.
            if gazes == 3:
                _look(client, center[0] + .5, center[1], center[2] + .5)
            if gazes >= 3:
                gazes += 1
                time.sleep(0.2)
                continue
            if gazes == 0 and not match["can_see_player"]:
                return "lost"
            x, y, z = _finite_vector(match["position"])
            # EntityTypes.ENDERMAN in 26.2 has an eye height of 2.55 blocks.
            _look(client, x, y + 2.55, z)
            gazes += 1
            if hunt and gazes == 1:
                hunt.record("gaze", distance=match["distance"], mob_id=match["id"])
        elif _numeric(player["attack_cooldown"]) is None:
            return "unverified"
        elif 0.95 <= player["attack_cooldown"] <= 1.0:
            if any(e["is_living"] and e["distance"] <= 6 for e in others):
                return "unsafe"
            # The Java route takes an ID only. Nothing may precede this call
            # after matching the fresh UUID, type and ID in the same snapshot.
            items = {e["uuid"] for e in rows if e["type"] == _ITEM}
            result = _read(client, "attack_entity", entity_id=match["id"], min_cooldown=0.95)
            combat_telemetry.record_melee_attack(client, match, result)
            if result.get("entity_type") != _END or result.get("entity_id") != match["id"]:
                return "unverified"
            if result.get("attacked") is True:
                attacks += 1
                old_items = items
                last_strike = time.monotonic(), match
                if hunt:
                    hunt.record("swing", distance=match["distance"], mob_id=match["id"], health=match["health"])
            elif result.get("reason") != "cooldown":
                return "unverified"
        time.sleep(0.2)
    return "timeout"


def engage(client, entity, center, *, hunt=None):
    """Never follow a live target. A pickup needs independent drop evidence."""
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
