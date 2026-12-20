"""Place-only low shelter at a verified warped forest stand. Never trim or dig."""

from math import floor, hypot

from ..observability import emit_diagnostic
from . import pearl_shelter as roof
from . import pearl_sites as sites
from .nether_site import FORTRESS, MIN_FLOOR_Y, NETHER_PLANTS, PORTAL
from .path_lighting import INTERRUPTS, _read
from .tunnel_travel_defense import _finite_vector, _numeric

KEY = "warped_pearl_shelter"
BIOME = "minecraft:warped_forest"
NYLIUM = "minecraft:warped_nylium"
FLOOR = {NYLIUM, "minecraft:netherrack"}
DANGER = FORTRESS | PORTAL | {
    "minecraft:lava", "minecraft:fire", "minecraft:soul_fire", "minecraft:magma_block",
    "minecraft:barrel", "minecraft:trapped_chest", "minecraft:ender_chest",
    "minecraft:respawn_anchor", "minecraft:crafting_table", "minecraft:furnace",
    "minecraft:ancient_debris", "minecraft:lodestone", "minecraft:void_air",
}
OBSTACLES = DANGER | NETHER_PLANTS | {
    "minecraft:warped_stem", "minecraft:warped_wart_block", "minecraft:shroomlight",
    "minecraft:twisting_vines", "minecraft:twisting_vines_plant",
}


def _portal(state):
    data = getattr(state, "custom_data", None)
    trip = data.get("warped_expedition") if isinstance(data, dict) else None
    return roof._point(trip.get("portal")) if isinstance(trip, dict) else None


def _near(center, point, radius):
    # Distance to the enclosing rectangle, including the scaffold outside the roof.
    x, _, z = center
    a, _, b = point
    return hypot(max(0, x - 3 - a, a - x - 2), max(0, abs(z - b) - 2)) <= radius


def _hazard(blocks, center):
    return any(block in DANGER and abs(cell[1] - center[1]) <= 6
               and _near(center, cell, 6 if block in PORTAL else 2)
               for cell, block in blocks.items())


def _layout(blocks, center, resume):
    """Check every floor and stand, including the extra step beside the support."""
    x, y, z = center
    if y <= MIN_FLOOR_Y or blocks.get((x, y - 1, z)) != NYLIUM:
        return False
    owned = {cell for cell, _, _ in roof._build_plan(center)} if resume else set()
    for i, j in sites.PAD:
        if blocks.get((x + i, y - 1, z + j)) not in FLOOR:
            return False
        for h in range(y, y + 3):
            cell = x + i, h, z + j
            if cell in blocks and not (cell in owned and blocks[cell] in roof.MATERIALS):
                return False
    return not _hazard(blocks, center)


def _scan(client, origin, radius, wanted):
    center = dict(zip("xyz", origin))
    scan = _read(client, "find_blocks", center=center, radius=radius, limit=sites.LIMIT, blocks=sorted(wanted))
    rows = scan.get("found")
    if (scan.get("dimension") != sites.NETHER or scan.get("center") != center
            or scan.get("complete") is not True or not isinstance(rows, list)
            or type(scan.get("count")) is not int or scan["count"] != len(rows)
            or len(rows) >= sites.LIMIT):
        raise ValueError("incomplete warped site scan")
    blocks = {}
    for row in rows:
        point = roof._point([row[k] for k in "xyz"])
        if (not point or point in blocks or row["block"] not in wanted
                or any(abs(v - c) > radius for v, c in zip(point, origin))):
            raise ValueError("invalid warped site scan")
        blocks[point] = row["block"]
    return blocks


def _pads(client, origin, portal):
    # The entire 15x15x15 cube fits under the bridge limit even in solid rock.
    blocks = _scan(client, origin, 7, FLOOR | OBSTACLES)
    pads = []
    for (x, y, z), material in blocks.items():
        if (material != NYLIUM or abs(y - origin[1]) > 4
                or max(abs(x - origin[0]), abs(z - origin[2])) > 4):
            continue
        feet = x, y + 1, z
        if not _near(feet, portal, 6) and _layout(blocks, feet, False):
            pads.append(feet)
    return pads


def survey(client, anchor, visited, state, target):
    """Nylium indicates a possible site only. Check the actual biome after arrival."""
    portal = _portal(state)
    live = _read(client, "get_state")
    if portal is None or live.get("dimension") != sites.NETHER:
        return []
    player = sites._coords(tuple(live["position"][k] for k in "xyz"))
    centers = [(anchor[0], anchor[1] - 1, anchor[2]), *sites._targets(anchor, None, True)]
    key = (anchor, portal)
    prior, cursor = getattr(client, "_warped_scout_cursor", (None, 0))
    offset = cursor % len(centers) if prior == key else 0
    options = {}
    for center in (centers[offset:] + centers[:offset])[:sites.MAX_SCANS]:
        try:
            for feet in _pads(client, center, portal):
                if not any(sites._near(feet, p, 6) for p in visited):
                    options[feet] = (*sites._rank(feet, player, target), abs(feet[1] - player[1]))
        except ValueError:
            continue
    client._warped_scout_cursor = key, offset + sites.MAX_SCANS
    result = []
    for index, feet in enumerate(sites._spread(options)):
        if index >= sites.MAX_PROBES or len(result) >= sites.MAX_SITES:
            break
        if any(sites._near(feet, old, 6) for old in result):
            continue
        try:
            # Near a survey edge, the buffer around the west scaffold can
            # extend beyond the initial scan. Check before recommending travel.
            if (not _hazard(_scan(client, feet, 9, DANGER), feet)
                    and sites._clear(client, feet, sites.NETHER, False)):
                result.append(feet)
        except ValueError:
            continue
    return result


