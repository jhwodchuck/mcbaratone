"""Opt-in survival crafter. One hopper feed at most, one verified button pulse.

The dedicated east output barrel holds the results. An ordinary whole stack
moves without putting anything on the cursor. Keep a count of unspent inputs
across visits. Stop on discrepancies, including an uncertain click or pulse.
Menu identity uses a guarded visible block interaction followed by a fresh
sync ID and a complete layout. This assumes the controller owns the client.
"""

from collections import Counter
from contextlib import contextmanager
import math
import time

from ..common import directional_placement as placement
from ..common.chest_pairs import _data, _valid_slot
from ..common.crafting_engine import RECIPES as CATALOG
from ..common.combat import scan_for_threats
from ..common.combat_action import exclusive_combat_action
from ..common.food_supply import _base_anchor, _plots
from ..common.home_surface import bind_home_surface, protect_home_route
from ..common.navigation import _verified_navigation_state, goto
from ..common.storage_catalog import catalog_for
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..common.utility_circuits import _select
from ..common.utility_interactions import _pos, place_on_face
from ..observability import emit_diagnostic
from . import blueprint, machine_materials
from .house_upkeep import _house_origin
from .local_opportunity import LocalOpportunity, OpportunityKind
from .spent_gear import reserved_home_cells

KEY = "crafter_machine"
RUNTIME = KEY + "_runtime"


def _feed_item(product):
    """This machine accepts a single plain item filling all nine cells."""
    primary = CATALOG["minecraft:" + product]
    for recipe in (primary, *primary.get("variants", ())):
        grid = recipe["grid"]
        if (recipe["output"] == 1 and len(grid) == 9 and len(set(grid)) == 1
                and grid[0] and "|" not in grid[0]):
            return grid[0]
    raise ValueError(f"No compatible feed recipe for {product}")


RECIPES = {name: (_feed_item(name), reserve) for name, reserve in
           (("gold_ingot", 0), ("iron_ingot", 0), ("hay_block", 64))}
CRAFTER, BARREL = "minecraft:crafter", "minecraft:barrel"
HOPPER, BUTTON = "minecraft:hopper", "minecraft:stone_button"
# Block offset, approach offset (x,z), facing and resting properties.
PARTS = {
    CRAFTER: ((0, 0, 0), (2, 0), "east", {"triggered": "false", "crafting": "false", "orientation": "east_up"}),
    BARREL: ((1, 0, 0), (1, -2), None, {"open": "false"}),
    HOPPER: ((0, 1, 0), (-2, 0), "down", {"enabled": "true", "facing": "down"}),
    BUTTON: ((0, 0, -1), (0, -2), "north", {"powered": "false", "face": "wall", "facing": "north"}),
}
MENUS = {CRAFTER: ("CrafterMenu", 46), BARREL: ("ChestMenu", 63), HOPPER: ("HopperMenu", 41)}
FLOOR = {"minecraft:" + b for b in ("stone", "cobblestone", "grass_block", "dirt",
                                     "stone_bricks", "smooth_stone", "polished_andesite", "cobbled_deepslate")}


def _need(ok, reason):
    if not ok:
        raise ValueError(reason)


def _site(state):
    data = getattr(state, "custom_data", {}) or {}
    config = data.get(KEY)
    _need(isinstance(config, dict) and config.get("enabled") is True, "not enabled")
    origin, recipe = config.get("origin"), config.get("recipe")
    _need(isinstance(recipe, str) and recipe in RECIPES, "unsupported recipe")
    _need(isinstance(origin, (tuple, list)), "missing origin")
    _pos(origin)
    x, y, z = origin
    house, home = _house_origin(state), _base_anchor(state)
    _need(house and home and math.dist(origin, home) <= 24 and abs(y - home[1]) <= 2,
          "site outside home")
    exclusions = blueprint.keep_out_of(state, house, KEY)
    exclusions.extend((px - 4, pz - 4, px + 4, pz + 4) for px, _, pz in _plots(state))
    for x0, z0, x1, z1 in exclusions:
        _need(x + 2 < x0 or x - 2 > x1 or z + 2 < z0 or z - 2 > z1, "protected site")
    record = data.get(RUNTIME, dict(origin=list(origin), recipe=recipe, placed=[], queued=0))
    _need(isinstance(record, dict) and record.get("origin") == list(origin)
          and record.get("recipe") == recipe, "machine designation changed")
    placed = record.get("placed")
    _need(isinstance(placed, list) and placed == list(PARTS)[:len(placed)]
          and type(record.get("queued")) is int and 0 <= record["queued"] <= 72
          and (not record["queued"] or len(placed) == 4), "invalid machine record")
    _need(not record.get("pending"), "previous machine action unconfirmed")
    return tuple(origin), recipe, record


