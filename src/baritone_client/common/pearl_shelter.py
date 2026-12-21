"""Verify or extend a low Enderman canopy. Clear only short grass or leaf litter on grass."""

from contextlib import contextmanager
from collections import Counter
from math import hypot
import time

from ..observability import emit_diagnostic
from . import home_surface, inventory, navigation
from .combat_action import exclusive_combat_action
from .defense import assess_threats, normalize_entity_type
from .path_lighting import INTERRUPTS, _read
from .path_traffic import walking_cell
from .tunnel_travel_defense import _snapshot_failure

MATERIALS = ("minecraft:cobblestone", "minecraft:cobbled_deepslate", "minecraft:stone",
             "minecraft:andesite", "minecraft:diorite", "minecraft:granite")
ROOF = set(MATERIALS) | {"minecraft:deepslate", "minecraft:dirt", "minecraft:grass_block",
                          "minecraft:sandstone", "minecraft:stone_bricks", "minecraft:oak_planks"}
GROUND = (ROOF - {"minecraft:stone_bricks", "minecraft:oak_planks"}) | {
    "minecraft:podzol", "minecraft:sand", "minecraft:red_sand", "minecraft:polished_andesite"}
SOLID = GROUND | ROOF
AIR = {"minecraft:air", "minecraft:cave_air"}


def _point(p):
    if isinstance(p, (tuple, list)) and len(p) == 3 and all(type(n) is int for n in p):
        return tuple(p)
    return None


def saved_center(state, *, warped=False):
    plan = state.custom_data.get("warped_pearl_shelter" if warped is True else "pearl_shelter")
    return _point(plan.get("center")) if isinstance(plan, dict) else None


def at_partial_site(client, state):
    """Check only for local continuation. A saved plan never proves cover."""
    data = getattr(state, "custom_data", {})
    row = data.get("pearl_shelter")
    if not isinstance(row, dict) or row.get("complete") is not False:
        return False
    center = saved_center(state)
    return bool(center and _here(client) in _square(center))


def _view(client, radius):
    blocks = {}
    rows = _read(client, "get_view", radius=radius)["voxels"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty view")
    for row in rows:
        p = _point([row[k] for k in "xyz"])
        if not p or p in blocks or not isinstance(row["id"], str) or row.get("loaded") is False:
            raise ValueError("invalid view")
        blocks[p] = row["id"]
    return blocks


def _square(center):
    x, y, z = center
    for i in range(-2, 3):
        for j in range(-2, 3):
            yield x + i, y, z + j


def _clear(blocks, center, floors):
    # Positive floor evidence in every column proves the footprint is in view.
    # The bridge omits air from its dense scan.
    return all(blocks.get((x, y - 1, z)) in floors and (x, y, z) not in blocks
               and (x, y + 1, z) not in blocks for x, y, z in _square(center))


def _complete(blocks, center):
    return _clear(blocks, center, SOLID) and all(
        blocks.get((x, y + 2, z)) in ROOF for x, y, z in _square(center))


def _here(client):
    live = _read(client, "get_state")
    if live.get("is_pathing") is False:
        return walking_cell(live)
    return None


def covered(client, center, *, warped=False):
    """Combat requires a fresh 5x5 roof and the bot standing in its center."""
    try:
        center = _point(center)
        if warped is True:
            from .warped_shelter import covered as warped_covered

            return bool(center and warped_covered(client, center))
        return bool(center and _here(client) == center and _complete(_view(client, 3), center))
    except INTERRUPTS:
        raise
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError):
        return False


def _build_plan(center):
    x, y, z = center
    # Step outside the footprint raises eye level above the second pillar
    # block. The bridge must see the clicked face, including for the cap.
    yield (x - 3, y, z - 1), "up", (x - 2, y, z - 1)
    for h in range(3):
        stand = (x - 3, y + 1, z - 1) if h == 2 else (x - 2, y, z - 2)
        yield (x - 3, y + h, z - 2), "up", stand
    for row in range(5):
        for col in range(5):
            xx = x - 2 + col if row % 2 == 0 else x + 2 - col
            zz = z - 2 + row
            face = "east" if row == 0 else "south"
            yield (xx, y + 2, zz), face, (xx, y, zz)


TRIMMABLE = {"minecraft:short_grass", "minecraft:leaf_litter"}


def _grass(blocks, center):
    x, y, z = center
    footprint = [*_square(center), (x - 3, y, z - 1), (x - 3, y, z - 2)]
    if not all(blocks.get((i, y - 1, j)) in GROUND for i, _, j in footprint):
        return []
    return [p for p in footprint if blocks.get(p) in TRIMMABLE
            and blocks.get((p[0], p[1] - 1, p[2])) == "minecraft:grass_block"]