def _cell(player, *, moving=False):
    xyz = _finite_vector(player.get("position"))
    pos = player.get("block_position")
    if (player.get("dimension") != sites.NETHER or player.get("biome") != BIOME
            or player.get("game_mode") != "survival" or player.get("is_dead") is not False
            or player.get("on_fire") is not False or player.get("eyes_in_water") is not False
            or player.get("has_gui") is not False or player.get("is_using_item") is not False
            or not xyz or not isinstance(pos, dict) or not 0 < (_numeric(player.get("health")) or 0) <= 20):
        return None
    cell = tuple(map(floor, xyz))
    if cell != _finite_vector(pos):
        return None
    if not moving and (player.get("is_on_ground") is not True or player.get("is_pathing") is not False
                       or player.get("path_calculating") is not False):
        return None
    return cell


def safety_failure(client, stand):
    from .pearl_combat import _frame

    player, entities = _frame(client, 12)
    velocity = _finite_vector(player.get("velocity"))
    if (_cell(player) != stand or not velocity or hypot(*velocity) > .65
            or _numeric(player.get("fall_distance")) != 0
            or player.get("screen") != "none" or player["health"] < 16
            or not 12 <= (_numeric(player.get("food_level")) or 0) <= 20
            or any(_finite_vector(e.get("velocity")) is None or e["type"] == "minecraft:player"
                   for e in entities) or roof.assess_threats(entities, player)):
        return "unsafe_warped_stand"
    return None


def _on_pad(cell, center):
    x, y, z = center
    return cell in roof._square(center) or cell == (x - 3, y + 1, z - 1)


def _move(client, center, target):
    def permitted(live):
        cell = _cell(live, moving=True)
        if cell is None or live["health"] < 16:
            return False
        # Allow the short jump onto and off the single scaffold step.
        x, y, z = center
        return (y <= cell[1] <= y + 2 and
                ((cell[0], y, cell[2]) in roof._square(center) or cell[::2] == (x - 3, z - 1)))

    here = _cell(_read(client, "get_state"))
    if not _on_pad(here, center) or not _on_pad(target, center):
        return False
    blocks = roof._view(client, 8)
    if (not _layout(blocks, center, True) or safety_failure(client, here)
            or target in blocks or (target[0], target[1] + 1, target[2]) in blocks
            or blocks.get((target[0], target[1] - 1, target[2])) not in FLOOR | set(roof.MATERIALS)):
        return False
    if here != target and not roof.navigation.goto(client, *target, timeout=10, check_interval=.1,
                                                    tolerance=.1, route_guard=permitted):
        return False
    for attempt in range(5):
        if attempt:
            roof.time.sleep(.1)
        if _cell(_read(client, "get_state")) == target:
            return True
    return False


def covered(client, center):
    if _cell(_read(client, "get_state")) != center:
        return False
    blocks = roof._view(client, 9)
    return (_layout(blocks, center, True)
            and all(blocks.get((x, y + 2, z)) in roof.MATERIALS for x, y, z in roof._square(center))
            and _cell(_read(client, "get_state")) == center)


def prepare(client, state, center, *, fixed_site=False):
    """Use one exact, already reached site. No local shifts, clearing or excavation."""
    client._pearl_build_progress = 0
    client._pearl_build_stop = None
    placed = 0

    def finish(reason, success=False):
        client._pearl_build_stop = reason
        emit_diagnostic("pearl_shelter", reason=reason, position=center, placed=placed,
                        dimension=sites.NETHER, trimmed=0)
        return center if success else None

    try:
        center = roof._point(center)
        portal = _portal(state)
        saved = roof.saved_center(state, warped=True)
        if not center or not portal or _near(center, portal, 6) or (fixed_site and center != saved):
            return finish("invalid_warped_site")
        here = _cell(_read(client, "get_state"))
        if not _on_pad(here, center) or safety_failure(client, here):
            return finish("unsafe_warped_stand")
        blocks = roof._view(client, 12)
        if not _layout(blocks, center, center == saved):
            return finish("invalid_warped_layout")
        plan = [step for step in roof._build_plan(center) if step[0] not in blocks]
        if plan:
            stock = roof.inventory.get_inventory(client)
            if sum(stock.get(item, 0) for item in roof.MATERIALS) < len(plan):
                return finish("insufficient_blocks")
        state.custom_data[KEY] = {"center": list(center), "complete": False}
        if plan or here != center:
            with roof.movement_guard(client):
                for target, face, stand in plan:
                    if not _move(client, center, stand):
                        return finish("stand_unreachable")
                    item = next(item for item in roof.MATERIALS if stock.get(item, 0) > 0)
                    if not roof._place(client, target, face, stand, item, warped=True):
                        return finish("placement_unverified")
                    stock[item] -= 1
                    placed += 1
                    client._pearl_build_progress = placed
                if not _move(client, center, center):
                    return finish("center_unreachable")
        if not roof.covered(client, center, warped=True):
            return finish("cover_unverified")
        state.custom_data[KEY]["complete"] = True
        return finish("built" if placed else "reused", True)
    except INTERRUPTS:
        finish("survival_interrupted")
        raise
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError):
        return finish("observation_failed")