def select(state, signals, cooldown_ready, now=None):
    if not cooldown_ready or not getattr(signals, "safe_for_local_work", False):
        return None
    try:
        origin, recipe, record = _site(state)
        item, reserve = RECIPES[recipe]
        if record["queued"] < 9:
            missing = reserve + 9 - record["queued"] - signals.count(item)
            if missing > 0 and machine_materials.feed_source(state, item, missing) is None:
                return None
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None
    return LocalOpportunity(OpportunityKind.CRAFTER_MACHINE, 101, f"craft {recipe} at home",
                            location=origin, target_item="minecraft:" + recipe)


def _read(client, command, **params):
    return _data(client.transport.dispatch(command, params))


def _guard(client, origin, stand=None):
    live = _verified_navigation_state(_read(client, "get_state"))
    pos = tuple(live["block_position"][k] for k in "xyz")
    _need(live.get("dimension") == "minecraft:overworld" and live.get("game_mode") == "survival"
          and live.get("is_pathing") is False and live.get("is_on_ground") is True
          and live.get("path_calculating") is False and live.get("on_fire") is False
          and live.get("eyes_in_water") is False
          and live.get("is_dead") is False and live.get("is_sneaking") is False
          and live["health"] >= 18 and live["food_level"] >= 14 and math.dist(pos, origin) <= 30
          and (stand is None or pos == stand)
          and not scan_for_threats(client, radius=12, player_state=live, raise_on_error=True),
          "unsafe machine approach")
    return pos


@protect_home_route(surface_work=True, safe_movement=True)
def _walk(client, x, y, z):
    return goto(client, x, y, z, timeout=25, tolerance=0.8)


def _stand(client, origin, offset):
    x, y, z = origin
    stand = x + offset[0], y, z + offset[1]
    if _guard(client, origin) != stand:
        for dy in (-1, 0, 1):
            allowed = FLOOR if dy == -1 else {"minecraft:air"}
            _need(_block(client, (stand[0], y + dy, stand[2])) in allowed, "unsafe machine stand")
        _need(_walk(client, *stand), "machine stand unreachable")
    _guard(client, origin, stand)


def _cell(origin, part):
    return tuple(a + b for a, b in zip(origin, PARTS[part][0]))


def _block(client, cell):
    block = _read(client, "get_block", **_pos(cell))
    _need(block.get("loaded") is True and isinstance(block.get("state"), dict), "unknown machine site")
    return block["id"]


def _verify(client, origin, part):
    pos = _cell(origin, part)
    _, _, facing, props = PARTS[part]
    if part == BARREL:
        block = _read(client, "get_block", **_pos(pos))
        ok = (block.get("loaded") is True and block.get("id") == BARREL
              and block.get("state", {}).get("open") == "false")
    else:
        ok = placement.matches_directional(client, pos, part, facing, properties=props)
    _need(ok, f"machine component changed or powered: {part}")


def _survey(client, state, origin, placed):
    x, y, z = origin
    reserved = reserved_home_cells(catalog_for(client, state), include_machines=False)
    _need(not any(abs(px - x) <= 2 and abs(pz - z) <= 2 and y - 1 <= py <= y + 2
                  for px, py, pz in reserved), "allocated storage")
    occupied = {_cell(origin, p): p for p in placed}
    # Verify loaded corners and every support. A small local view excludes
    # adjacent wiring in one pass, then read the actual targets directly.
    _stand(client, origin, (2, 0))
    view = _read(client, "get_view", radius=5).get("voxels")
    _need(isinstance(view, list), "missing machine survey")
    blocks = {(b["x"], b["y"], b["z"]): b["id"] for b in view}
    _guard(client, origin, (x + 2, y, z))
    for dx in (-2, 2):
        for dz in (-2, 2):
            _need(_block(client, (x + dx, y - 1, z + dz)) in FLOOR, "unverified site floor")
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            for dy in range(-1, 3):
                cell = x + dx, y + dy, z + dz
                if cell in occupied:
                    _verify(client, origin, occupied[cell])
                else:
                    allowed = FLOOR if dy < 0 else {"minecraft:air"}
                    _need(blocks.get(cell, "minecraft:air") in allowed, f"machine site obstructed at {cell}")
    for part in PARTS:
        if part not in placed:
            _need(_block(client, _cell(origin, part)) == "minecraft:air", "unowned machine cell")


