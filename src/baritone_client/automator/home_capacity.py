"""Add one reachable wall shelf when a crowded starter house runs out of slots."""

from ..common import container_reads, crafting, crafting_workstation, harness_ops, inventory
from ..common import pearl_shelter as shelter
from ..common.chest_pairs import _FACING, complete_screen
from ..common.combat_action import exclusive_combat_action
from ..common.food_return import _return
from ..common.home_surface import bind_home_surface
from ..common.path_lighting import INTERRUPTS, _read
from ..common.resources import PLANK_ITEMS
from ..common.storage_access import unavailable
from ..common.storage_catalog import catalog_for
from ..common.storage_organizer import _metadata
from ..observability import emit_diagnostic
from . import mining_storage, pack_supplies
from .expedition_observation import expedition_identity
from .spent_gear import _home_rows, reserved_home_cells

CHEST = pack_supplies.CHEST
WORLD = "minecraft:overworld"


def _plan(state, catalog, anchor):
    record = state.custom_data.get("mining_storage", {})
    lower = shelter._point(record.get("chest"))
    walls = dict(mining_storage._house_cells(state, anchor))
    if lower not in walls or ("pending_full" in record and shelter._point(record["pending_full"]) != lower):
        return
    x, y, z = lower
    target = x, y + 1, z
    excluded = reserved_home_cells(catalog) | unavailable(state)
    if lower in excluded or target in excluded:
        return
    full = set()
    for cell, row, room in _home_rows(catalog, anchor):
        if cell == target:
            return
        if cell in excluded or row.get("purpose") not in ("general_storage", "mining_overflow", "checkpointed_storage"):
            continue
        if room is not None and room > 1:
            return
        meta = _metadata(row)
        if (cell in walls and room == 0 and row.get("capacity_slots") == 27
                and row.get("container_type") == CHEST and row.get("dimension") == WORLD
                and meta.get("fleet_managed", True) is True and meta.get("player_owned", False) is False
                and meta.get("canonical_coordinate", cell) in (cell, list(cell))):
            if cell != lower or row.get("purpose") == "mining_overflow":
                full.add(cell)
    if lower not in full or len(full) < 2:
        return
    wx, _, wz = walls[lower]
    return lower, target, (wx, y + 1, wz), sorted(full - {lower})


def _single(client, cell):
    block = _read(client, "get_block", **dict(zip("xyz", cell)))
    props = block.get("state", {})
    return (block.get("loaded") is True and block.get("id") == CHEST
            and props.get("type") == "single" and props.get("waterlogged") == "false")


def _floor_fallback(client, plan):
    """An impossible shelf must not starve ordinary storage expansion.

    Stand selection treats failed reads as blocked. Check the entire small
    footprint for loaded blocks before treating a refusal as conclusive.
    A chest already above the lower one may have lost its receipt.
    """
    lower, target, _, peers = plan
    if not _single(client, lower) or shelter._block(client, target) not in shelter.AIR:
        return False
    for x, y, z in (lower, *peers):
        for dx, dz in _FACING.values():
            for dy in range(-1, 4):
                block = shelter._block(client, (x+dx, y+dy, z+dz))
                if not block.startswith("minecraft:") or block == "minecraft:void_air":
                    return False
    return True


def _site(client, plan):
    lower, target, wall, _ = plan
    x, y, z = target
    # Keep both inventories accessible from a proper full-block stand. No
    # climbing onto the lower chest, no obstruction of a floor or doorway.
    if (not _single(client, lower) or shelter._block(client, target) not in shelter.AIR
            or shelter._block(client, (x, y+1, z)) not in shelter.AIR
            or shelter._block(client, wall) not in set(PLANK_ITEMS) | {"minecraft:stone", "minecraft:cobblestone"}
            or not any(s[1] == y-1 for s in container_reads._stand_candidates(client, lower))):
        return
    stands = []
    for dx, dz in _FACING.values():
        cell = x+dx, y, z+dz
        if shelter._block(client, cell) in (CHEST, "minecraft:trapped_chest", "minecraft:void_air", ""):
            return
        if container_reads._safe_stand(client, cell):
            stands.append(cell)
    if stands:
        return stands[0]


def _safe(client, state, anchor, catalog):
    identity = expedition_identity(state, _read(client, "get_state"))
    screen = _read(client, "get_screen")
    here = shelter._here(client)
    return (identity and identity.stable_hash == catalog.world_id and here is not None
            and type(screen.get("sync_id")) is int and screen["sync_id"] == 0 and screen.get("cursor_empty") is True
            and mining_storage._at_home(client, anchor) and shelter._safe(client, here))


def _inspect(client, catalog, pos, *, empty=False):
    if not _single(client, pos):
        return False
    raw = container_reads.open_verified_container(client, pos, attempts=1, allow_recovery_access=False)
    if raw is None:
        return False
    try:
        menu = complete_screen(raw, 27)
        if (type(menu.get("sync_id")) is not int or menu["sync_id"] <= 0
                or menu.get("cursor_empty") is not True or not _single(client, pos)):
            return False
        slots = [s for s in menu["slots"] if s["slot"] < 27]
        if not all((s["count"] == 0) == empty for s in slots):
            return False
        if empty:
            catalog.observe_inventory(pos, slots, dimension=WORLD, capacity_slots=27, purpose="mining_overflow")
        return True
    finally:
        harness_ops.close_container(client)


