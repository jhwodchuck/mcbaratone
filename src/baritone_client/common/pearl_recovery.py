"""Lower a stalled pearl hunter down an isolated throwaway Overworld pillar.

No goal, placement, builder fallback or mutation retry is used. Adjacent
natural ground sets the stop height; the bottom of the pillar does not.
"""

import math
import time

from ..observability import emit_diagnostic
from .combat_action import exclusive_combat_action
from .defense import assess_threats, normalize_entity_type
from .home_surface import HOME_RADIUS
from .path_lighting import INTERRUPTS, _read
from .tunnel_travel_defense import _snapshot_failure
from .tunnel_miner import MineAbort

PILLAR = {"minecraft:dirt", "minecraft:cobblestone"}
GROUND = {"minecraft:" + name for name in (
    "grass_block", "dirt", "coarse_dirt", "podzol", "stone", "deepslate",
    "andesite", "diorite", "granite", "tuff", "calcite",
)}
AIR = {"minecraft:air", "minecraft:cave_air"}
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))
MAX_STEPS = 16
MAX_SECONDS = 50.0
HOME_DISTANCE = max(96.0, HOME_RADIUS + 3)


def _block(client, cell):
    data = _read(client, "get_block", **dict(zip("xyz", cell)))
    if data.get("loaded") is not True or not isinstance(data.get("state", {}), dict):
        raise ValueError("unloaded block")
    if str(data.get("state", {}).get("waterlogged", "false")).lower() != "false":
        raise ValueError("wet block")
    block = data.get("id")
    if not isinstance(block, str) or not block.startswith("minecraft:") or block == "minecraft:void_air":
        raise ValueError("unknown block")
    return block


def _position(player):
    cell, exact = player.get("block_position"), player.get("position")
    if not isinstance(cell, dict) or not isinstance(exact, dict):
        raise ValueError("missing position")
    if any(type(cell.get(axis)) is not int for axis in "xyz"):
        raise ValueError("invalid cell")
    point = tuple(exact.get(axis) for axis in "xyz")
    if any(type(n) not in (int, float) or not math.isfinite(n) for n in point):
        raise ValueError("invalid precise position")
    here = tuple(cell[axis] for axis in "xyz")
    if any(math.floor(n) != c for n, c in zip(point, here)):
        raise ValueError("position mismatch")
    if any(abs(point[i] - here[i] - .5) > .18 for i in (0, 2)):
        raise ValueError("not centered on pillar")
    return here, point


def _safe(client, origin=None, *, falling=False):
    frame = _read(client, "get_combat_snapshot", radius=12)
    player = frame["player"]
    here, precise = _position(player)
    origin = here if origin is None else origin
    below = origin[0], origin[1] - 1, origin[2]
    if (frame.get("radius") != 12 or frame.get("serialization_errors")
            or _snapshot_failure(frame, origin, below if falling else origin, None)
            or player.get("game_mode") != "survival"
            or player.get("biome") not in ("minecraft:plains", "minecraft:sunflower_plains")
            or player.get("is_pathing") is not False or player.get("path_calculating") is not False
            or player.get("on_fire") is not False or player.get("eyes_in_water") is not False
            or player.get("screen") != "none" or not 16 <= player["health"] <= 20
            or type(player.get("food_level")) is not int or not 14 <= player["food_level"] <= 20
            or math.hypot(player["velocity"]["x"], player["velocity"]["z"]) > .05
            or here[0::2] != origin[0::2]
            or not origin[1] - int(falling) <= precise[1] <= origin[1] + .01
            or (not falling and player.get("is_on_ground") is not True)
            or any(normalize_entity_type(e["type"]) == "player" for e in frame["entities"])
            or assess_threats(frame["entities"], player)):
        raise ValueError("unsafe pillar observation")
    home = getattr(client, "_protected_home_anchor", None)
    if (not isinstance(home, (list, tuple)) or len(home) != 3
            or any(type(n) not in (int, float) or not math.isfinite(n) for n in home)
            or math.hypot(here[0] - home[0], here[2] - home[2]) < HOME_DISTANCE):
        raise ValueError("home exclusion unverified")
    return here, player.get("is_on_ground") is True


