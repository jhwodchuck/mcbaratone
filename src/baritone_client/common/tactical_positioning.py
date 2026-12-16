"""One-step defensive cover backed by fresh terrain and hostile observations."""

from __future__ import annotations

from math import dist, floor
from time import monotonic, sleep

from .combat_action import exclusive_combat_action
from .defense import AttackStyle, assess_threats
from .home_surface import (
    _checked_response_data, _owe, below_home_surface, home_route_floor,
)
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

_RADIUS = 24
_TERRAIN_TICKS = 12
_AIR = {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}
# Only full, stable, opaque blocks provide both reliable footing and cover.
_SOLID = {f"minecraft:{name}" for name in (
    "stone", "granite", "diorite", "andesite", "deepslate", "cobbled_deepslate",
    "cobblestone", "stone_bricks", "dirt", "grass_block", "coarse_dirt", "bedrock",
    "netherrack", "blackstone", "basalt", "polished_blackstone", "nether_bricks",
    "obsidian", "end_stone",
)}
_SETTINGS = {"allowBreak": "false", "allowPlace": "false", "allowSprint": "false",
             "allowParkour": "false", "maxFallHeightNoWater": "0"}


def _position(value):
    if isinstance(value, dict):
        point = tuple(value.get(axis) for axis in "xyz")
        if all(type(axis) in (int, float) and abs(axis) <= 32_000_000 for axis in point):
            return point
    return None


def _cell(player):
    point = _position(player.get("block_position"))
    if point is None or any(axis != floor(axis) for axis in point):
        return None
    return tuple(map(int, point))


def _snapshot(client, target, reference):
    frame = client.transport.dispatch("get_combat_snapshot", {"radius": _RADIUS}, timeout=0.5)
    if not isinstance(frame, dict) or frame.get("error") or not isinstance(frame.get("player"), dict):
        return None
    player = frame["player"]
    health = player.get("health")
    if player.get("is_dead") is True or (type(health) in (int, float) and health <= 0):
        raise PlayerDeathDetected("Player died during tactical movement")
    if (type(frame.get("snapshot_version")) is not int or frame["snapshot_version"] != 1
            or type(frame.get("tick")) is not int or frame["tick"] < reference["tick"]
            or type(frame.get("skipped_count")) is not int or frame["skipped_count"] != 0
            or frame.get("serialization_errors") or not _healthy(player)
            or health < reference["player"]["health"]
            or player.get("dimension") != reference["player"].get("dimension")
            or player.get("world_identity") != reference["player"].get("world_identity")
            or player.get("entity_uuid") != reference["player"].get("entity_uuid")
            or not isinstance(frame.get("entities"), list)
            or type(frame.get("count")) is not int or frame["count"] != len(frame["entities"])
            or any(not isinstance(entity, dict) for entity in frame["entities"])):
        return None
    now = [entity for entity in frame["entities"] if entity.get("uuid") == target["uuid"]]
    if len(now) != 1 or now[0].get("id") != target.get("id"):
        return None
    threats = assess_threats(frame["entities"], player)
    if any(threat.entity.get("uuid") != target["uuid"] for threat in threats):
        return None
    target_health = now[0].get("health")
    if type(target_health) not in (int, float) or not 0 < target_health <= 1024:
        return None
    return frame, now[0]


def _healthy(player):
    health = player.get("health")
    return (type(health) in (int, float) and 8 <= health <= 1024
            and player.get("is_on_ground") is True and player.get("on_fire") is False
            and player.get("eyes_in_water") is False)


def _identified(player):
    world = player.get("world_identity")
    dimension = player.get("dimension")
    uuid = player.get("entity_uuid")
    if (not isinstance(dimension, str) or not dimension or not isinstance(uuid, str) or not uuid
            or not isinstance(world, dict) or type(world.get("version")) is not int
            or world["version"] != 1 or world.get("dimension_context") != dimension):
        return False
    if world.get("scope") == "multiplayer":
        return isinstance(world.get("server_address"), str) and bool(world["server_address"])
    return world.get("scope") == "singleplayer" and type(world.get("seed")) is int


def _terrain(client, tick):
    blocks = {}

    def read(point):
        if point not in blocks:
            result = client.transport.dispatch("get_block", dict(zip("xyz", point)), timeout=0.3)
            observed = result.get("observed_tick") if isinstance(result, dict) else None
            if (not isinstance(result, dict) or result.get("error") or result.get("loaded") is not True
                    or type(observed) is not int or not tick <= observed <= tick + _TERRAIN_TICKS
                    or not isinstance(result.get("id"), str)):
                raise ValueError("Tactical terrain evidence is missing or stale")
            blocks[point] = result["id"]
        return blocks[point]

    return read


def _standable(read, point):
    x, y, z = point
    return read(point) in _AIR and read((x, y + 1, z)) in _AIR and read((x, y - 1, z)) in _SOLID


def _occluded(read, position, target_position):
    """Look for a nearby full block along the eye-to-eye segment."""
    start = (position[0], position[1] + 1.62, position[2])
    stop = (target_position[0], target_position[1] + 1.6, target_position[2])
    length = dist(start, stop)
    for step in range(2, min(9, floor(length * 2))):
        fraction = step / (2 * length)
        point = tuple(floor(a + (b - a) * fraction) for a, b in zip(start, stop))
        block = read(point)
        if block in _SOLID:
            return True
        if block not in _AIR:
            return False
    return False


