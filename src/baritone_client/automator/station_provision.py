"""Provision one useful home workstation within campaign reserves."""

from collections import Counter

from ..common.chest_pairs import _data
from ..common.crafting_engine import manual_spec
from ..common.harness_ops import open_container
from ..common.inventory import select_item
from ..common.recipe_bridge import try_place_recipe
from ..common.utility_interactions import place_on_face
from . import station_supplies
from .local_opportunity import LocalOpportunity, OpportunityKind

MC = "minecraft:"


def scan(client, anchor, candidates):
    return _data(client.transport.dispatch("find_blocks", {
        "center": dict(zip("xyz", anchor)), "radius": 32, "limit": 128,
        "blocks": [*candidates, MC + "crafting_table"],
    }))


def complete(found, anchor):
    return (found.get("dimension") == MC + "overworld"
            and found.get("complete") is True and isinstance(found.get("found"), list)
            and len(found["found"]) < 128
            and found.get("center") == dict(zip("xyz", anchor)))


TABLE = MC + "crafting_table"
ROD = MC + "blaze_rod"
POWDER = MC + "blaze_powder"


def tables(found, anchor):
    from .pack_upkeep import _at_home

    cells = [tuple(row[a] for a in "xyz") for row in found["found"] if row["block"] == TABLE]
    return [pos for pos in cells if _at_home(pos, anchor)]


