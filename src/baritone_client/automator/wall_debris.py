"""Daylight yard cleanup. A block scan alone never establishes ownership."""

import math
import time

from ..common import home_surface, navigation
from ..common.combat_action import exclusive_combat_action
from ..common.defense import assess_threats, normalize_entity_type
from ..common.path_lighting import INTERRUPTS, _read
from ..common.path_traffic import walking_cell
from ..common.standoff import without_watched
from ..common.tunnel_travel_defense import _snapshot_failure
from ..inventory_evidence import observed_free_slots
from ..observability import emit_diagnostic
from .base_wall import _daylight_work, wall_bounds
from .machine_config import reserved_sites

TABLE = "minecraft:crafting_table"
REMOVABLE = (TABLE, "minecraft:dirt")
AIR = {"minecraft:air", "minecraft:cave_air"}
GROUND = {"minecraft:" + name for name in ("stone", "grass_block", "dirt", "cobblestone",
          "andesite", "polished_andesite", "granite", "diorite", "cobbled_deepslate")}
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))
LEDGERS = ("temporary_workstations", "wall_debris_allowlist")
STOP = "unsafe or unverified"


def _point(value):
    if isinstance(value, dict):
        value = [value.get(k) for k in "xyz"]
    if isinstance(value, (tuple, list)) and len(value) == 3 and all(type(n) is int for n in value):
        return tuple(value)
    return None


def _inside(bounds, cell):
    x, y, z = cell
    left, front, right, back, surface = bounds
    return left < x < right and front < z < back and abs(y - surface) <= 8


def protected(state, cell):
    """Reserve structure columns, recorded work sites and access points."""
    data = state.custom_data
    x, _, z = cell
    if any(a <= x <= b and c <= z <= d for a, c, b, d in reserved_sites(state, "wall_debris")):
        return True
    for plot in data.get("food_worker", {}).get("farm_plots", []):
        center = _point(plot.get("origin", plot.get("location")) if isinstance(plot, dict) else plot)
        if center and max(abs(x - center[0]), abs(z - center[2])) <= 5:
            return True
    structures = data.get("structures", {})
    sites = {k: data.get(k, {}) for k in ("farm_plot", "storehouse", "portal_build_plan",
             "furnace_bank", "animal_pen", "composter", "crafter_site", "cane_site")}
    sizes = {"starter_house": (7, 7), "storehouse": (7, 9), "farm_plot": (11, 11),
             "animal_pen": (7, 7), "furnace_bank": (6, 3), "composter": (3, 2),
             "crafter_site": (5, 5), "cane_site": (4, 7)}
    points = [data.get("base_location"), data.get("home_respawn", {}).get("bed"),
              data.get("iron_stockpile", {}).get("entrance"), data.get("crafting_table")]
    for name, record in (*structures.items(), *sites.items()):
        if not isinstance(record, dict):
            continue
        points.extend(record.values())
        origin = _point(record.get("origin"))
        if not origin:
            continue
        width, length = sizes.get(name, (1, 1))
        if origin[0] - 1 <= x <= origin[0] + width and origin[2] - 1 <= z <= origin[2] + length:
            return True
    return any((p := _point(value)) and abs(p[0] - x) <= 1 and abs(p[2] - z) <= 1 for value in points)


def _day(live):
    return _daylight_work(live) and live.get("is_thundering") is False


def _idle(player):
    return (player.get("screen") == "none" and player.get("has_gui") is False
            and player.get("is_using_item") is False and player.get("is_pathing") is False
            and player.get("path_calculating") is False and not player.get("active_process")
            and player.get("on_fire") is False and player.get("eyes_in_water") is False)


def safe_stand(client, bounds):
    live = _read(client, "get_state")
    here = walking_cell(live)
    if (not here or (bounds is not None and not _inside(bounds, here)) or not _day(live)
            or not _idle(live)):
        raise ValueError(STOP)
    frame = _read(client, "get_combat_snapshot", radius=12)
    if _snapshot_failure(frame, here, here, None) or frame.get("radius", 0) < 12:
        raise ValueError(STOP)
    player = frame["player"]
    if (not _idle(player) or not _day(player) or player.get("is_on_ground") is not True
            or _point(player["block_position"]) != here
            or without_watched(client, assess_threats(frame["entities"], player), player)
            or any(normalize_entity_type(e["type"]) == "player" for e in frame["entities"])):
        raise ValueError(STOP)
    return here


def walk(client, cell, *, radius=0, timeout=15, route_guard=_day, tolerance=None):
    """One short supervised move, with both digging and scaffolding disabled."""
    if (not getattr(client, "_protected_home_anchor", None)
            or not home_surface.restore_owed_home_route_settings(client)):
        return False
    restore = {}
    previous = getattr(client, "_below_home_egress_after", 0)
    try:
        client._below_home_egress_after = math.inf
        for name in ("allowBreak", "allowPlace"):
            value = home_surface._read_route_setting(client, name)
            if value not in ("true", "false"):
                raise ValueError(STOP)
            if value == "true":
                restore[name] = value
                home_surface._write_route_setting(client, name, "false")
        reached = navigation.goto(client, *cell, timeout=timeout, check_interval=0.2, radius=radius,
                                  tolerance=radius + 0.1 if tolerance is None else tolerance, route_guard=route_guard)
    finally:
        client._below_home_egress_after = previous
        home_surface._owe(client, restore)
        restored = home_surface.restore_owed_home_route_settings(client)
    return reached and restored