class _BuildWindowClosed(Exception):
    """Pause a partially completed roof without treating it as a failed site."""


def build_window(live, *, starting=False):
    """Reserve 75 seconds for the approach. Only verified dry daylight permits new work."""
    tick = live.get("world_time")
    return (live.get("dimension") == "minecraft:overworld" and type(tick) is int and tick >= 0
            and tick % 24000 < (10500 if starting else 12000)
            and live.get("is_raining") is False and live.get("is_thundering") is False)


def _trim(client, center, target):
    x, y, z = target

    def refuse(reason):
        emit_diagnostic("pearl_shelter", stage="trim", target=target, stand=stand, reason=reason)
        return False

    # A nearby plant can be cleared from the current stand. In particular,
    # avoid walking onto the next uncleared cell to trim a scaffold corner.
    stand = _here(client)
    if stand not in _square(center) or hypot(stand[0] - x, stand[2] - z) > 3:
        stand = center if x >= center[0] - 2 else (x + 1, y, z)
        if not _stand(client, stand):
            return refuse("trim_stand_unreachable")
    with exclusive_combat_action(client, blocking=False, wait_seconds=.35) as owned:
        if not owned:
            return refuse("trim_controls_busy")
        if not _safe(client, stand):
            return refuse("trim_unsafe")
        live = _read(client, "get_state")
        pos = live["position"]
        if (walking_cell(live) != stand or live.get("is_pathing") is not False
                or not hypot(pos["x"] - x - .5, pos["y"] + 1.62 - y - .5, pos["z"] - z - .5) <= 4.5):
            return refuse("trim_out_of_reach")
        if (_block(client, (x, y - 1, z)) != "minecraft:grass_block"
                or _block(client, target) not in TRIMMABLE):
            return refuse("trim_geometry_changed")
        # One swing, never a held dig. A delayed tick needs another read,
        # never another attack on a potentially different block.
        if not build_window(_read(client, "get_state")):
            raise _BuildWindowClosed
        client.transport.dispatch("attack_block", {"x": x, "y": y, "z": z})
        for _ in range(10):
            time.sleep(.07)
            actual = _block(client, target)
            if actual not in TRIMMABLE:
                return actual in AIR or refuse("trim_target_replaced")
        return refuse("trim_no_air_observed")


def _layout_problem(blocks, center, resume):
    """Report the first physical obstruction without inferring unknown floors."""
    x, y, z = center
    footprint = [*_square(center), (x - 3, y, z - 1), (x - 3, y, z - 2)]
    for feet in footprint:
        floor = feet[0], feet[1] - 1, feet[2]
        if blocks.get(floor) not in GROUND:
            return dict(reason="floor_unverified" if floor not in blocks else "unsupported_floor",
                        cell=floor, block=blocks.get(floor))
        for h, reason in ((0, "feet_obstructed"), (1, "head_obstructed")):
            cell = feet[0], feet[1] + h, feet[2]
            # A saved scaffold is usable support, never a walk-through space.
            scaffold = cell in {(x - 3, y, z - 1), (x - 3, y, z - 2), (x - 3, y + 1, z - 2)}
            if cell in blocks and not (resume and scaffold and blocks[cell] in MATERIALS):
                return dict(reason=reason, cell=cell, block=blocks[cell])
    raised_head = x - 3, y + 2, z - 1
    if raised_head in blocks:
        return dict(reason="scaffold_head_obstructed", cell=raised_head, block=blocks[raised_head])
    for cell, _, _ in _build_plan(center):
        if cell in blocks and not (resume and blocks[cell] in MATERIALS):
            return dict(reason="build_cell_occupied", cell=cell, block=blocks[cell])
    return None


def _available(blocks, center, resume):
    return _layout_problem(blocks, center, resume) is None


def _safe(client, stand):
    return _safety_failure(client, stand) is None


