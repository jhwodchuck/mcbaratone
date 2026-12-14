"""Bounded, leased storage maintenance for the fleet Quartermaster role."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from . import harness_ops
from .chest_pairs import chest_partner, complete_screen, observed_dimension
from .container_reads import open_verified_container
from .container_transfer import deposit_stack_respecting_reserve, withdraw_bounded_items
from .inventory import count_item, craft, get_inventory
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .storage_catalog import StorageCatalog, catalog_for
from .storage_access import AccessRefused, PlacementRefused, defer_access, unavailable
from .storage_safety import storage_travel_safe
from .warehouse_planner import (
    _active_warehouse,
    _metadata,
    _player_sites,
    _position,
    ensure_warehouse_layout,
    mark_slot_blocked,
    planned_slot_is_obstructed,
    reserve_category_slot,
    slot_obstruction,
    warehouse_row_status,
)
from .warehouse_placement import create_double_chest_at
from .warehouse_recovery import recovery_job, storage_failure, verify_recovery


Position = Tuple[int, int, int]
MAX_BATCH_STACKS = 12
MANAGED_PURPOSES = {
    "checkpointed_storage",
    "emergency_overflow",
    "general_storage",
    "intake",
    "legacy",
    "legacy_storage",
}


@dataclass(frozen=True)
class StorageJob:
    """One catalog-derived storage action."""

    dimension: str
    category: str
    reason: str
    source: Optional[Position] = None
    destination: Optional[Position] = None
    capacity_only: bool = False
    retire_source_when_empty: bool = False
    corrects_misfiled_items: bool = False
    recover_single: bool = False


@dataclass(frozen=True)
class QuartermasterCycleResult:
    """Durable evidence returned by one bounded Quartermaster cycle."""

    success: bool
    detail: str
    items_moved: int = 0
    stacks_moved: int = 0
    double_chests_created: int = 0
    free_slots_added: int = 0
    total_items_moved: int = 0


def category_for_item(item_id: str) -> str:
    """Classify an item into one broad, stable warehouse category."""
    item = str(item_id).split(":", 1)[-1]
    if any(token in item for token in (
        "raw_iron", "raw_gold", "raw_copper", "iron_ingot", "gold_ingot", "copper_ingot",
        "diamond", "emerald", "coal", "redstone", "lapis", "quartz", "ancient_debris",
        "netherite",
    )):
        return "ores"
    if any(token in item for token in ("_log", "_wood", "planks", "sapling", "stick", "bamboo")):
        return "wood"
    if any(token in item for token in (
        "bread", "beef", "porkchop", "chicken", "mutton", "rabbit", "potato", "carrot",
        "apple", "wheat", "beetroot", "melon", "pumpkin", "seeds",
    )):
        return "food"
    if item.endswith((
        "_pickaxe", "_axe", "_shovel", "_hoe", "_sword", "_helmet", "_chestplate",
        "_leggings", "_boots",
    )) or item in {"bow", "crossbow", "shield", "shears", "fishing_rod"}:
        return "tools"
    if any(token in item for token in (
        "leather", "string", "bone", "rotten_flesh", "gunpowder", "spider_eye", "blaze_",
        "ender_pearl", "slime_ball",
    )):
        return "mob_drops"
    if any(token in item for token in (
        "nether_", "end_", "chorus", "shulker", "elytra", "dragon_", "ghast_",
        "magma_cream", "prismarine", "heart_of_the_sea", "nautilus", "totem_of_undying",
    )):
        return "rare"
    if any(token in item for token in (
        "cobblestone", "stone", "dirt", "sand", "gravel", "glass", "brick", "concrete",
        "terracotta", "deepslate",
    )):
        return "building"
    return "misc"


def _container_category(record: Mapping[str, Any]) -> str:
    metadata = _metadata(record)
    category = str(metadata.get("category", "")).strip().lower()
    if category:
        return category
    for value in (record.get("purpose"), record.get("label")):
        text = str(value or "").strip().lower()
        if text.startswith("quartermaster:"):
            return text.split(":", 1)[1]
    return ""


def _fleet_managed(record: Mapping[str, Any]) -> bool:
    metadata = _metadata(record)
    canonical = metadata.get("canonical_coordinate")
    if metadata.get("player_owned") is True or (canonical and tuple(canonical) != _position(record)):
        return False
    if metadata.get("fleet_managed") is True:
        return True
    tags = {str(value).lower() for value in metadata.get("tags", [])}
    purpose = str(record.get("purpose") or "").lower()
    return bool(
        purpose in MANAGED_PURPOSES
        or purpose.startswith("fleet_")
        or purpose.startswith("quartermaster:")
        or tags.intersection({"fleet", "storage", "home", "intake"})
    )


def _free_slots(record: Mapping[str, Any]) -> int:
    try:
        capacity = max(0, int(record.get("capacity_slots", 0) or 0))
        occupied = max(0, int(record.get("occupied_slots", 0) or 0))
    except (TypeError, ValueError):
        return 0
    return max(0, capacity - occupied)


def _near_home(position: Sequence[float], home: Position) -> bool:
    return (
        math.hypot(position[0] - home[0], position[2] - home[2]) <= 32
        and abs(position[1] - home[1]) <= 8
    )


def _managed_rows(catalog):
    rows = list(catalog.list_containers())
    protected = _player_sites(rows)
    return (row for row in rows if _fleet_managed(row)
            and (row.get("container_type") == "minecraft:barrel"
                 or (row["dimension"], _position(row)) not in protected))


def plan_storage_job(
    catalog: StorageCatalog,
    *,
    dimension: Optional[str] = None,
    home: Optional[Position] = None,
    deferred=frozenset(),
) -> Optional[StorageJob]:
    """Choose the highest-value safe job from last-known catalog state."""
    if home is not None:
        dimension = "minecraft:overworld"
    records = [
        record
        for record in _managed_rows(catalog)
        if (home is None or _near_home(_position(record), home))
        and (dimension is None or str(record["dimension"]) == str(dimension))
    ]
    # Filter only after ownership and possible player halves were resolved.
    # An inaccessible category chest is not evidence that we need a new one.
    exhausted = {(r["dimension"], _container_category(r)) for r in records if _position(r) in deferred}
    exhausted.update(("minecraft:overworld", key) for key in deferred if isinstance(key, str))
    all_records = records
    records = [r for r in records if _position(r) not in deferred]
    warehouses = catalog.list_warehouses()
    record_dimensions = tuple(dict.fromkeys(str(record["dimension"]) for record in records))
    for dimension in record_dimensions:
        matching_warehouses = [
            warehouse
            for warehouse in warehouses
            if str(warehouse["dimension"]) == dimension and _active_warehouse(warehouse)
        ]
        if home is not None and matching_warehouses and not _near_home(matching_warehouses[0]["anchor"], home):
            return None
        if not matching_warehouses:
            if "intake" in deferred:
                return None
            pressure_source = None
            if home is not None:
                scanned = [r for r in all_records if r.get("capacity_slots") in (27, 54)]
                capacity = sum(r["capacity_slots"] for r in scanned)
                if not capacity or sum(_free_slots(r) for r in scanned) * 5 > capacity:
                    return None
                scanned = [r for r in scanned if _position(r) not in deferred]
                if not scanned:
                    return None
                pressure_source = _position(min(scanned, key=lambda r: _free_slots(r) / r["capacity_slots"]))
            return StorageJob(
                dimension,
                "intake",
                "fleet-managed storage exists but the warehouse intake is not established",
                source=pressure_source,
                capacity_only=True,
            )
        warehouse = matching_warehouses[0]
        unavailable, needs_intake = warehouse_row_status(catalog, str(warehouse["warehouse_id"]))
        exhausted.update((dimension, key) for key in unavailable)
        if needs_intake and "intake" in deferred:
            return None
        if needs_intake:
            return StorageJob(
                str(warehouse["dimension"]),
                "intake",
                "the warehouse intake pair is reserved but not yet verified",
                capacity_only=True,
            )
    destinations: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for record in records:
        category = _container_category(record)
        if category and _free_slots(record) > 0:
            destinations.setdefault((str(record["dimension"]), category), []).append(record)

    candidates: list[tuple[int, StorageJob]] = []
    for record in records:
        position = _position(record)
        dimension = str(record["dimension"])
        inventory = catalog.container_inventory(position, dimension=dimension)
        if not inventory:
            continue
        source_category = _container_category(record)
        purpose = str(record.get("purpose") or "").lower()
        movable: dict[str, int] = {}
        for item_id, count in inventory.items():
            category = category_for_item(item_id)
            if source_category and source_category == category:
                continue
            movable[category] = movable.get(category, 0) + int(count)
        if not movable:
            # An empty expansion pair already provides the category's reserve.
            room = destinations.get((dimension, source_category), [])
            if source_category and source_category != "intake" and (
                dimension, source_category
            ) not in exhausted and not any(
                _free_slots(other) * 5 > other["capacity_slots"] for other in room
            ):
                candidates.append((120, StorageJob(
                    dimension, source_category, "managed category storage is above 80 percent occupancy",
                    source=position, capacity_only=True,
                )))
            continue

        eligible = [
            key for key in movable
            if (dimension, key) not in exhausted or destinations.get((dimension, key))
        ]
        if not eligible:
            continue
        if home is not None:
            eligible = [key for key in eligible if destinations.get((dimension, key))] or eligible
        category = max(eligible, key=movable.get)
        destination = next(
            (
                _position(candidate)
                for candidate in destinations.get((dimension, category), [])
                if _position(candidate) != position
            ),
            None,
        )
        priority = 220 if purpose in {"intake", "emergency_overflow"} else 190
        if purpose in {"legacy", "legacy_storage", "checkpointed_storage"}:
            priority += 20
        job = StorageJob(
            dimension, category,
            f"{movable[category]} {category} items are in {purpose or 'uncategorized fleet storage'}",
            source=position, destination=destination,
            retire_source_when_empty=purpose in {"legacy", "legacy_storage"},
            corrects_misfiled_items=bool(source_category and source_category != category),
        )
        if home is not None and destination is not None:
            priority += 100
        candidates.append((priority + min(50, movable[category] // 16), job))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _home_job(client: Any, catalog: StorageCatalog, home: Position, state=None) -> Optional[StorageJob]:
    from .food_workstation import _fresh_safe_position, _near_home as at_base

    here = _fresh_safe_position(client, require_grounded=True)
    if here is None or not _near_home(here, home) or here[1] < home[1] - 2:
        return None
    deferred = unavailable(state)
    job = plan_storage_job(catalog, dimension="minecraft:overworld", home=home, deferred=deferred)
    if job and job.category == "intake" and job.capacity_only:
        # A new warehouse is anchored near the player. Start it at the base.
        if not at_base(here, home):
            return None
    if state is not None and (job is None or job.destination is None):
        recovery = recovery_job(catalog, state, home)
        if recovery and recovery.destination not in deferred:
            return recovery
    return job


def quartermaster_work_available(client: Any, state: Any, *, home: Optional[Position] = None) -> bool:
    """Return whether the shared catalog currently advertises useful work."""
    try:
        if home is not None:
            return _home_job(client, catalog_for(client, state), home, state) is not None
        live = client.transport.dispatch("get_state", {})
        dimension = str(live.get("dimension") or "minecraft:overworld")
        return plan_storage_job(
            catalog_for(client, state),
            dimension=dimension,
        ) is not None
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def _open_snapshot(client: Any, position: Position) -> tuple[dict[str, Any], int]:
    live = client.transport.dispatch("get_state", {})
    if not storage_travel_safe(live):
        raise RuntimeError("storage work is below the health or hunger margin")
    screen = open_verified_container(client, position, attempts=1, allow_recovery_access=False)
    if screen is None:
        raise AccessRefused(position)
    try:
        data = dict(complete_screen(screen))
    except ValueError:
        harness_ops.close_container(client)
        raise
    if "sync_id" not in data and isinstance(screen, Mapping):
        data["sync_id"] = screen.get("sync_id")
    return data, len(data["slots"]) - 36


def _checked_slots(data, size, sync_id):
    try:
        screen = complete_screen(data, size)
    except ValueError as exc:
        raise RuntimeError("incomplete storage screen") from exc
    actual = screen.get("sync_id", data.get("sync_id"))
    if type(sync_id) is not int or sync_id <= 0 or type(actual) is not int or actual != sync_id:
        raise RuntimeError("missing or changed storage sync ID")
    return screen["slots"]


def _observe(
    client: Any,
    catalog: StorageCatalog,
    position: Position,
    dimension: str,
    data: Mapping[str, Any],
    container_slots: int,
    *,
    category: str = "",
) -> Dict[str, int]:
    slots = _checked_slots(data, container_slots, data.get("sync_id"))
    partner = chest_partner(client, position) if container_slots == 54 else None
    return catalog.observe_inventory(
        position,
        [item for item in slots if int(item.get("slot", -1)) < container_slots],
        dimension=dimension,
        capacity_slots=container_slots,
        verified_partner=partner if partner and observed_dimension(client) == dimension else None,
        label=f"quartermaster:{category}" if category else None,
        purpose=f"quartermaster:{category}" if category else None,
    )


def _fetch_chest_planks(client: Any, catalog: StorageCatalog, home: Position, needed: int) -> None:
    """Visit one managed home chest for the outstanding building materials."""
    from .resources import PLANK_ITEMS

    carried = get_inventory(client)
    if sum(carried.get(item, 0) for item in PLANK_ITEMS) >= needed:
        return
    sources = []
    for row in _managed_rows(catalog):
        pos = _position(row)
        if row["dimension"] != "minecraft:overworld" or not _near_home(pos, home):
            continue
        inventory = catalog.container_inventory(pos, dimension=row["dimension"])
        planks = sum(inventory.get(item, 0) for item in PLANK_ITEMS)
        if planks:
            sources.append((planks, -math.dist(home, pos), pos))
    if not sources:
        return
    _, _, pos = max(sources)
    moved = withdraw_bounded_items(client, pos, PLANK_ITEMS, target_total=needed, allow_recovery_access=False)
    if moved < 0:
        raise RuntimeError("could not verify warehouse plank stock")
    # Refresh the source even if it no longer contained the listed planks.
    snapshot, slots = _open_snapshot(client, pos)
    try:
        _observe(client, catalog, pos, "minecraft:overworld", snapshot, slots)
    finally:
        harness_ops.close_container(client)


def _create_category_storage(
    client: Any,
    state: Any,
    catalog: StorageCatalog,
    category: str,
    dimension: str,
    *, home: Optional[Position] = None,
) -> Position:
    warehouse, layout = ensure_warehouse_layout(client, catalog, dimension)
    reservation = reserve_category_slot(catalog, warehouse, layout, category)
    first, second = tuple(reservation["paired_coordinates"])
    if home is not None and not all(_near_home(pos, home) for pos in (first, second)):
        raise RuntimeError("planned storage lies outside the home area")
    protected = _player_sites(catalog.list_containers())
    if any((dimension, pos) in protected for pos in (first, second)):
        mark_slot_blocked(catalog, warehouse, reservation, "protected player storage")
        raise RuntimeError("the planned warehouse site overlaps protected player storage")
    reservation_metadata = dict(reservation["metadata"])
    confirmed = {
        tuple(position)
        for position in reservation_metadata.get("confirmed_coordinates", ())
        if isinstance(position, (list, tuple)) and len(position) == 3
    }
    runtime_confirmed = set(getattr(state, "_warehouse_partial_coordinates", ()))
    confirmed &= runtime_confirmed
    # A previous attempt can have placed both halves but failed to open
    # them. Reinspect that exact pair instead of treating it as a partial.
    complete = confirmed == {first, second} and chest_partner(client, first) == second
    for position in (() if complete else sorted(confirmed)):
        if "chest" not in harness_ops._block_at(client, *position):
            continue
        try:
            data, container_slots = _open_snapshot(client, position)
        except AccessRefused as exc:
            raise PlacementRefused(category) from exc
        contents = any(s["count"] for s in data["slots"] if s["slot"] < container_slots)
        harness_ops.close_container(client)
        if container_slots != 27 or contents:
            mark_slot_blocked(
                catalog, warehouse, reservation,
                "confirmed partial chest was replaced, joined, or populated",
                metadata=reservation_metadata,
            )
            raise RuntimeError("the confirmed partial warehouse chest is not empty")
    obstruction = slot_obstruction(
        client, (first, second), allowed_existing=tuple(confirmed)
    )
    if obstruction is None:
        raise RuntimeError("could not verify the planned warehouse site and its neighbors")
    if obstruction:
        mark_slot_blocked(
            catalog, warehouse, reservation,
            "obstructed or unsupported exact coordinates",
            metadata=reservation_metadata,
        )
        raise RuntimeError("the planned warehouse double chest position is blocked")

    def record_placed(position: Position) -> None:
        confirmed.add(tuple(position))
        runtime_confirmed.add(tuple(position))
        setattr(state, "_warehouse_partial_coordinates", runtime_confirmed)
        reservation_metadata.update(
            confirmed_coordinates=[list(value) for value in sorted(confirmed)],
            placement_owner=str(getattr(state, "checkpoint_dir", "quartermaster-controller")),
        )
        catalog.update_slot_reservation_state(
            str(warehouse["warehouse_id"]),
            str(reservation["zone"]),
            category,
            int(reservation["slot_index"]),
            "building",
            metadata=reservation_metadata,
        )

    required_chests = sum(
        "chest" not in harness_ops._block_at(client, *position)
        for position in (first, second)
    )
    carried = count_item(client, "minecraft:chest")
    if home is not None and carried < required_chests:
        _fetch_chest_planks(client, catalog, home, 8 * (required_chests - carried))
    for _ in range(required_chests - carried):
        if not craft(client, "minecraft:chest", 1):
            raise RuntimeError("could not craft the chests needed for warehouse expansion")
    created = complete or create_double_chest_at(
        client,
        first,
        second,
        allowed_existing=tuple(confirmed),
        on_placed=record_placed,
    )
    if not created:
        if planned_slot_is_obstructed(
            client, (first, second), allowed_existing=tuple(confirmed)
        ):
            mark_slot_blocked(
                catalog, warehouse, reservation,
                "obstructed or unsupported exact coordinates",
                metadata=reservation_metadata,
            )
        raise PlacementRefused(category)
    try:
        data, container_slots = _open_snapshot(client, first)
    except AccessRefused as exc:
        raise PlacementRefused(category) from exc
    if container_slots != 54:
        harness_ops.close_container(client)
        mark_slot_blocked(
            catalog, warehouse, reservation,
            "placed pair did not open as 54 slots",
            metadata=reservation_metadata,
        )
        raise RuntimeError("placed chest pair did not verify as a 54-slot container")
    try:
        slots = _checked_slots(data, 54, data.get("sync_id"))
        protected = _player_sites(catalog.list_containers())
        if (any(s["slot"] < 54 and s["count"] for s in slots)
                or chest_partner(client, first) != second or observed_dimension(client) != dimension
                or any((dimension, p) in protected for p in (first, second))):
            raise PlacementRefused(category)
    finally:
        harness_ops.close_container(client)
    logical_id = f"{warehouse['warehouse_id']}:{category}:{reservation['slot_index']}"
    metadata = {
        "fleet_managed": True,
        "category": category,
        "warehouse_id": str(warehouse["warehouse_id"]),
        "warehouse_zone": str(reservation["zone"]),
        "warehouse_row": int(reservation["metadata"]["row"]),
        "warehouse_slot_index": int(reservation["slot_index"]),
        "logical_container_id": logical_id,
        "paired_coordinates": [list(first), list(second)],
        "canonical_coordinate": list(first),
    }
    for position in (first, second):
        catalog.register_container(
            position,
            dimension=dimension,
            label=f"quartermaster:{category}",
            purpose=f"quartermaster:{category}",
            metadata=metadata,
        )
    _observe(client, catalog, first, dimension, data, container_slots, category=category)
    catalog.record_event(
        first,
        "storage_created",
        dimension=dimension,
        details={"category": category, "capacity_slots": 54, "paired": list(second)},
    )
    catalog.update_slot_reservation_state(
        str(warehouse["warehouse_id"]),
        str(reservation["zone"]),
        category,
        int(reservation["slot_index"]),
        "verified",
        metadata={**reservation_metadata, "logical_container_id": logical_id},
    )
    return first


def _transfer_category_batch(
    client: Any,
    catalog: StorageCatalog,
    job: StorageJob,
    destination: Position,
) -> tuple[int, int, bool]:
    if job.source is None or job.source == destination:
        return 0, 0, False
    player_before = get_inventory(client)
    destination_data, destination_slots = _open_snapshot(client, destination)
    try:
        if destination_slots == 54 and sum(abs(a - b) for a, b in zip(job.source, destination)) == 1:
            if chest_partner(client, destination) in (None, job.source):
                raise RuntimeError("source and destination may share the same inventory")
        destination_before = _observe(
            client, catalog, destination, job.dimension, destination_data, destination_slots, category=job.category,
        )
        destination_free = sum(
            s["slot"] < destination_slots and not s["count"] for s in destination_data["slots"]
        )
    finally:
        harness_ops.close_container(client)
    if destination_free <= 0:
        raise RuntimeError("category destination has no free slots")

    source_data, source_slots = _open_snapshot(client, job.source)
    source_before = _observe(
        client, catalog, job.source, job.dimension, source_data, source_slots
    )
    player_slots = {s["slot"] - source_slots: s for s in source_data["slots"] if s["slot"] >= source_slots}
    room = sum(s["count"] == 0 for s in player_slots.values())
    candidates = [
        item for item in source_data["slots"]
        if item["slot"] < source_slots and item["count"] and category_for_item(item["id"]) == job.category
    ][: min(MAX_BATCH_STACKS, destination_free, room)]
    if not candidates:
        harness_ops.close_container(client)
        raise RuntimeError("no free carrying slot or matching source stack")
    sync_id = source_data.get("sync_id")
    selected_ids = {str(item.get("id")) for item in candidates}
    for item in candidates:
        payload = {"slot": item["slot"], "type": "QUICK_MOVE", "button": 0, "sync_id": sync_id}
        client.transport.dispatch("inventory_click", payload)
        time.sleep(0.05)
    try:
        final = client.transport.dispatch("get_screen", {})
        source_final_data = {"slots": _checked_slots(final, source_slots, sync_id), "sync_id": sync_id}
    finally:
        harness_ops.close_container(client)
    source_after = _observe(
        client, catalog, job.source, job.dimension, source_final_data, source_slots
    )
    destination_data, reopened_size = _open_snapshot(client, destination)
    if reopened_size != destination_slots:
        raise RuntimeError("category destination changed size")
    sync_id = destination_data.get("sync_id")
    # Both handlers expose the same 36 player slots after their container slots.
    # Move only the increase in each slot, including stacks merged into the kit.
    picked_up = {}
    for item in source_final_data["slots"]:
        index = item["slot"] - source_slots
        if index >= 0 and item["id"] in selected_ids:
            previous = player_slots[index]
            previous_count = previous["count"] if previous["id"] == item["id"] else 0
            if item["count"] > previous_count:
                picked_up[index] = (item["id"], item["count"], previous_count)
    for item in _checked_slots(destination_data, destination_slots, sync_id):
        pickup = picked_up.get(item["slot"] - destination_slots)
        if not pickup:
            continue
        item_id, count, retained = pickup
        if item["id"] != item_id or item["count"] != count:
            raise RuntimeError("carried migration batch changed between chests")
        deposit_stack_respecting_reserve(
            client, slot=item["slot"], item_id=item_id, count=count,
            totals={item_id: count}, retains={item_id: retained}, sync_id=sync_id,
        )
    try:
        final = client.transport.dispatch("get_screen", {})
        destination_final_data = {"slots": _checked_slots(final, destination_slots, sync_id), "sync_id": sync_id}
    finally:
        harness_ops.close_container(client)
    destination_after = _observe(
        client, catalog, destination, job.dimension, destination_final_data, destination_slots, category=job.category,
    )
    player_after = get_inventory(client)
    source_loss = 0
    for item_id in selected_ids:
        loss = source_before.get(item_id, 0) - source_after.get(item_id, 0)
        gain = destination_after.get(item_id, 0) - destination_before.get(item_id, 0)
        if player_after.get(item_id, 0) != player_before.get(item_id, 0):
            raise RuntimeError(f"destination could not accept the full {item_id} batch")
        if loss != gain or loss < 0:
            raise RuntimeError(f"item conservation failed for {item_id}")
        source_loss += loss
    remaining_by_slot = {s["slot"]: s["count"] for s in source_final_data["slots"] if s["slot"] < source_slots}
    transferred_stacks = sum(
        remaining_by_slot[item["slot"]] < item["count"] for item in candidates
    )
    if source_loss <= 0:
        raise RuntimeError("storage transfer produced no verified destination delta")
    emptied = sum(source_after.values()) == 0
    catalog.record_event(
        job.source,
        "migration_committed",
        dimension=job.dimension,
        details={
            "destination": list(destination),
            "category": job.category,
            "items_moved": source_loss,
            "stacks_moved": transferred_stacks,
        },
    )
    return source_loss, transferred_stacks, emptied


def _metrics(state: Any) -> Dict[str, int]:
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        custom = {}
        state.custom_data = custom
    metrics = custom.setdefault("quartermaster", {})
    if not isinstance(metrics, dict):
        metrics = {}
        custom["quartermaster"] = metrics
    return metrics


def _add(metrics: Dict[str, int], key: str, amount: int = 1) -> None:
    metrics[key] = max(0, int(metrics.get(key, 0) or 0)) + max(0, int(amount))


def _container_lease_key(dimension: str, position: Position) -> str:
    return f"container:{dimension}:{position[0]}:{position[1]}:{position[2]}"


def run_quartermaster_cycle(client: Any, state: Any, *, home: Optional[Position] = None) -> QuartermasterCycleResult:
    """Run one leased capacity or verified item-migration transaction."""
    from ..automator.end_readiness import bot_name

    catalog = catalog_for(client, state)
    owner = bot_name(state) or str(getattr(state, "checkpoint_dir", "quartermaster-controller"))
    if not catalog.acquire_lease("quartermaster:cycle", owner, ttl_seconds=180.0):
        return QuartermasterCycleResult(False, "another controller owns the Quartermaster lease")
    metrics = _metrics(state)
    try:
        if home is None:
            live = client.transport.dispatch("get_state", {})
            job = plan_storage_job(catalog, dimension=str(live.get("dimension") or "minecraft:overworld"))
        else:
            job = _home_job(client, catalog, home, state)
        if home is not None and job and job.recover_single:
            return verify_recovery(client, catalog, state, home, job, owner)
        if home is not None and job and job.source and job.destination is None:
            # Reopen the pressure source before spending materials on expansion.
            data, slots = _open_snapshot(client, job.source)
            try:
                _observe(client, catalog, job.source, job.dimension, data, slots)
            finally:
                harness_ops.close_container(client)
            refreshed = _home_job(client, catalog, home, state)
            if refreshed != job:
                return QuartermasterCycleResult(False, "storage pressure changed after inspection")

        if job is None:
            return QuartermasterCycleResult(False, "shared catalog has no actionable storage job")
        _add(metrics, "containers_audited")
        destination = job.destination
        created = 0
        free_slots = 0
        if destination is None or job.capacity_only:
            destination = _create_category_storage(
                client, state, catalog, job.category, job.dimension, home=home
            )
            created = 1
            free_slots = 54
            _add(metrics, "double_chests_created")
            _add(metrics, "free_slots_added", 54)
            _add(metrics, "catalog_entries_refreshed", 2)
        if job.capacity_only:
            _add(metrics, "cycles")
            return QuartermasterCycleResult(
                True,
                f"created and verified 54 slots of {job.category} capacity",
                double_chests_created=created,
                free_slots_added=free_slots,
                total_items_moved=int(metrics.get("items_moved", 0) or 0),
            )

        positions = [position for position in (job.source, destination) if position]
        lease_keys = sorted(
            {_container_lease_key(job.dimension, position) for position in positions}
        )
        acquired: list[str] = []
        try:
            for lease_key in lease_keys:
                if not catalog.acquire_lease(lease_key, owner, ttl_seconds=180.0):
                    raise RuntimeError(
                        "source or destination storage is leased by another controller"
                    )
                acquired.append(lease_key)
            items_moved, stacks_moved, emptied = _transfer_category_batch(
                client, catalog, job, destination
            )
        finally:
            for lease_key in reversed(acquired):
                catalog.release_lease(lease_key, owner)
        _add(metrics, "cycles")
        _add(metrics, "items_moved", items_moved)
        _add(metrics, "stacks_moved", stacks_moved)
        _add(metrics, "catalog_entries_refreshed", 2)
        if job.corrects_misfiled_items:
            _add(metrics, "misfiled_items_corrected", items_moved)
        if emptied and job.retire_source_when_empty and job.source is not None:
            catalog.register_container(
                job.source,
                dimension=job.dimension,
                status="legacy_empty",
                metadata={
                    "fleet_managed": True,
                    "retired_by": owner,
                    "retired_at": time.time(),
                },
            )
            catalog.record_event(
                job.source,
                "legacy_empty",
                dimension=job.dimension,
                details={"destination": list(destination)},
            )
            _add(metrics, "legacy_chests_emptied")
        return QuartermasterCycleResult(
            True,
            f"moved {items_moved} {job.category} items in {stacks_moved} stacks",
            items_moved=items_moved,
            stacks_moved=stacks_moved,
            double_chests_created=created,
            free_slots_added=free_slots,
            total_items_moved=int(metrics.get("items_moved", 0) or 0),
        )
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        harness_ops.close_container(client)
        if home is not None and isinstance(exc, (AccessRefused, PlacementRefused)):
            defer_access(state, exc)
        _add(metrics, "migration_failures")
        return QuartermasterCycleResult(False, storage_failure(exc))
    finally:
        catalog.release_lease("quartermaster:cycle", owner)


__all__ = [
    "QuartermasterCycleResult",
    "StorageJob",
    "category_for_item",
    "plan_storage_job",
    "quartermaster_work_available",
    "run_quartermaster_cycle",
]
