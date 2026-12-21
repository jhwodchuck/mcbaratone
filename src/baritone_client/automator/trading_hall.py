"""Reuse a lit job site or build a small open shelter on nearby bare ground."""

import math
import time
from collections import Counter

from ..common import inventory, merchant_visit as merchant, navigation, pearl_shelter as shelter
from ..common.combat_action import exclusive_combat_action
from ..common.path_lighting import INTERRUPTS, _read, block_light
from ..common.tunnel_travel_defense import _finite_vector
from ..observability import emit_diagnostic
from .trading_hall_geometry import Bay, COBBLE, FACES, STATIONS, TORCH, choose, covered_access, nearby

COBBLE_KEEP, TORCH_KEEP = 8, 4
COBBLE_NEEDED, TORCH_NEEDED = 16, 1
KEEP = {COBBLE: COBBLE_KEEP, TORCH: TORCH_KEEP}


def _light(client, cell):
    row = _read(client, "get_block", **dict(zip("xyz", cell)))
    return (row.get("loaded") is True and row.get("id") in shelter.AIR and (block_light(row) or 0) > 0)


def _verified(client, cell, blocks):
    x, y, z = cell
    return (covered_access(blocks, cell) and _light(client, cell)
            and shelter._block(client, (x, y + 1, z)) in shelter.AIR
            and shelter._block(client, (x, y - 1, z)) in shelter.SOLID)


def aisle(client, book, villager):
    """A saved stall is never evidence that a roaming merchant still occupies it."""
    try:
        row = book.get("halls", {}).get(villager["uuid"])
        if not row or row.get("complete") is not True:
            return None
        cell, station = shelter._point(row["aisle"]), shelter._point(row["station"])
        where = _finite_vector(villager["position"])
        if (not where or not cell or not station or math.dist(cell, station) > 2
                or not nearby(cell, where)
                or shelter._block(client, station) != STATIONS[merchant.profession(villager)]):
            return None
        if _verified(client, cell, shelter._view(client, 10)):
            return cell
    except INTERRUPTS:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError, OSError):
        return None


def _reuse(client, blocks, station, visitor):
    x, y, z = station
    cells = [(x+dx, y, z+dz) for dx, dz in FACES]
    if not any(blocks.get((x, y+h, z)) in shelter.ROOF for h in range(2, 7)):
        return None
    return next((cell for cell in sorted(cells, key=lambda c: math.dist(c, visitor))
                 if _verified(client, cell, blocks)), None)


def _enough(client, needs):
    counts, _, raw = merchant.pack(client)
    return all(counts[k] >= KEEP[k] + n for k, n in needs.items()) and all(
        r.get("plain_for_feed") is True for r in raw["inventory"] if r["id"] in needs and r["count"])


def _free(client, target):
    frame = _read(client, "get_combat_snapshot", radius=12)
    rows = frame["entities"]
    if (frame.get("radius") != 12 or not isinstance(rows, list) or frame.get("count") != len(rows)
            or frame.get("skipped_count") != 0 or frame.get("serialization_errors")):
        return False
    x, y, z = target
    for row in [frame["player"], *rows]:
        pos = _finite_vector(row.get("position"))
        # A roof target directly above a standing player leaves two clear blocks.
        width, height = (.81, 1.81) if row is frame["player"] else (1.25, 3)
        if row.get("type") == merchant.VILLAGER:
            width, height = .81, 1.96  # Adult villagers fit below a two-block ceiling.
        if (not pos or (abs(pos[0]-x-.5) < width and abs(pos[2]-z-.5) < width
                        and y-height < pos[1] < y+1)):
            return False
    return True


def _place(client, step, station, workstation, guard):
    target, support, face, stand, item = step
    with exclusive_combat_action(client, blocking=False, wait_seconds=.3) as owned:
        if (not owned or not _enough(client, {item: 1})
                or not inventory.select_item(client, item, allow_swap=True)):
            raise ValueError("material_unavailable")
        guard()
        if (shelter._here(client) != stand or shelter._block(client, station) != workstation
                or shelter._block(client, support) not in shelter.GROUND
                or shelter._block(client, target) not in shelter.AIR or not _free(client, target)):
            raise ValueError("placement_changed")
        result = _read(client, "place_block", **dict(zip("xyz", target)), block=item,
                       expected_item=item, support_face=face)
        if result.get("placed") is not True or shelter._block(client, target) != item:
            raise ValueError("placement_unverified")