def _safety_failure(client, stand, *, standing_cell=False):
    frame = _read(client, "get_combat_snapshot", radius=12)
    if frame.get("radius") != 12 or frame.get("serialization_errors"):
        return "incomplete_snapshot"
    # Travel stops may be on the lip of a path, slab or workstation.
    # Validate the entire vertical span of the same cell. The exact
    # block_position, grounded and threat checks below still apply.
    x, y, z = stand
    top = (x, y + 1, z) if standing_cell else stand
    failure = _snapshot_failure(frame, stand, top, None)
    if failure:
        return failure
    player, entities = frame["player"], frame["entities"]
    if player.get("game_mode") != "survival":
        return "not_in_survival"
    if not 16 <= player["health"] <= 20 or not 12 <= player["food_level"] <= 20:
        return "health_or_food"
    if not player["is_on_ground"] or tuple(player["block_position"][k] for k in "xyz") != stand:
        return "stand_changed"
    if player.get("is_pathing") is not False:
        return "pathing"
    if player.get("has_gui") is not False or player.get("screen") != "none":
        return "screen_open"
    if player.get("on_fire") is not False or player.get("eyes_in_water") is not False:
        return "fire_or_water"
    if any(normalize_entity_type(e["type"]) == "player" for e in entities):
        return "player_nearby"
    threats = assess_threats(entities, player)
    if threats:
        return f"threat {threats[0].entity['type']} at {threats[0].distance:.1f}m"
    if type(player.get("path_calculating")) is not bool or type(player.get("is_using_item")) is not bool:
        return "unverified_controls"
    if player["path_calculating"]:
        return "path_calculating"
    if player["is_using_item"]:
        return "using_item"
    return None


def _block(client, cell):
    x, y, z = cell
    data = _read(client, "get_block", x=x, y=y, z=z)
    if data.get("loaded") is not True:
        raise ValueError("unloaded block")
    return data["id"]


def _place(client, target, face, stand, item, *, warped=False):
    x, y, z = target
    support = x - int(face == "east"), y - int(face == "up"), z - int(face == "south")

    def refuse(reason, **evidence):
        emit_diagnostic("pearl_shelter", reason=reason, target=target, face=face,
                        stand=stand, support=support, **evidence)
        return False

    def check():
        if warped is True:
            from .warped_shelter import safety_failure

            return safety_failure(client, stand)
        live = _read(client, "get_state")
        if not build_window(live):
            raise _BuildWindowClosed
        if walking_cell(live) != stand or live.get("is_pathing") is not False:
            return "stand_changed"
        return _safety_failure(client, stand)

    # Only wait before touching the hotbar. Release input between polls so
    # defense can finish. Neither selection nor placement is ever retried.
    for attempt in range(1, 4):
        if attempt > 1:
            time.sleep(.1)
        with exclusive_combat_action(client, blocking=False, wait_seconds=.35) as owned:
            failure = check() if owned else "controls_busy"
            if failure:
                if attempt < 3 and failure in ("controls_busy", "path_calculating", "using_item"):
                    emit_diagnostic("pearl_shelter", reason="placement_wait", detail=failure,
                                    attempt=attempt, stand=stand, target=target)
                    continue
                return refuse("placement_refused", detail=failure, attempt=attempt)
            if not inventory.select_item(client, item, allow_swap=True):
                return refuse("material_selection_unverified", item=item)
            support_block, target_block = _block(client, support), _block(client, target)
            if warped is True:
                from .warped_shelter import FLOOR

                solid = FLOOR | set(MATERIALS)
            else:
                solid = GROUND
            if support_block not in solid or target_block not in AIR:
                return refuse("placement_geometry_changed", support_block=support_block, target_block=target_block)
            failure = check()
            if failure:
                return refuse("placement_safety_changed", detail=failure)
            _read(client, "place_block", x=x, y=y, z=z, block=item, expected_item=item, support_face=face)
            actual = _block(client, target)
            return actual == item or refuse("placement_postcondition_missing", expected=item, actual=actual)


@contextmanager
def movement_guard(client):
    """Keep Baritone from digging or scaffolding between placement stands."""
    if not home_surface.restore_owed_home_route_settings(client):
        raise ValueError("pending movement settings")
    restore = {}
    try:
        for key in ("allowBreak", "allowPlace"):
            value = home_surface._read_route_setting(client, key)
            if value not in ("true", "false"):
                raise ValueError("unverified movement settings")
            if value == "true":
                restore[key] = value
                home_surface._write_route_setting(client, key, "false")
        yield
    finally:
        if restore:
            home_surface._owe(client, restore)
            if not home_surface.restore_owed_home_route_settings(client):
                emit_diagnostic("pearl_shelter", reason="movement_restore_deferred")


def _stand(client, target):
    if _here(client) == target:
        return True
    if not navigation.goto(client, *target, timeout=12, check_interval=0.15, tolerance=0.1):
        return False
    # Exact block arrival can precede landing on the raised step.
    for attempt in range(5):
        if attempt:
            time.sleep(0.1)
        here = _here(client)
        if here is not None:
            return here == target
    return False