def options(pack, kind, block, can_craft):
    from .station_jobs import count

    if kind == "enchanting":
        yield {block: 1}
        if can_craft:
            # Leave one pick and a minimal portal frame.
            yield {MC + "book": 1, MC + "diamond": 5, MC + "obsidian": 14}
        return
    # Preserve twelve eye equivalents after one fuel and, if needed, one rod.
    eyes = count(pack, MC + "ender_eye")
    for build in range(1 + int(can_craft)):
        base = {MC + "cobblestone": 3} if build else {block: 1}
        rods = max(0, count(pack, ROD) - build)
        powder = max(1, 13 - eyes - 2 * rods)
        needs = {**base, POWDER: powder}
        if rods + build:
            needs[ROD] = min(7, rods + build)
        yield needs
        # Also accept rods in storage when there isn't enough loose powder.
        extra = max(0, (14 - eyes - max(1, count(pack, POWDER))) // 2)
        if extra > rods:
            yield {**base, POWDER: max(1, 13 - eyes - 2 * extra), ROD: extra + build}


def available_pack(client):
    from .station_jobs import _inventory, require

    slots = _inventory(client)
    require(not any(s["count"] for s in slots[:5]), "occupied_crafting_grid")
    return slots[9:45]


def requirements(client, state, pack, kind, block, found, anchor):
    if sum(s["count"] == 0 for s in pack) < 2 or any(row["block"] == block for row in found["found"]):
        return None
    if not station_supplies.plan(client, state, pack, kind):
        return None
    for needs in options(pack, kind, block, bool(tables(found, anchor))):
        if station_supplies.supports(client, state, pack, needs):
            return needs
    return None


def offer(client, state, anchor, kind, block, found, gate):
    pack = available_pack(client)
    if not requirements(client, state, pack, kind, block, found, anchor):
        gate["reason"] = "station_material_reserve"
        return None
    gate.update(reason="provision_station", policy_score=155)
    return LocalOpportunity(OpportunityKind.WORKSTATION, 155, f"provide {kind} at home",
                            location=anchor, target_item=block)


def clear(client, pos):
    from .station_jobs import _stand_block

    x, y, z = pos
    return (_stand_block(client, x, y - 1, z) in {MC + b for b in ("grass_block", "dirt", "stone")}
            and all(_stand_block(client, x + dx, y + dy, z + dz) == MC + "air"
                    for dx, dy, dz in ((0, 0, 0), (0, 1, 0), (1, 0, 0), (-1, 0, 0),
                                       (0, 0, 1), (0, 0, -1))))


def site(client, anchor):
    x, y, z = anchor
    for dx, dz in ((5, 2), (-5, 2), (2, 5), (2, -5), (5, -2), (-5, -2), (-2, 5), (-2, -5)):
        pos = (x + dx, y, z + dz)
        if clear(client, pos):
            return pos
    raise ValueError("no_clear_station_site")


def absent(client, anchor, block):
    from .station_jobs import require

    found = scan(client, anchor, [block])
    require(complete(found, anchor) and all(row["block"] == TABLE for row in found["found"]),
            "station_not_proven_absent")
    return found


def craft(client, anchor, table, block, kind, needs):
    from . import station_jobs as jobs

    jobs.require(jobs.approach_container(client, table), "crafting_unreachable")
    with jobs.exclusive_combat_action(client, blocking=False) as acquired:
        jobs.require(acquired, "controls_busy")
        jobs.safe(client, anchor)
        absent(client, anchor, block)
        before = available_pack(client)
        jobs.require(not jobs.count(before, block) and all(jobs.count(before, k) >= v for k, v in needs.items()),
                     "insufficient_reserve")
        jobs.require(jobs._stand_block(client, *table) == TABLE and open_container(
            client, table, attempts=1, allow_reposition=False), "crafting_unavailable")
        screen = _data(client.transport.dispatch("get_screen", {}))
        sync = screen["sync_id"]
        jobs.require(screen["type"] == "CraftingMenu" and sync > 0 and screen["cursor_empty"] is True,
                     "unexpected_crafting_menu")
        slots = screen["slots"]
        try:
            # Only allocate materials approved by the reserve policy.
            spec = manual_spec(block, needs)
            jobs.require(spec and spec["output"] == 1, "unsupported_station_recipe")
            placements = spec["placements"]
            jobs.require(len(slots) == 46 and not any(s["count"] for s in slots[:10])
                         and all(jobs.count(slots[10:], k) >= v for k, v in needs.items()), "craft_grid_changed")
            jobs.safe(client, anchor)
            jobs.require(try_place_recipe(client, block, placements),
                         "craft_unverified")
        finally:
            current = _data(client.transport.dispatch("get_screen", {}))
            jobs.require(current["sync_id"] == sync and current["type"] == "CraftingMenu"
                         and current["cursor_empty"] is True, "craft_menu_changed")
            client.transport.dispatch("close_screen", {})
        after = jobs._inventory(client)[9:45]
        costs = Counter(item for item, _ in placements)
        jobs.require(jobs.count(after, block) == 1 and all(
            jobs.count(before, k) - jobs.count(after, k) == costs[k] for k in needs), "craft_delta_unverified")


def provide(client, state, job, anchor, kind):
    from . import station_jobs as jobs

    block = job.target_item
    jobs.require(anchor and tuple(job.location) == tuple(anchor), "home_changed")
    caps = _data(client.transport.dispatch("get_version", {}))["capabilities"]
    jobs.require(all(caps.get(c) is True for c in (
        kind + "_v1", "workstation_click_guard_v1", "utility_blocks_v1")), "unsupported_bridge")
    jobs.safe(client, anchor)
    if kind == "enchanting":
        jobs.require(_data(client.transport.dispatch("get_state", {}))["experience_level"] >= 31,
                     "xp_reserve")
    found = absent(client, anchor, block)
    pack = available_pack(client)
    needs = requirements(client, state, pack, kind, block, found, anchor)
    jobs.require(needs, "station_material_reserve")
    pos = site(client, anchor)
    station_supplies.pull(client, state, needs)
    jobs.safe(client, anchor)
    if block not in needs:
        craft(client, anchor, tables(found, anchor)[0], block, kind, needs)
    jobs.require(jobs.approach_container(client, pos), "station_site_unreachable")
    with jobs.exclusive_combat_action(client, blocking=False) as acquired:
        jobs.require(acquired, "controls_busy")
        absent(client, anchor, block)
        jobs.safe(client, anchor)
        n = jobs.count(available_pack(client), block)
        jobs.require(n and clear(client, pos) and select_item(client, block, allow_swap=True),
                     "station_site_or_item_changed")
        place_on_face(client, pos, block, "up")
        jobs.require(jobs._stand_block(client, *pos) == block
                     and jobs.count(jobs._inventory(client)[9:45], block) == n - 1,
                     "station_placement_unverified")
    return f"placed {block} at {pos}"


def run(client, state, job, anchor):
    from . import station_jobs as jobs

    kind = next(k for k, v in jobs.STATIONS.items() if v == job.target_item)
    try:
        detail = provide(client, state, job, anchor, kind)
    except (jobs.PlayerDeathDetected, jobs.SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else type(exc).__name__
        jobs.emit_diagnostic("workstation_visit", station=kind, target=job.target_item,
                             outcome="deferred", reason=reason)
        return False, f"{kind} provisioning deferred ({reason})", 0, 0
    jobs.emit_diagnostic("workstation_visit", station=kind, target=job.target_item,
                         outcome="verified", detail=detail)
    return True, detail, 0, 1