def _build(client, bay, station, workstation, guard, deadline, evidence):
    for step in bay.plan():
        target, _, _, stand, item = step
        if shelter._block(client, target) == item:
            continue
        guard()
        if (time.monotonic() > deadline or shelter._block(client, target) not in shelter.AIR
                or not bay.suitable(shelter._view(client, 10), resume=True)):
            raise ValueError("site_or_budget_changed")
        if shelter._here(client) != stand and not navigation.goto(
                client, *stand, timeout=5, check_interval=.2, tolerance=.1, route_guard=guard):
            raise ValueError("stand_unreachable")
        guard()
        if time.monotonic() > deadline or shelter._here(client) != stand:
            raise ValueError("stand_unverified")
        _place(client, step, station, workstation, guard)
        evidence["placed"] += 1


def tend(client, state, book, villager, guard, save):
    """Caller supplies village route, stop and checkpoint guards, and caps attempts per trip."""
    role = merchant.profession(villager)
    if role not in STATIONS or "pending" in book:
        return False
    uid, workstation = villager["uuid"], STATIONS[role]
    if book.get("merchants", {}).get(uid, {}).get("profession") != role:
        return False
    guard()
    try:
        visitor = _finite_vector(merchant._check(client, villager)["position"])
    except ValueError as exc:
        if str(exc) != "merchant_or_stand_changed":
            raise
        emit_diagnostic("trading_hall", outcome="skip", reason="merchant_moved", villager=uid)
        return False
    blocks = shelter._view(client, 10)
    halls = book.setdefault("halls", {})
    old = halls.get(uid, {})
    evidence = dict(villager=uid, placed=0)

    def report(outcome, reason):
        emit_diagnostic("trading_hall", outcome=outcome, reason=reason, **evidence)

    stations = [p for p, b in blocks.items() if b == workstation and math.dist(p, visitor) <= 4]
    if len(stations) != 1 or old and shelter._point(old["station"]) != stations[0]:
        report("skip", "station_unverified")
        return False
    station = stations[0]
    evidence["station"] = station
    if shelter._block(client, station) != workstation:
        report("skip", "station_changed")
        return False
    if not old.get("front"):
        access = _reuse(client, blocks, station, visitor)
        if access:
            evidence["aisle"] = access
            halls[uid] = dict(station=list(station), aisle=list(access), complete=True, checked=time.time())
            save()
            report("reused", "lit_workstation")
            return False
        if old:
            old["complete"] = False
            report("skip", "existing_stall_changed")
            return False
        bay = choose(blocks, station, visitor)
    else:
        old["complete"] = False
        cell, front = shelter._point(old["aisle"]), tuple(old["front"])
        bay = Bay(cell, front) if cell and front in FACES and Bay(cell, front).at(3, 1) == station else None
    if not bay or not nearby(bay.aisle, visitor) or not bay.suitable(blocks, resume=bool(old)):
        report("skip", "no_clear_site")
        return False
    evidence["aisle"] = bay.aisle
    needs = Counter(item for p, _, _, _, item in bay.plan() if blocks.get(p) != item)
    if needs and not _enough(client, needs):
        report("skip", "travel_reserve")
        return False
    row = halls[uid] = dict(station=list(station), aisle=list(bay.aisle), front=list(bay.front),
                            complete=False, checked=time.time())
    if needs:
        save()  # A crash after placement must not seed a second site.
        try:
            _build(client, bay, station, workstation, guard, time.monotonic()+50, evidence)
        except Exception as exc:
            report("partial", str(exc)[:60] if isinstance(exc, ValueError) else "build_interrupted")
            raise

    guard()
    fresh = shelter._view(client, 10)
    row["complete"] = (fresh.get(station) == workstation and bay.suitable(fresh, resume=True)
                       and all(fresh.get(p) == item for p, _, _, _, item in bay.plan())
                       and _verified(client, bay.aisle, fresh)
                       and all(_light(client, bay.at(x, z, 3)) for x in range(3) for z in range(3)))
    save()
    report("complete" if row["complete"] else "partial", "survey")
    return bool(needs)