def _view(client, here, radius):
    rows = _read(client, "get_view", radius=radius)["voxels"]
    if not isinstance(rows, list) or not rows or len(rows) > (2 * radius + 1) ** 3:
        raise ValueError("incomplete pillar view")
    blocks = {}
    seen = set()
    for row in rows:
        cell = tuple(row[k] for k in "xyz")
        if (any(type(n) is not int or abs(n - c) > radius for n, c in zip(cell, here))
                or cell in seen or row.get("loaded") is False
                or not isinstance(row.get("id"), str) or not row["id"].startswith("minecraft:")):
            raise ValueError("invalid pillar view")
        seen.add(cell)
        if abs(cell[0] - here[0]) <= 2 and abs(cell[2] - here[2]) <= 2:
            blocks[cell] = row["id"]
    return blocks


def _grade(client, here, deadline):
    """Prove cardinal grade, tolerating one-block natural diagonal variations.

    get_view omits air. Positive natural floor and subfloor in every one of
    the 25 columns establish that the surrounding patch is actually in view.
    """
    x, y, z = here
    blocks = _view(client, here, MAX_STEPS + 3)
    block = lambda cell: blocks.get(cell, "minecraft:air")
    ground = None
    for level in range(y - 1, y - MAX_STEPS - 2, -1):
        if time.monotonic() >= deadline:
            raise ValueError("survey budget")
        sides = [block((x + dx, level, z + dz)) for dx, dz in SIDES]
        if all(block in GROUND for block in sides):
            ground = level
            break
        allowed = AIR | {"minecraft:short_grass"}
        if any(block not in allowed for block in sides):
            raise ValueError("not an isolated pillar")
    if ground is None or not 1 <= y - ground - 1 <= MAX_STEPS:
        raise ValueError("no bounded adjacent ground")
    surfaces = {}
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            center = dx == dz == 0
            surface = ground if center or (dx, dz) in SIDES else next(
                (level for level in (ground + 1, ground, ground - 1)
                 if block((x + dx, level, z + dz)) in GROUND), None)
            if surface is None or block((x + dx, surface - 1, z + dz)) not in GROUND:
                raise ValueError("unsupported ground")
            floor = block((x + dx, surface, z + dz))
            if floor not in (GROUND | PILLAR if center else GROUND):
                raise ValueError("unnatural ground")
            surfaces[(x + dx, z + dz)] = surface
            for level in range(surface + 1, y + 3):
                if time.monotonic() >= deadline:
                    raise ValueError("survey budget")
                observed = block((x + dx, level, z + dz))
                allowed = (PILLAR if center and level < y else AIR)
                if level == surface + 1 and not center:
                    allowed = allowed | {"minecraft:short_grass"}
                if observed not in allowed:
                    raise ValueError("nearby structure or obstruction")
    return ground + 1, surfaces


def _step_geometry(client, here, target_y, surfaces):
    x, y, z = here
    if y <= target_y:
        raise ValueError("already at adjacent ground")
    target = (x, y - 1, z)
    if _block(client, target) not in PILLAR or _block(client, (x, y - 2, z)) not in PILLAR | GROUND:
        raise ValueError("missing single-step support")
    # Loaded corner floors span every chunk intersecting this 5x5 patch.
    for dx, dz in ((-2, -2), (-2, 2), (2, -2), (2, 2)):
        if _block(client, (x + dx, surfaces[(x + dx, z + dz)], z + dz)) not in GROUND:
            raise ValueError("surrounding ground changed")
    blocks = _view(client, here, 3)
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            for level in (y - 1, y, y + 1):
                if dx == dz == 0:
                    if level >= y and blocks.get((x, level, z), "minecraft:air") not in AIR:
                        raise ValueError("occupied headroom")
                    continue
                surface = surfaces[(x + dx, z + dz)]
                allowed = GROUND if level <= surface else AIR
                if level == surface + 1:
                    allowed = allowed | {"minecraft:short_grass"}
                if blocks.get((x + dx, level, z + dz), "minecraft:air") not in allowed:
                    raise ValueError("neighbor changed")
    return target


def _pending(client, value=None):
    session = getattr(client, "transport", client)
    if value is not None:
        session._pearl_recovery_pending = value
        client._pearl_recovery_pending = value
    return getattr(session, "_pearl_recovery_pending", False) is True