def _build(client, state, origin, record):
    from .machine_materials import supply

    placed = record["placed"]
    _survey(client, state, origin, placed)
    needed = Counter(item for item in PARTS if item not in placed)
    if not needed:
        return
    _need(supply(client, state, needed), "machine materials unavailable")
    pack = _screen(client)[1][9:45]
    _need(all(_plain(s, s["id"]) for s in pack if s["id"] in needed)
          and set(needed) <= {s["id"] for s in pack}, "unverified machine materials")
    _survey(client, state, origin, placed)
    for part, (_, offset, facing, props) in PARTS.items():
        if part in placed:
            continue
        _stand(client, origin, offset)
        pos = _cell(origin, part)
        _need(_block(client, pos) == "minecraft:air", "machine cell changed")
        if part == BARREL:
            with exclusive_combat_action(client, blocking=False) as acquired:
                _need(acquired, "combat active")
                _select(client, part)
                place_on_face(client, pos, part, "up")
        else:
            _need(placement.place_directional(client, pos, part, facing, properties=props, require_air=True),
                  f"could not place {part}")
        _verify(client, origin, part)
        placed.append(part)
        time.sleep(0.15)  # Let the client release sneak before walking.


def _screen(client, part=None, sync=None, *, snapshot=None):
    data = _read(client, "get_screen") if snapshot is None else snapshot
    kind, size = MENUS[part] if part else ("InventoryMenu", 46)
    sid, slots = data.get("sync_id"), data.get("slots")
    _need(data.get("type") == kind and type(sid) is int and (sid > 0 if part else sid == 0)
          and (sync is None or sid == sync) and data.get("cursor_empty") is True
          and data.get("total_slots") == size and isinstance(slots, list) and len(slots) == size
          and all(_valid_slot(s) and s["slot"] == i for i, s in enumerate(slots)),
          "unverified machine screen")
    if part == CRAFTER:
        _need(data.get("crafter_disabled_slots") == [] and data.get("crafter_powered") is False,
              "disabled slots or powered crafter")
    return sid, slots


def _use(client, origin, part, *, pulse_record=None):
    _guard(client, origin)
    _screen(client)
    _verify(client, origin, part)
    pos = _pos(_cell(origin, part))
    if part == BUTTON:
        pulse_record["pending"] = "pulse"
    reply = _read(client, "interact_block", **pos, expected_block=part,
                  expected_dimension="minecraft:overworld", expected_state=PARTS[part][3])
    _need(reply.get("accepted") is True and all(reply.get(k) == v for k, v in pos.items()),
          f"unconfirmed interaction with {part}")


@contextmanager
def _menu(client, origin, part):
    _stand(client, origin, (1, -2) if part == BARREL else (-2, 0))
    with exclusive_combat_action(client, blocking=False) as acquired:
        _need(acquired, "combat active")
        _use(client, origin, part)
        for _ in range(12):
            time.sleep(0.1)
            data = _read(client, "get_screen")
            if data.get("type") != "InventoryMenu":
                break
        sid = data.get("sync_id")
        _need(data.get("type") == MENUS[part][0] and type(sid) is int and sid > 0, "wrong menu")
        try:
            time.sleep(0.15)
            yield _screen(client, part, sid)
        finally:
            current = _read(client, "get_screen")
            if (current.get("sync_id") == sid and current.get("type") == MENUS[part][0]
                    and current.get("cursor_empty") is True):
                _read(client, "close_screen")
                time.sleep(0.15)
    _screen(client)


def _plain(stack, item):
    return stack["id"] == item and 0 < stack["count"] <= 64 and stack.get("plain_for_feed") is True


def _contents(slots, item):
    _need(all(not s["count"] or _plain(s, item) for s in slots), f"unexpected contents for {item}")
    return sum(s["count"] for s in slots)


def _output(client, origin, product):
    with _menu(client, origin, BARREL) as (_, slots):
        return _contents(slots[:27], product)


def _grid(client, origin, item, product, expected):
    with _menu(client, origin, CRAFTER) as (_, slots):
        _need(_contents(slots[:9], item) == expected, "unexpected crafter input count")
        if expected >= 9:
            _need(all(s["count"] for s in slots[:9]) and _plain(slots[45], product)
                  and slots[45]["count"] == 1, "unverified nine-cell recipe")