def _fund(client, state, anchor):
    plain, free = pack_supplies._pack(client)
    if plain[CHEST]:
        return True
    if not free:
        return False
    if sum(plain[k] for k in PLANK_ITEMS) < pack_supplies.PLANK_TARGET:
        if not pack_supplies.supply_capacity(client, state, anchor, managed_only=True):
            return False
        plain, free = pack_supplies._pack(client)
        if plain[CHEST]:
            return True
    boards = sum(plain[k] for k in PLANK_ITEMS)
    if not free or boards < pack_supplies.PLANK_TARGET or crafting_workstation.reuse_table(client) is not True:
        return False
    try:
        if not crafting.execute_grid(client, CHEST, 1):
            return False
    finally:
        harness_ops.close_container(client)
    after, _ = pack_supplies._pack(client)
    return after[CHEST] == 1 and sum(after[k] for k in PLANK_ITEMS) == boards - 8


def _expand(client, state, anchor, catalog, plan, evidence):
    lower, target, wall, peers = plan
    if not mining_storage._at_home(client, anchor):
        if not pack_supplies._near(client, anchor):
            return "away"
        _return(client, *anchor, state)
    if not _safe(client, state, anchor, catalog):
        return "unsafe"
    stand = _site(client, plan)
    if not stand:
        return "no_safe_shelf"
    peer = next((p for p in peers if next(container_reads._stand_candidates(client, p), None)), None)
    if not peer:
        return "no_accessible_peer"
    for pos in (peer, lower):
        if (not _safe(client, state, anchor, catalog) or not _inspect(client, catalog, pos)
                or not _safe(client, state, anchor, catalog)):
            return "fullness_unverified"
        evidence["full"].append(pos)
    emit_diagnostic("pack_space", outcome="capacity_verified", **evidence)
    if not _fund(client, state, anchor):
        return "materials_unverified"
    if not _safe(client, state, anchor, catalog) or not shelter._stand(client, stand):
        return "stand_unreachable"
    with exclusive_combat_action(client, blocking=False, wait_seconds=.35) as owned:
        if not owned or not _safe(client, state, anchor, catalog):
            return "controls_busy"
        before, _ = pack_supplies._pack(client)
        if not before[CHEST] or not inventory.select_item(client, CHEST, allow_swap=True):
            return "chest_unavailable"
        if (_plan(state, catalog, anchor) != plan or _site(client, plan) != stand
                or not _safe(client, state, anchor, catalog) or shelter._here(client) != stand):
            return "site_changed"
        face = next(f for f, (dx, dz) in _FACING.items() if (wall[0]+dx, wall[1], wall[2]+dz) == target)
        _read(client, "place_block", **dict(zip("xyz", target)), block=CHEST, expected_item=CHEST, support_face=face)
        after, _ = pack_supplies._pack(client)
        if before[CHEST] - after[CHEST] != 1 or not _single(client, target) or not _single(client, lower):
            return "placement_unverified"
    # A missing receipt or a changed lower lock must never allow another
    # shelf to be placed elsewhere on the next attempt.
    if not _safe(client, state, anchor, catalog) or not _inspect(client, catalog, target, empty=True):
        return "shelf_open_unverified"
    record = state.custom_data["mining_storage"]
    record.update(chest=list(target), pending_full=list(target))
    if not state.save_checkpoint(inventory.get_inventory(client)):
        return "checkpoint_failed"
    if not _safe(client, state, anchor, catalog) or not _inspect(client, catalog, lower):
        return "lower_open_unverified"
    return "verified"


def expand_if_needed(client, state, anchor, required):
    """Return True after any shelf attempt so the caller cannot expand twice."""
    if not getattr(state, "checkpoint_dir", None) or not state.custom_data.get("mining_storage"):
        return False
    evidence = dict(required=required, full=[])
    try:
        catalog = catalog_for(client, state)
        plan = _plan(state, catalog, anchor)
        if not plan:
            return False
        evidence["attempted"] = [plan[1]]
        if mining_storage._at_home(client, anchor) and _safe(client, state, anchor, catalog):
            # Only yield before any movement, chest visit or funding attempt.
            if (not _site(client, plan) or not any(next(container_reads._stand_candidates(client, p), None)
                                                  for p in plan[3])) and _floor_fallback(client, plan):
                emit_diagnostic("pack_space", outcome="shelf_deferred", reason="no_shelf_access", **evidence)
                return False
        bind_home_surface(client, state)
        with shelter.movement_guard(client):
            reason = _expand(client, state, anchor, catalog, plan, evidence)
    except INTERRUPTS:
        raise
    except Exception as exc:
        reason = type(exc).__name__
    emit_diagnostic("pack_space", outcome="shelf_added" if reason == "verified" else "shelf_deferred",
                    reason=reason, **evidence)
    return True