def _descend(client, here, target, deadline, started):
    expected = _block(client, target)
    if expected == "minecraft:cobblestone":
        from .tunnel_miner import TunnelMiner
        TunnelMiner(client, surface_y=here[1], deadline=deadline).equip()
    # Recheck after selection: the live frame and support still authorize only
    # this one block, never a deeper landing or a lateral move.
    _safe(client, here)
    if _block(client, target) != expected or _block(client, (target[0], target[1] - 1, target[2])) not in PILLAR | GROUND:
        raise ValueError("support changed")
    interrupted = False
    try:
        started()
        _pending(client, True)
        ack = _read(client, "dig_block", **dict(zip("xyz", target)), face="UP", max_ticks=60)
        if ack.get("started") is not True or any(ack.get(k) != v for k, v in zip("xyz", target)):
            raise ValueError("uncertain dispatch")
        for _ in range(24):
            if time.monotonic() >= deadline:
                break
            time.sleep(.15)
            after, grounded = _safe(client, here, falling=True)
            block = _block(client, target)
            if block in AIR and after == (here[0], here[1] - 1, here[2]) and grounded:
                return after
            if block not in AIR | {expected}:
                raise ValueError("target changed")
        raise ValueError("one-block descent unverified")
    except INTERRUPTS:
        interrupted = True
        raise
    finally:
        try:
            if _read(client, "cancel").get("cancelled") is not True:
                raise ValueError("mining stop unverified")
            _pending(client, False)
        except Exception:
            if not interrupted:
                raise


def _walking_surface(client):
    """Ordinary stalls on supported ground need a new route, never a pillar dig."""
    from . import pearl_shelter

    live = _read(client, "get_combat_snapshot", radius=12)
    player = live["player"]
    here = tuple(player["block_position"][k] for k in "xyz")
    if (any(type(v) is not int for v in here) or live.get("radius") != 12
            or live.get("serialization_errors") or _snapshot_failure(live, here, here, None)
            or player.get("game_mode") != "survival" or not player["is_on_ground"]
            or player.get("is_pathing") is not False or player.get("path_calculating") is not False):
        raise ValueError("unverified walking stance")
    x, y, z = here
    if _block(client, (x, y - 1, z)) not in pearl_shelter.SOLID:
        return None
    for dx, dz in SIDES:
        if (_block(client, (x + dx, y - 1, z + dz)) in pearl_shelter.SOLID
                and _block(client, (x + dx, y, z + dz)) in AIR | pearl_shelter.TRIMMABLE
                and _block(client, (x + dx, y + 1, z + dz)) in AIR):
            if not pearl_shelter._safe(client, here):
                raise ValueError("unsafe walking surface")
            return here
    return None


def recover(client, *, stalled=False) -> bool | None:
    """True: ground reached; False: ineligible; None: stop all hunt movement.

    An unconfirmed cancel latches _pearl_recovery_pending on the shared input
    session. Future hunts must refuse movement while this flag remains set.
    """
    steps, here, attempted = 0, None, False

    def result(success, reason):
        emit_diagnostic("pearl_recovery", success=success, reason=reason, steps=steps, position=here)
        return success

    def started():
        nonlocal attempted
        attempted = True

    if _pending(client):
        return result(None, "pending_dig_stop_unverified")
    if stalled is not True:
        return result(False, "not_stalled")
    try:
        with exclusive_combat_action(client, blocking=False, wait_seconds=.35) as owned:
            if not owned:
                return result(None, "controls_busy")
            deadline = time.monotonic() + MAX_SECONDS
            here = _walking_surface(client)
            if here is not None:
                return result(False, "walking_surface")
            here, _ = _safe(client)
            target_y, surfaces = _grade(client, here, deadline)
            for _ in range(MAX_STEPS + 1):
                here, _ = _safe(client, here)
                if here[1] == target_y:
                    # Re-prove the actual walking destination, never dig to
                    # the bottom of a pillar extending below the terrain.
                    x, y, z = here
                    reached = all(_block(client, (x + dx, y - 1, z + dz)) in GROUND
                               and _block(client, (x + dx, y, z + dz)) in AIR | {"minecraft:short_grass"}
                               and _block(client, (x + dx, y + 1, z + dz)) in AIR for dx, dz in SIDES)
                    return result(True if reached else None, "adjacent_ground" if reached else "landing_changed")
                target = _step_geometry(client, here, target_y, surfaces)
                if time.monotonic() >= deadline:
                    return result(None, "recovery_budget")
                here = _descend(client, here, target, deadline, started)
                steps += 1
            return result(None, "step_budget")
    except INTERRUPTS:
        result(None, "survival_interrupted")
        raise
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, MineAbort) as exc:
        reason = str(exc) or type(exc).__name__
        ineligible = reason in {"no bounded adjacent ground", "not an isolated pillar",
                                "nearby structure or obstruction", "unnatural ground"}
        return result(False if not attempted and ineligible else None, reason)