def _choose(blocks, center, saved, home, diagnostics=None):
    x, y, z = center
    options = sorted(((x + i, y, z + j) for i in range(-3, 4) for j in range(-3, 4)),
                     key=lambda p: (p != saved, abs(p[0] - x) + abs(p[2] - z)))
    for p in options:
        if _complete(blocks, p):
            return p, [], []
    best = None
    rejected = Counter()
    sample = None
    for p in options:
        if home and hypot(p[0] - home[0], p[2] - home[2]) <= home_surface.HOME_RADIUS + 4:
            rejected["home_exclusion"] += 1
            continue
        grass = _grass(blocks, p)
        clear = blocks.copy() if grass else blocks
        for cell in grass:
            del clear[cell]
        problem = _layout_problem(clear, p, p == saved)
        if problem is None:
            if best is None or len(grass) < len(best[2]):
                best = p, [step for step in _build_plan(p) if step[0] not in clear], grass
            if p == saved or not grass:
                break
        else:
            rejected[problem["reason"]] += 1
            if sample is None:
                sample = dict(candidate=p, **problem)
    if diagnostics is not None:
        diagnostics.update(rejections=dict(rejected), first_rejection=sample)
    return best or (None, [], [])


def prepare(client, state, center, *, fixed_site=False, warped=False):
    """Return only a physically occupied, freshly verified refuge."""
    if warped is True:
        from .warped_shelter import prepare as warped_prepare

        return warped_prepare(client, state, center, fixed_site=fixed_site)
    placed = trimmed = 0
    diagnostics = {}
    step = {}
    client._pearl_build_progress = 0
    client._pearl_build_stop = None

    def stop(reason):
        client._pearl_build_progress = placed + trimmed
        client._pearl_build_stop = reason
        emit_diagnostic("pearl_shelter", reason=reason, position=center, placed=placed, trimmed=trimmed,
                        **diagnostics, **step)
        return None

    try:
        center = _point(center)
        here = _here(client)
        if not center or not here or max(abs(a - b) for a, b in zip(center, here)) > 3:
            return stop("outside_site")
        home = getattr(client, "_protected_home_anchor", None) or state.custom_data.get("base_location")
        center, plan, grass = _choose(_view(client, 9), center, saved_center(state), home, diagnostics)
        if not center or (fixed_site and center != saved_center(state)):
            return stop("no_clear_site")
        if plan or grass:
            if center == saved_center(state):
                state.custom_data["pearl_shelter"]["complete"] = False
            if not build_window(_read(client, "get_state")):
                return stop("await_daylight")
            counts = inventory.get_inventory(client)
            if sum(counts.get(item, 0) for item in MATERIALS) < len(plan):
                return stop("insufficient_blocks")
            failure = _safety_failure(client, here)
            if failure:
                diagnostics["detail"] = failure
                return stop("unsafe_site")
        state.custom_data["pearl_shelter"] = {"center": list(center), "complete": False}
        if plan or grass or here != center:
            with movement_guard(client):
                for cell in grass:
                    step = dict(target=cell, stage="trim")
                    if not build_window(_read(client, "get_state")):
                        return stop("await_daylight")
                    if not _trim(client, center, cell):
                        return stop("grass_unverified")
                    trimmed += 1
                    client._pearl_build_progress = placed + trimmed
                for target, face, stand in plan:
                    step = dict(target=target, face=face, stand=stand, stage="place")
                    item = next(i for i in MATERIALS if counts.get(i, 0) > 0)
                    if not build_window(_read(client, "get_state")):
                        return stop("await_daylight")
                    if not _stand(client, stand):
                        return stop("stand_unreachable")
                    if not _place(client, target, face, stand, item):
                        return stop("placement_unverified")
                    counts[item] -= 1
                    placed += 1
                    client._pearl_build_progress = placed + trimmed
                if not _stand(client, center):
                    return stop("center_unreachable")
        if not covered(client, center):
            return stop("cover_unverified")
        state.custom_data["pearl_shelter"] = {"center": list(center), "complete": True}
        client._pearl_build_stop = "built" if placed else "reused"
        emit_diagnostic("pearl_shelter", reason="built" if placed else "reused", position=center, placed=placed, trimmed=trimmed)
        return center
    except _BuildWindowClosed:
        return stop("await_daylight")
    except INTERRUPTS:
        stop("survival_interrupted")
        raise
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError) as exc:
        diagnostics["error"] = f"{type(exc).__name__}: {exc}"[:160]
        return stop("observation_failed")