def _block(client, cell):
    row = _read(client, "get_block", **dict(zip("xyz", cell)))
    if (row.get("loaded") is not True or not isinstance(row.get("id"), str)
            or str(row.get("state", {}).get("waterlogged")).lower() == "true"):
        raise ValueError(STOP)
    return row["id"]


def _consume(data, cell):
    """Ownership never survives a replacement or uncertain dig attempt."""
    for key in LEDGERS:
        if key in data:
            data[key] = [r for r in data[key] if not (isinstance(r, dict)
                         and _point(r) == cell and r.get("dimension") == "minecraft:overworld")]


def _stands(client, data, cell, block):
    x, y, z = cell
    if _block(client, cell) != block:
        _consume(data, cell)
        return []
    if (_block(client, (x, y + 1, z)) not in AIR
            or _block(client, (x, y - 1, z)) not in GROUND):
        return []
    spots = [(x + i, y, z + j) for i, j in SIDES]
    # Reject walls, connected scaffolds, attached fixtures, fluids and equipment.
    if not all(_block(client, p) in AIR for p in spots):
        return []
    return [(a, y, b) for a, _, b in spots if _block(client, (a, y - 1, b)) in GROUND
            and _block(client, (a, y + 1, b)) in AIR]


def _dig(client, cell, block, stand, bounds):
    xyz = dict(zip("xyz", cell))
    interrupted = False
    try:
        ack = _read(client, "dig_block", **xyz, face="UP", max_ticks=80)
        if ack.get("started") is not True or _point(ack) != cell:
            raise ValueError(STOP)
        for _ in range(18):
            time.sleep(0.2)
            if safe_stand(client, bounds) != stand:
                raise ValueError(STOP)
            actual = _block(client, cell)
            if actual in AIR:
                break
            if actual != block:
                raise ValueError(STOP)
        else:
            raise ValueError(STOP)
    except INTERRUPTS:
        interrupted = True
        raise
    finally:
        try:
            if _read(client, "cancel").get("cancelled") is not True:
                raise ValueError(STOP)
        except Exception:
            if not interrupted:
                raise
    return _block(client, cell) in AIR


def _records(data):
    for key in LEDGERS:
        for row in data.get(key, []):
            if (isinstance(row, dict) and row.get("dimension") == "minecraft:overworld"
                    and row.get("block") in REMOVABLE and (cell := _point(row))):
                yield cell, row["block"]


def clear(client, state):
    """Remove at most one isolated ledger item per visit. Never retry an uncertain dig."""
    stats = dict(candidates=0, protected=0, observed=0)

    def finish(reason, removed=0):
        emit_diagnostic("wall_debris", outcome=reason, removed=removed, **stats)
        return removed, reason

    try:
        data = state.custom_data
        bounds = wall_bounds(state)
        if not bounds or data.get("base_wall", {}).get("ring") != list(bounds[:4]):
            return finish(STOP)
        here = safe_stand(client, bounds)
        keep = _point(data.get("structures", {}).get("starter_house", {}).get("crafting_table"))
        records = {(p, b) for p, b in _records(data) if _inside(bounds, p)}
        stats["candidates"] = len(records)
        choices = sorted((p, b) for p, b in records if not protected(state, p))
        cursor = data.get("wall_debris_cursor", 0) % max(1, len(choices))
        choices = choices[cursor:] + choices[:cursor]
        stats["protected"] = len(records) - len(choices)
        for cell, block in choices[:6]:
            data["wall_debris_cursor"] = cursor = cursor + 1
            stats.update(position=cell, block=block, observed=stats["observed"] + 1)
            if block == TABLE and (not keep or keep == cell or _block(client, keep) != TABLE):
                continue
            stands = [p for p in _stands(client, data, cell, block) if _inside(bounds, p)]
            if not stands:
                continue
            stand = min(stands, key=lambda p: math.dist(p, here))
            if safe_stand(client, bounds) != here or (stand != here and not walk(client, stand)):
                return finish(STOP)
            with exclusive_combat_action(client, blocking=False) as owned:
                if (not owned or (observed_free_slots(_read(client, "get_inventory")) or 0) < 1
                        or (block == TABLE and _block(client, keep) != TABLE)
                        or stand not in _stands(client, data, cell, block) or safe_stand(client, bounds) != stand
                        or (cell, block) not in _records(data) or protected(state, cell)):
                    return finish(STOP)
                if _block(client, cell) != block:
                    _consume(data, cell)
                    return finish(STOP)
                _consume(data, cell)
                if not _dig(client, cell, block, stand, bounds):
                    return finish(STOP)
            return finish("removed", 1)
        return finish("no_candidate")
    except INTERRUPTS:
        raise
    except Exception:
        return finish(STOP)
