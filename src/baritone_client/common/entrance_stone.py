"""Recover a small cobblestone deficit from sealed sides of a known entrance."""

import math
import time

from ..observability import emit_diagnostic
from . import escape_kit as kit, house_door_travel, mine_approach, pearl_shelter, tunnel_work
from .path_lighting import INTERRUPTS
from .tunnel_miner import MineAbort, TunnelMiner
from .tunnel_travel_defense import _supported_open_cell, _valid_cell, _valid_step, intact_route_start
from .water_hazards import avoiding_water

STONE = "minecraft:stone"
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))
ROCK = {STONE, "minecraft:andesite", "minecraft:granite", "minecraft:diorite", "minecraft:coal_ore"}


def _route(state, anchor, block):
    saved = state.custom_data.get("iron_stockpile", {})
    cells = saved.get("spine")
    if not isinstance(cells, list) or not cells or not all(map(_valid_cell, cells)):
        return [], set()
    first = cells[0]
    if (first != saved.get("entrance") or math.dist(first, anchor) > 36
            or abs(first[1] - anchor[1]) > 8):
        return [], set()
    prefix = []
    for p in cells[:17]:
        if (not first[1] - 7 <= p[1] <= first[1] or math.dist(p, anchor) > 42
                or prefix and not _valid_step(prefix[-1], p)):
            break
        prefix.append(tuple(p))
    start = intact_route_start(prefix, block, max_skip=3)
    if not _supported_open_cell(prefix[start], block):
        return [], set()
    return prefix[start:], {(x, z) for x, _, z in cells}


def _sealed(block, stand, target, opened):
    x, y, z = target
    if block(target) != STONE or block((x, y - 1, z)) not in ROCK:
        return False
    above = (x, y + 1, z)
    if above not in opened and block(above) not in ROCK:
        return False
    for dx, dz in SIDES:
        p = (x + dx, y, z + dz)
        if (p[0], p[2]) != (stand[0], stand[2]) and p not in opened and block(p) not in ROCK:
            return False
    return True


def _collect(miner, route, protected, block):
    opened = set()
    i = 0
    while i < len(route):
        if i:
            beyond = route[i + 1] if i + 1 < len(route) else None
            miner._hop([route[i]], timeout=16, lookahead=beyond)
            actual = miner.cell()
            if beyond is not None and actual == beyond:
                i += 1
            elif actual != route[i]:
                raise MineAbort("unexpected collection stand")
        stand = route[i]
        i += 1
        x, y, z = stand
        for dx, dz in SIDES:
            if (x + dx, z + dz) in protected:
                continue
            for level in (y + 1, y):
                target = (x + dx, level, z + dz)
                if not _sealed(block, stand, target, opened):
                    continue
                miner.check()
                before = kit._snapshot(miner.client)
                if before[kit.COBBLE] >= kit.BLOCKS or len(opened) >= 8:
                    return
                if (before["picks"] != 2 or not before["free"]
                        or not pearl_shelter._safe(miner.client, stand)
                        or not _sealed(block, stand, target, opened)):
                    raise MineAbort("unsafe side face")
                miner.dig(target, origin=stand)
                opened.add(target)
                for _ in range(5):
                    time.sleep(0.25)
                    after = kit._snapshot(miner.client)
                    if after[kit.COBBLE] > before[kit.COBBLE]:
                        break
                else:
                    raise MineAbort("stone pickup unverified")
                if after[kit.COBBLE] >= kit.BLOCKS:
                    return


def _pending(state, value):
    record = state.custom_data["iron_stockpile"]
    record.update(return_pending=value, return_attempts=0, return_best_index=len(record["spine"]))


def _mark_displaced(state, miner, route):
    if miner.cell() in route[1:]:
        _pending(state, True)


@avoiding_water
def replenish(client, state, anchor):
    """Use the recorded corridor only, then retrace before any normal departure."""
    pack = kit._snapshot(client)
    if (not kit._home(client, anchor) or not kit.BLOCKS - 8 <= pack[kit.COBBLE] < kit.BLOCKS
            or pack["picks"] != 2 or pack["free"] < 3 or not pack[kit.TABLE]
            or pack["planks"] < kit.BOARDS or pack[kit.STICK] < kit.HANDLES):
        return False

    def block(cell):
        return pearl_shelter._block(client, cell)

    route, protected = _route(state, anchor, block)
    if not route or not house_door_travel.prepare_house_door_for_departure(client, state, anchor):
        return False
    with pearl_shelter.movement_guard(client):
        miner = TunnelMiner(client, surface_y=route[0][1], deadline=time.monotonic() + 210,
                            spine=route, prefer_stone=True, patience=3)
        miner.reserve_escape_pick = True
        reason = "finished"
        entered = False
        try:
            from .defence_walks import walk_resuming
            reached = walk_resuming(client, lambda t: mine_approach.approach(client, anchor, route[0], t),
                                    90, label="entrance stone approach")
            if getattr(client, "_last_navigation_survival_abort", False):
                _mark_displaced(state, miner, route)
                return False
            entered = reached and miner.cell() == route[0]
            if entered:
                with tunnel_work.working(client):
                    _collect(miner, route, protected, block)
            else:
                reason = "approach_failed"
        except INTERRUPTS:
            raise
        except Exception as exc:
            reason = exc.reason if isinstance(exc, MineAbort) else type(exc).__name__
        if reason == "died":
            return False
        if entered or miner.cell() in route:
            _pending(state, True)
            if not miner.retreat() or not mine_approach.ascend_to_rim(client, anchor, route[0]):
                emit_diagnostic("entrance_stone", reason=reason, returned=False,
                                retreat_reason=miner.stats.retreat_reason)
                return False
            _pending(state, False)
        returned = house_door_travel.return_to_saved_house(client, state, anchor)
        emit_diagnostic("entrance_stone", reason=reason, returned=returned, before=pack[kit.COBBLE],
                        after=kit._snapshot(client)[kit.COBBLE], dug=miner.stats.dug)
        return returned and reason == "finished"
