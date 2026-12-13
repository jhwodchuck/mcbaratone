"""Recover an unused, owner-confirmed single chest from a failed warehouse pair."""

from collections import Counter
import re

from .chest_pairs import _block, observed_dimension
from .warehouse_planner import _active_warehouse, _metadata, _position, warehouse_row_status


_DIM = "minecraft:overworld"


def _confirmed_pairs(catalog, warehouse, owner):
    for slot in catalog.list_slot_reservations(warehouse["warehouse_id"]):
        meta = slot["metadata"]
        pair = slot["paired_coordinates"]
        if (slot["state"] == "blocked" and meta.get("placement_owner") == owner
                and meta.get("blocked_reason") == "placed pair did not open as 54 slots"
                and meta.get("confirmed_coordinates") == sorted(map(list, pair))):
            yield pair, slot["updated_at"]


def _confirmed_sites(catalog, warehouse, owner):
    for pair, updated in _confirmed_pairs(catalog, warehouse, owner):
        for pos in pair:
            yield pos, updated


def recovery_job(catalog, state, home):
    """Choose a blocked category by actual demand. No writes or bridge reads."""
    from .storage_organizer import (
        StorageJob, _container_category, _managed_rows, _near_home, category_for_item,
    )

    owner = getattr(state, "checkpoint_dir", None)
    if not owner:
        return None
    warehouse = next((w for w in catalog.list_warehouses()
                      if w["dimension"] == _DIM and _active_warehouse(w)), None)
    if not warehouse or not _near_home(warehouse["anchor"], home):
        return None
    blocked, needs_intake = warehouse_row_status(catalog, warehouse["warehouse_id"])
    blocked.discard("intake")
    if not blocked or needs_intake:
        return None
    sites = dict(_confirmed_sites(catalog, warehouse, str(owner)))
    if not sites:
        return None
    demand = Counter()
    empty = []
    for row in _managed_rows(catalog):
        pos = _position(row)
        if row["dimension"] != _DIM or not _near_home(pos, home):
            continue
        category = _container_category(row)
        if (pos in sites and not category and row["container_type"] == "minecraft:chest"
                and row["purpose"] in {"general_storage", "checkpointed_storage"}
                and row["capacity_slots"] == 27 and row["occupied_slots"] == 0
                and (row["last_inventory_scan"] or 0) >= sites[pos]
                and not _metadata(row).get("paired_coordinates")):
            empty.append(pos)
        for item, count in catalog.container_inventory(pos, dimension=_DIM).items():
            key = category_for_item(item)
            if key in blocked and key != category:
                demand[key] += count
    if empty and demand:
        return StorageJob(_DIM, max(demand, key=demand.get), "reuse an unjoined warehouse single",
                          destination=min(empty), recover_single=True)
    return None


def priority_recovery(client, state, home):
    """Only expedite the one verified fallback, never routine expansion."""
    from .storage_organizer import catalog_for, plan_storage_job
    from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    if not getattr(state, "checkpoint_dir", None):
        return False
    try:
        catalog = catalog_for(client, state)
        if not recovery_job(catalog, state, home):
            return False
        job = plan_storage_job(catalog, dimension=_DIM, home=home)
        return job is None or job.destination is None
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def verify_recovery(client, catalog, state, home, job, owner):
    """Only assign a category after observing the exact single while leased."""
    from .storage_organizer import (
        QuartermasterCycleResult, _container_lease_key, _observe, _open_snapshot, harness_ops,
    )

    pos = job.destination
    key = _container_lease_key(_DIM, pos)
    if not catalog.acquire_lease(key, owner, ttl_seconds=180):
        return QuartermasterCycleResult(False, "warehouse single is leased")
    try:
        if (observed_dimension(client) != _DIM or recovery_job(catalog, state, home) != job
                or _block(client, pos)[:2] != ("minecraft:chest", "single")):
            return QuartermasterCycleResult(False, "warehouse single not verified")
        data, size = _open_snapshot(client, pos)
        try:
            if (size != 27 or observed_dimension(client) != _DIM
                    or _block(client, pos)[:2] != ("minecraft:chest", "single")
                    or recovery_job(catalog, state, home) != job):
                return QuartermasterCycleResult(False, "warehouse single changed during inspection")
            occupied = any(s["count"] for s in data["slots"] if s["slot"] < size)
            _observe(client, catalog, pos, _DIM, data, size, category="" if occupied else job.category)
        finally:
            harness_ops.close_container(client)
        if occupied:
            return QuartermasterCycleResult(False, "warehouse single no longer empty")
        catalog.record_event(pos, "warehouse_single_recovered", dimension=_DIM,
                             details={"category": job.category, "capacity_slots": size})
        return QuartermasterCycleResult(True, f"verified existing 27-slot single for {job.category}")
    finally:
        catalog.release_lease(key, owner)


def storage_failure(exc):
    """Expose known storage outcomes without passing arbitrary errors to job history."""
    detail = str(exc)
    if isinstance(exc, RuntimeError):
        if re.fullmatch(r"the planned [a-z_]{1,24} warehouse frontier is blocked", detail):
            return detail
        if re.fullmatch(r"could not open storage at \(-?\d+, -?\d+, -?\d+\)", detail):
            return detail
        if detail in {
            "the planned warehouse double chest position is blocked",
            "could not verify the planned warehouse site and its neighbors",
            "placed chest pair did not verify as a 54-slot container",
            "no free carrying slot or matching source stack",
            "category destination has no free slots",
            "planned storage lies outside the home area",
            "the planned warehouse site overlaps protected player storage",
            "could not craft the chests needed for warehouse expansion",
            "could not place or resume the planned warehouse double chest",
        }:
            return detail
    return f"{type(exc).__name__}: {detail}"


def separate_overflow(client, catalog, state, pos):
    """Allow gear in the other confirmed single only while both remain separate."""
    from .storage_organizer import _container_category, _managed_rows
    from .warehouse_planner import _player_sites

    owner = getattr(state, "checkpoint_dir", None)
    if not owner:
        return False
    rows = [r for r in catalog.list_containers() if r["dimension"] in (_DIM, "overworld")]
    if any(cell == pos for _, cell in _player_sites(rows)):
        return False
    managed = {_position(r): r for r in _managed_rows(catalog) if r["dimension"] == _DIM}
    target = managed.get(pos)
    if (not target or _container_category(target) or target.get("status") in ("missing", "legacy_empty")
            or target.get("purpose") not in {"general_storage", "checkpointed_storage"}):
        return False
    for warehouse in catalog.list_warehouses():
        if warehouse["dimension"] != _DIM or not _active_warehouse(warehouse):
            continue
        for pair, _ in _confirmed_pairs(catalog, warehouse, str(owner)):
            if len(pair) != 2 or pos not in pair:
                continue
            neighbor = pair[1] if pair[0] == pos else pair[0]
            row = managed.get(neighbor)
            if (not row or neighbor[1] != pos[1] or not _container_category(row)
                    or sum(abs(a - b) for a, b in zip(pos, neighbor)) != 1):
                continue
            if (all(r.get("container_type") == "minecraft:chest" and r.get("capacity_slots") == 27
                    and not _metadata(r).get("paired_coordinates") for r in (target, row))
                    and observed_dimension(client) == _DIM
                    and _block(client, neighbor)[:2] == ("minecraft:chest", "single")
                    and _block(client, pos)[:2] == ("minecraft:chest", "single")):
                return True
    return False