def _choose(client, frame, target):
    player, tick = frame["player"], frame["tick"]
    start = _cell(player)
    source = _position(player.get("position"))
    threat = _position(target.get("position"))
    if start is None or source is None or threat is None or not 5 <= dist(source, threat) <= 18:
        return None
    x, y, z = start
    read = _terrain(client, tick)
    if not _standable(read, start):
        return None
    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        goal = (x + dx, y, z + dz)
        center = (goal[0] + 0.5, y, goal[2] + 0.5)
        floor_guard = home_route_floor(client, goal[0], float("inf"), goal[2])
        if (dist(center, threat) >= dist(source, threat)
                and not below_home_surface(floor_guard, dict(zip("xyz", goal)))
                and _standable(read, goal) and _occluded(read, center, threat)):
            return start, goal
    return None


def _read_setting(client, name):
    response = client.transport.dispatch("settings", {"get": name}, timeout=0.25)
    setting = _checked_response_data(response, f"{name} read")
    value = setting.get("value")
    if (str(setting.get("key", "")).lower() != name.lower() or not isinstance(value, str)
            or (not value.isdecimal() if name == "maxFallHeightNoWater" else value not in ("true", "false"))):
        raise ValueError(f"Invalid tactical setting {name}")
    return value


def _write_setting(client, name, value):
    response = client.transport.dispatch("settings", {"set": name, "value": value}, timeout=0.25)
    _checked_response_data(response, f"{name} write")
    for _ in range(4):
        if _read_setting(client, name) == value:
            return
        sleep(0.05)
    raise ValueError(f"Tactical setting {name} did not update")


def _restore_settings(client, previous, stopped):
    try:
        if not stopped:
            return
        state = client.transport.dispatch("get_state", {}, timeout=0.5)
        if not isinstance(state, dict) or state.get("is_pathing") is not False:
            return
        for name, value in list(previous.items()):
            _write_setting(client, name, value)
            del previous[name]
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        pass
    finally:
        if previous:
            _owe(client, previous)


def _stop(client):
    try:
        response = client.transport.dispatch("cancel", {}, timeout=0.5)
        return _checked_response_data(response, "tactical stop").get("cancelled") is True
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def _step(client, route, reference, target):
    """Supervise one exact raw goal without navigation's excavation fallback."""
    deadline = monotonic() + 1.5
    goal = route[1]
    response = client.transport.dispatch("goto", dict(zip("xyz", goal)), timeout=0.5)
    _checked_response_data(response, "tactical goal")
    while monotonic() < deadline:
        observed = _snapshot(client, target, reference)
        if observed is None:
            break
        frame, enemy = observed
        cell = _cell(frame["player"])
        enemy_position = _position(enemy.get("position"))
        player_position = _position(frame["player"].get("position"))
        if (cell not in route or enemy_position is None or player_position is None
                or dist(enemy_position, player_position) < 5):
            break
        if cell == goal:
            return True
        sleep(0.05)
    return False


def cover(client, decision, assessments, state, snapshot) -> bool | None:
    """Return True for verified cover, False before movement, or None if uncertain.

    An attempted goal can move the player even when the dispatch fails. The
    caller must treat None as an interruption and discard prior observations.
    """
    primary = decision.primary
    if (primary is None or primary.style is not AttackStyle.RANGED or len(assessments) != 1
            or primary.entity.get("can_see_player") is not True or not primary.entity.get("uuid")
            or not isinstance(snapshot, dict) or type(snapshot.get("tick")) is not int
            or not isinstance(snapshot.get("player"), dict)
            or not _healthy(state) or not _healthy(snapshot["player"]) or not _identified(state)
            or (state["dimension"], state["world_identity"], state["entity_uuid"]) != (
                snapshot["player"].get("dimension"), snapshot["player"].get("world_identity"),
                snapshot["player"].get("entity_uuid"),
            )):
        return False

    with exclusive_combat_action(client, blocking=False) as acquired:
        if not acquired:
            return False
        previous = {}
        stopped = True
        goal_attempted = False
        try:
            initial = _snapshot(client, primary.entity, snapshot)
            if initial is None:
                return False
            frame, target = initial
            if (target.get("can_see_player") is not True or _cell(frame["player"]) != _cell(state)
                    or frame["tick"] - snapshot["tick"] > _TERRAIN_TICKS):
                return False
            route = _choose(client, frame, target)
            if route is None:
                return False
            start, goal = route
            for name, value in _SETTINGS.items():
                current = _read_setting(client, name)
                if current != value:
                    previous[name] = current
                    _write_setting(client, name, value)

            ready = _snapshot(client, target, frame)
            if (ready is None or _cell(ready[0]["player"]) != start
                    or ready[0]["player"].get("is_pathing") is not False
                    or ready[1].get("can_see_player") is not True or _choose(client, *ready) != route):
                return False
            stopped = False
            goal_attempted = True
            try:
                arrived = _step(client, route, ready[0], target)
            finally:
                stopped = _stop(client)
            if not arrived or not stopped:
                return None
            observed = _snapshot(client, target, ready[0])
            if observed is None:
                return None
            after, enemy = observed
            player = after["player"]
            position, threat = _position(player.get("position")), _position(enemy.get("position"))
            if (after["tick"] <= ready[0]["tick"] or _cell(player) != goal or position is None
                    or player.get("is_pathing") is not False
                    or threat is None or enemy.get("can_see_player") is not False):
                return None
            read = _terrain(client, after["tick"])
            if _standable(read, goal) and _occluded(read, position, threat):
                return True
            return None
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            return None if goal_attempted else False
        finally:
            if previous:
                _restore_settings(client, previous, stopped)