def _source(pack, item, reserve, queued):
    eligible = [s for s in pack if _plain(s, item)]
    surplus = sum(s["count"] for s in eligible) - reserve
    candidates = [s for s in eligible if 9 - queued <= s["count"] <= surplus]
    _need(candidates, "no whole plain stack within reserve")
    return min(candidates, key=lambda s: s["count"])


def _feed(client, origin, record, item, reserve):
    with _menu(client, origin, HOPPER) as (sid, slots):
        _need(not _contents(slots[:5], item), "hopper occupied")
        if record["queued"] >= 9:
            return
        stack = _source(slots[5:], item, reserve, record["queued"])
        _guard(client, origin)
        snapshot = _read(client, "get_screen")
        token = snapshot.get("workstation_token")
        _need(_screen(client, HOPPER, sid, snapshot=snapshot)[1] == slots
              and isinstance(token, str) and token, "hopper or source changed")
        record["pending"] = "feed"
        click = _read(client, "inventory_click", slot=stack["slot"], sync_id=sid,
                      type="QUICK_MOVE", button=0, workstation_token=token)
        _need(click.get("clicked") is True, "feed unconfirmed")
        time.sleep(0.25)
        _, after = _screen(client, HOPPER, sid)
        _need(not after[stack["slot"]]["count"] and all(
            s == after[s["slot"]] for s in slots[5:] if s != stack), "feed delta unconfirmed")
        _need(_contents(after[:5], item) <= stack["count"], "extra hopper input")
        record["queued"] += stack["count"]
        record.pop("pending")
    # Hopper pushes one item per eight game ticks. Wait outside the GUI,
    # releasing the action lock and checking safety while the stack drains.
    remaining = stack["count"] * 0.4
    while remaining > 0:
        time.sleep(min(1.0, remaining))
        _guard(client, origin)
        remaining -= 1
    with _menu(client, origin, HOPPER) as (_, slots):
        _need(not _contents(slots[:5], item), "hopper not drained")


def _operate(client, origin, recipe, record):
    item, reserve = RECIPES[recipe]
    product = "minecraft:" + recipe
    before = _output(client, origin, product)
    _need(before < 27 * 64, "output barrel full")
    _grid(client, origin, item, product, record["queued"])
    _feed(client, origin, record, item, reserve)
    _grid(client, origin, item, product, record["queued"])
    _need(_output(client, origin, product) == before, "output changed before pulse")
    _stand(client, origin, PARTS[BUTTON][1])
    with exclusive_combat_action(client, blocking=False) as acquired:
        _need(acquired, "combat active")
        for part in PARTS:
            _verify(client, origin, part)
        _use(client, origin, BUTTON, pulse_record=record)
    time.sleep(1.25)
    after = _output(client, origin, product)
    _need(after == before + 1, "output delta unconfirmed")
    _grid(client, origin, item, product, record["queued"] - 9)
    record["queued"] -= 9
    record.pop("pending")
    return f"crafted one {product} into barrel ({before} to {after})"


def run(client, state):
    from ..common.crafting_stations import run_station

    return run_station(client, "crafter", action="run_machine", state=state)


def _run_machine(client, state):
    record = {}
    try:
        origin, recipe, record = _site(state)
        caps = _read(client, "get_version").get("capabilities", {})
        _need(all(caps.get(k) is True for k in ("directional_placement_v1", "crafter_feed_v1",
                                                "utility_blocks_v1")), "missing machine bridge support")
        bind_home_surface(client, state)
        _need(getattr(client, "_protected_home_anchor", None), "missing home protection")
        _guard(client, origin)
        _, slots = _screen(client)
        if record["queued"] < 9:
            item, reserve = RECIPES[recipe]
            held = sum(s["count"] for s in slots[9:45] if _plain(s, item))
            missing = reserve + 9 - record["queued"] - held
            if missing > 0:
                _need(not any(s["count"] for s in slots[:5]), "occupied crafting grid")
                machine_materials.restock_feed(client, state, slots[9:45], item, missing)
                _guard(client, origin)
                _, slots = _screen(client)
            _source(slots[9:45], item, reserve, record["queued"])
        state.custom_data[RUNTIME] = record
        _build(client, state, origin, record)
        detail = _operate(client, origin, recipe, record)
        ok = True
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except (ValueError, RuntimeError, AttributeError, KeyError, TypeError, OverflowError, OSError) as exc:
        ok, detail = False, str(exc)
    emit_diagnostic(KEY, success=ok, detail=detail, recipe=record.get("recipe"),
                    placed=record.get("placed"), queued=record.get("queued"), pending=record.get("pending"))
    return ok, detail, 0, int(ok)
