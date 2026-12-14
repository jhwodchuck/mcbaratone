from pathlib import Path
from types import SimpleNamespace

import pytest

from baritone_client.common import storage_organizer as organizer
from baritone_client.common.storage_catalog import StorageCatalog
from baritone_client.common.storage_organizer import (
    StorageJob,
    category_for_item,
    plan_storage_job,
)


def _screen(size, contents=(), sync_id=1):
    slots = [{"slot": i, "id": "minecraft:air", "count": 0} for i in range(size + 36)]
    for index, item, count in contents:
        slots[index].update(id=item, count=count)
    return {"total_slots": len(slots), "sync_id": sync_id, "slots": slots}


def test_item_categories_are_broad_and_stable():
    assert category_for_item("minecraft:raw_iron") == "ores"
    assert category_for_item("minecraft:spruce_log") == "wood"
    assert category_for_item("minecraft:bread") == "food"
    assert category_for_item("minecraft:iron_pickaxe") == "tools"
    assert category_for_item("minecraft:leather") == "mob_drops"
    assert category_for_item("minecraft:cobblestone") == "building"
    assert category_for_item("minecraft:shulker_shell") == "rare"


def _register_verified_intake(catalog):
    catalog.register_warehouse(
        "warehouse_01",
        dimension="minecraft:overworld",
        anchor=(10, 64, 10),
        facing="north",
        expansion_direction="positive_local_x",
        aisle_width=3,
    )
    catalog.reserve_slot(
        "warehouse_01",
        "intake",
        "intake",
        0,
        paired_coordinates=((10, 64, 10), (11, 64, 10)),
        canonical_coordinate=(10, 64, 10),
        state="verified",
        metadata={"row": 0},
    )


def test_home_expansion_uses_local_pressure_then_sorts_and_stops_expanding(tmp_path):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    home, source, far = (0, 64, 0), (2, 64, 2), (0, 30, 0)
    dimension = "minecraft:overworld"
    def observe(pos, count, purpose):
        catalog.observe_inventory(
            pos, _screen(27, [(i, "minecraft:bread", 1) for i in range(count)])["slots"][:27],
            dimension=dimension, capacity_slots=27, purpose=purpose,
        )
    def job():
        return plan_storage_job(catalog, dimension=dimension, home=home)

    observe(source, 21, "general_storage")
    observe(far, 27, "general_storage")
    assert job() is None
    observe(source, 22, "general_storage")
    assert job().capacity_only and job().source == source
    _register_verified_intake(catalog)
    assert job().category == "food" and job().source == source
    category = (4, 64, 0)
    observe(category, 0, "quartermaster:food")
    assert job().destination == category
    observe(source, 0, "general_storage")
    observe(category, 24, "quartermaster:food")
    assert job().capacity_only
    observe((5, 64, 1), 0, "quartermaster:food")
    assert job() is None


def test_fetch_missing_planks_uses_only_local_managed_stock(tmp_path, monkeypatch):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    item = "minecraft:oak_planks"
    home, source = (0, 64, 0), (2, 64, 2)
    player_owned = (4, 64, 3)
    possible_other_half = (4, 64, 4)
    for pos, count in [(source, 31), (player_owned, 64), (possible_other_half, 64), ((2, 25, 2), 64)]:
        catalog.observe_inventory(pos, [{"slot": 0, "id": item, "count": count}],
                                  dimension="minecraft:overworld", capacity_slots=27, purpose="general_storage")
    catalog.register_container(player_owned, dimension="minecraft:overworld", metadata={"player_owned": True})
    monkeypatch.setattr(organizer, "get_inventory", lambda *_: {item: 2})
    monkeypatch.setattr(organizer.harness_ops, "close_container", lambda *_: None)
    calls = []
    monkeypatch.setattr(organizer, "withdraw_bounded_items",
                        lambda c, pos, items, target_total, **kw: calls.append((pos, target_total, kw)) or 14)
    monkeypatch.setattr(organizer, "_open_snapshot", lambda *_: (_screen(27, [(0, item, 17)]), 27))
    organizer._fetch_chest_planks(None, catalog, home, 16)
    assert calls == [(source, 16, {"allow_recovery_access": False})]
    assert catalog.container_inventory(source, dimension="minecraft:overworld") == {item: 17}


@pytest.mark.parametrize("here", [None, (50, 64, 0), (0, 60, 0), (18, 64, 0)])
def test_bootstrap_needs_a_fresh_position_at_the_base(tmp_path, monkeypatch, here):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    home = (0, 64, 0)
    catalog.observe_inventory(home, _screen(27, [(i, "minecraft:bread", 1) for i in range(25)])["slots"][:27],
                              dimension="minecraft:overworld", capacity_slots=27, purpose="general_storage")
    monkeypatch.setattr("baritone_client.common.food_workstation._fresh_safe_position", lambda *a, **k: here)
    assert organizer._home_job(None, catalog, home) is None


@pytest.mark.parametrize("invalid", ["missing", "duplicate", "unknown_count", "switched"])
def test_incomplete_or_switched_screen_cannot_verify_a_transfer(invalid):
    data = _screen(27)
    if invalid == "missing":
        data["slots"].pop()
    elif invalid == "duplicate":
        data["slots"][0]["slot"] = 1
    elif invalid == "unknown_count":
        data["slots"][0].pop("count")
    else:
        data["sync_id"] += 1
    with pytest.raises(RuntimeError):
        organizer._checked_slots(data, 27, 1)


def test_home_cycle_rechecks_stale_pressure_before_building(tmp_path, monkeypatch):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    home = (2, 64, 2)
    full = [(i, "minecraft:bread", 10) for i in range(27)]
    catalog.observe_inventory(home, _screen(27, full)["slots"][:27],
                              dimension="minecraft:overworld", capacity_slots=27, purpose="general_storage")
    monkeypatch.setattr(organizer, "catalog_for", lambda *_: catalog)
    monkeypatch.setattr("baritone_client.common.food_workstation._fresh_safe_position", lambda *a, **k: home)
    monkeypatch.setattr(organizer, "_open_snapshot", lambda *_: (_screen(27), 27))
    monkeypatch.setattr(organizer.harness_ops, "close_container", lambda *_: None)
    monkeypatch.setattr(organizer, "_create_category_storage", lambda *a, **k: pytest.fail("stale expansion"))
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *a: {"dimension": "minecraft:overworld"}))
    result = organizer.run_quartermaster_cycle(client, SimpleNamespace(custom_data={}), home=home)
    assert not result.success and result.free_slots_added == 0
    assert catalog.container_inventory(home, dimension="minecraft:overworld") == {}


def test_sorting_keeps_player_stacks_and_only_returns_the_picked_up_surplus(tmp_path, monkeypatch):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    source, destination = (2, 64, 2), (8, 64, 5)
    item = "minecraft:bread"
    initial = [(0, item, 12), (27, item, 20), (28, item, 64)]
    picked_up = [(27, item, 32), (28, item, 64)]
    source_final = _screen(27, picked_up)
    dest_final = _screen(54, [(0, item, 12), (54, item, 20), (55, item, 64)])
    screens = iter([(_screen(54), 54), (_screen(27, initial), 27),
                    (_screen(54, [(54, item, 32), (55, item, 64)]), 54)])
    monkeypatch.setattr(organizer, "_open_snapshot", lambda *_: next(screens))
    monkeypatch.setattr(organizer, "get_inventory", lambda *_: {item: 84})
    monkeypatch.setattr(organizer, "chest_partner", lambda *_: None)
    monkeypatch.setattr(organizer.harness_ops, "close_container", lambda *_: None)
    clicks, deposits = [], []
    post_click = iter([source_final, dest_final])
    def dispatch(route, payload):
        if route == "inventory_click":
            clicks.append(payload["slot"])
        else:
            assert route == "get_screen"
            return next(post_click)
    monkeypatch.setattr(organizer, "deposit_stack_respecting_reserve", lambda _, **kw: deposits.append(kw))
    job = StorageJob("minecraft:overworld", "food", "sort", source=source)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert organizer._transfer_category_batch(client, catalog, job, destination) == (12, 1, True)
    assert clicks == [0]
    assert [(d["slot"], d["count"], d["retains"]) for d in deposits] == [(54, 32, {item: 20})]


def test_planner_migrates_largest_category_to_managed_destination(tmp_path):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    _register_verified_intake(catalog)
    source = (1, 64, 1)
    destination = (5, 64, 1)
    catalog.observe_inventory(
        source,
        [
            {"slot": 0, "id": "minecraft:raw_iron", "count": 48},
            {"slot": 1, "id": "minecraft:bread", "count": 12},
        ],
        dimension="minecraft:overworld",
        capacity_slots=27,
        purpose="legacy_storage",
    )
    catalog.observe_inventory(
        destination,
        [],
        dimension="minecraft:overworld",
        capacity_slots=54,
        label="quartermaster:ores",
        purpose="quartermaster:ores",
    )

    job = plan_storage_job(catalog)

    assert job is not None
    assert job.source == source
    assert job.destination == destination
    assert job.category == "ores"
    assert job.retire_source_when_empty


def test_planner_establishes_warehouse_intake_before_migration(tmp_path):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    catalog.observe_inventory(
        (1, 64, 1),
        [{"slot": 0, "id": "minecraft:raw_iron", "count": 48}],
        dimension="minecraft:overworld",
        capacity_slots=27,
        purpose="legacy_storage",
    )

    job = plan_storage_job(catalog)

    assert job is not None
    assert job.category == "intake"
    assert job.capacity_only


@pytest.fixture
def joined_pair(monkeypatch):
    monkeypatch.setattr(organizer, "chest_partner", lambda _, p: (p[0] + 1, p[1], p[2]))
    monkeypatch.setattr(organizer, "observed_dimension", lambda _: "minecraft:overworld")


def test_category_storage_uses_and_verifies_deterministic_warehouse_slot(
    tmp_path, monkeypatch, joined_pair
):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    placed = []
    monkeypatch.setattr(
        organizer.harness_ops,
        "find_double_chest_spot",
        lambda _client, **_kwargs: ((0, 64, 0), (1, 64, 0)),
    )
    monkeypatch.setattr(
        organizer.harness_ops,
        "_block_at",
        lambda _client, _x, y, _z: "minecraft:stone" if y == 63 else "minecraft:air",
    )
    monkeypatch.setattr(organizer, "count_item", lambda *_args: 2)
    monkeypatch.setattr(
        organizer,
        "create_double_chest_at",
        lambda _client, first, second, **_kwargs: placed.append((first, second))
        or (first, second),
    )
    monkeypatch.setattr(
        organizer,
        "_open_snapshot",
        lambda *_args: (_screen(54), 54),
    )
    monkeypatch.setattr(organizer.harness_ops, "close_container", lambda *_args: None)

    position = organizer._create_category_storage(
        SimpleNamespace(), SimpleNamespace(), catalog, "ores", "minecraft:overworld"
    )

    assert position == (0, 64, -12)
    assert placed == [((0, 64, -12), (1, 64, -12))]
    reservation = catalog.get_slot_reservation(
        "warehouse_01", "category", "ores", 0
    )
    assert reservation["state"] == "verified"
    assert reservation["canonical_coordinate"] == position


def test_each_dimension_gets_a_distinct_warehouse_identity(tmp_path, monkeypatch):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    catalog.register_warehouse(
        "warehouse_01",
        dimension="minecraft:overworld",
        anchor=(0, 64, 0),
        facing="north",
        expansion_direction="positive_local_x",
        aisle_width=3,
    )
    monkeypatch.setattr(
        organizer.harness_ops,
        "find_double_chest_spot",
        lambda _client, **_kwargs: ((20, 64, 20), (21, 64, 20)),
    )

    warehouse, _layout = organizer.ensure_warehouse_layout(
        SimpleNamespace(), catalog, "minecraft:the_nether"
    )

    assert warehouse["warehouse_id"] == "warehouse_01_the_nether"


def test_void_backed_unplaced_warehouse_is_rehomed_without_rewriting_history(
    tmp_path, monkeypatch
):
    """A stale floating anchor must not permanently block Quartermaster work.

    The bot stands beside the anchor here on purpose. ``void_air`` only means
    "genuinely nothing there" for a chunk that is actually loaded; at distance
    it means "not looked at", and retiring an immutable layout on that reading
    deleted warehouses that were merely out of render distance.
    """
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    catalog.register_warehouse(
        "warehouse_01",
        dimension="minecraft:overworld",
        anchor=(-28, 80, -1),
        facing="north",
        expansion_direction="positive_local_x",
        aisle_width=3,
    )
    catalog.reserve_slot(
        "warehouse_01", "intake", "intake", 0,
        paired_coordinates=((-28, 80, -1), (-27, 80, -1)),
        canonical_coordinate=(-28, 80, -1), state="blocked",
    )
    catalog.reserve_slot(
        "warehouse_01", "category", "building", 0,
        paired_coordinates=((-28, 80, -5), (-27, 80, -5)),
        canonical_coordinate=(-28, 80, -5), state="blocked",
    )
    monkeypatch.setattr(organizer.harness_ops, "_block_at", lambda *_args: "minecraft:void_air")
    monkeypatch.setattr(
        organizer.harness_ops, "find_double_chest_spot",
        lambda _client, **_kwargs: ((10, 64, 10), (11, 64, 10)),
    )

    standing_beside_the_anchor = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda _route, _payload=None: {
                "block_position": {"x": -28, "y": 80, "z": -3}
            }
        )
    )

    replacement, _layout = organizer.ensure_warehouse_layout(
        standing_beside_the_anchor, catalog, "minecraft:overworld"
    )

    retired = catalog.get_warehouse("warehouse_01")
    assert replacement["warehouse_id"] == "warehouse_01_rehome_1"
    assert replacement["anchor"] == (10, 64, 10)
    assert replacement["metadata"]["replaces"] == "warehouse_01"
    assert retired["anchor"] == (-28, 80, -1)
    assert retired["metadata"]["lifecycle"] == "retired"
    assert retired["metadata"]["replaced_by"] == replacement["warehouse_id"]
    assert catalog.get_slot_reservation("warehouse_01", "intake", "intake", 0)["state"] == "blocked"


def test_supported_or_verified_warehouse_is_never_automatically_rehomed(tmp_path, monkeypatch):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    _register_verified_intake(catalog)
    monkeypatch.setattr(organizer.harness_ops, "_block_at", lambda *_args: "minecraft:void_air")
    monkeypatch.setattr(
        organizer.harness_ops, "find_double_chest_spot",
        lambda *_args, **_kwargs: pytest.fail("must not replace a verified warehouse"),
    )

    warehouse, _layout = organizer.ensure_warehouse_layout(
        SimpleNamespace(), catalog, "minecraft:overworld"
    )

    assert warehouse["warehouse_id"] == "warehouse_01"
    assert warehouse["metadata"].get("lifecycle") is None


def test_planner_never_touches_player_owned_storage(tmp_path):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    position = (1, 64, 1)
    catalog.observe_inventory(
        position,
        [{"slot": 0, "id": "minecraft:diamond", "count": 12}],
        dimension="minecraft:overworld",
        capacity_slots=27,
        purpose="legacy_storage",
    )
    catalog.register_container(
        position,
        dimension="minecraft:overworld",
        purpose="legacy_storage",
        metadata={"player_owned": True},
    )

    assert plan_storage_job(catalog) is None


def test_planner_skips_adjacent_half_of_private_chest(tmp_path):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    catalog.register_container((1, 64, 1), dimension="minecraft:overworld",
                               metadata={"player_owned": True})
    catalog.observe_inventory((1, 64, 2), [{"slot": 0, "id": "minecraft:bread", "count": 7}],
                              dimension="minecraft:overworld", capacity_slots=54, purpose="legacy_storage")
    assert plan_storage_job(catalog) is None
    catalog.observe_inventory((1, 64, 2), [{"slot": 0, "id": "minecraft:bread", "count": 7}],
                              dimension="minecraft:the_nether", capacity_slots=27, purpose="legacy_storage")
    assert plan_storage_job(catalog).dimension == "minecraft:the_nether"


def test_planner_never_routes_storage_coordinates_across_dimensions(tmp_path):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    catalog.observe_inventory(
        (1, 64, 1),
        [{"slot": 0, "id": "minecraft:quartz", "count": 32}],
        dimension="minecraft:the_nether",
        capacity_slots=27,
        purpose="legacy_storage",
    )

    assert plan_storage_job(
        catalog, dimension="minecraft:overworld"
    ) is None


def test_cycle_leases_creates_capacity_and_records_verified_transfer(monkeypatch):
    events = []

    class FakeCatalog:
        def acquire_lease(self, key, owner, **_kwargs):
            events.append(("acquire", key, owner))
            return True

        def release_lease(self, key, owner):
            events.append(("release", key, owner))
            return True

        def register_container(self, position, **kwargs):
            events.append(("register", position, kwargs["status"]))

        def record_event(self, position, event_type, **_kwargs):
            events.append(("event", position, event_type))

    catalog = FakeCatalog()
    state = SimpleNamespace(custom_data={})
    job = StorageJob(
        "minecraft:overworld",
        "ores",
        "legacy ores",
        source=(1, 64, 1),
        retire_source_when_empty=True,
    )
    monkeypatch.setattr(organizer, "catalog_for", lambda *_args: catalog)
    monkeypatch.setattr(
        organizer, "plan_storage_job", lambda _catalog, **_kwargs: job
    )
    monkeypatch.setattr(
        organizer,
        "_create_category_storage",
        lambda *_args, **_kwargs: (5, 64, 1),
    )
    monkeypatch.setattr(
        organizer,
        "_transfer_category_batch",
        lambda *_args: (48, 2, True),
    )

    client = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda route, _payload: (
                {"dimension": "minecraft:overworld"}
                if route == "get_state"
                else {}
            )
        )
    )
    result = organizer.run_quartermaster_cycle(client, state)

    assert result.success
    assert result.items_moved == 48
    assert result.double_chests_created == 1
    assert state.custom_data["quartermaster"] == {
        "containers_audited": 1,
        "double_chests_created": 1,
        "free_slots_added": 54,
        "catalog_entries_refreshed": 4,
        "cycles": 1,
        "items_moved": 48,
        "stacks_moved": 2,
        "legacy_chests_emptied": 1,
    }
    assert events[0][0] == "acquire"
    assert events[-1][0] == "release"
    assert ("register", (1, 64, 1), "legacy_empty") in events


def test_existing_chest_at_planned_slot_is_blocked_not_adopted(
    tmp_path, monkeypatch
):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    monkeypatch.setattr(
        organizer.harness_ops,
        "find_double_chest_spot",
        lambda _client, **_kwargs: ((0, 64, 0), (1, 64, 0)),
    )
    monkeypatch.setattr(
        organizer.harness_ops,
        "_block_at",
        lambda _client, _x, y, _z: (
            "minecraft:chest" if y == 64 else "minecraft:stone"
        ),
    )
    monkeypatch.setattr(organizer, "count_item", lambda *_args: 2)
    monkeypatch.setattr(organizer, "create_double_chest_at", lambda *_args: None)

    with pytest.raises(RuntimeError, match="planned warehouse"):
        organizer._create_category_storage(
            SimpleNamespace(), SimpleNamespace(), catalog, "ores", "minecraft:overworld"
        )

    reservation = catalog.get_slot_reservation(
        "warehouse_01", "category", "ores", 0
    )
    assert reservation["state"] == "blocked"


def test_partial_warehouse_placement_resumes_only_from_confirmed_evidence(
    tmp_path, monkeypatch, joined_pair
):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    present = set()
    calls = []
    monkeypatch.setattr(
        organizer.harness_ops,
        "find_double_chest_spot",
        lambda _client, **_kwargs: ((0, 64, 0), (1, 64, 0)),
    )
    monkeypatch.setattr(
        organizer.harness_ops,
        "_block_at",
        lambda _client, x, y, z: (
            "minecraft:stone"
            if y == 63
            else "minecraft:chest"
            if (x, y, z) in present
            else "minecraft:air"
        ),
    )
    monkeypatch.setattr(organizer, "count_item", lambda *_args: 2)

    def place_pair(_client, first, second, *, allowed_existing, on_placed):
        calls.append(set(allowed_existing))
        if len(calls) == 1:
            present.add(first)
            on_placed(first)
            return None
        assert first in allowed_existing
        present.add(second)
        on_placed(second)
        return first, second

    monkeypatch.setattr(organizer, "create_double_chest_at", place_pair)
    monkeypatch.setattr(
        organizer,
        "_open_snapshot",
        lambda *_args: (
            _screen(27 if len(present) == 1 else 54),
            27 if len(present) == 1 else 54,
        ),
    )
    monkeypatch.setattr(organizer.harness_ops, "close_container", lambda *_args: None)
    worker_state = SimpleNamespace(checkpoint_dir="Bot04")

    with pytest.raises(RuntimeError, match="place or resume"):
        organizer._create_category_storage(
            SimpleNamespace(), worker_state,
            catalog, "ores", "minecraft:overworld"
        )
    partial = catalog.get_slot_reservation(
        "warehouse_01", "category", "ores", 0
    )
    assert partial["state"] == "building"
    assert partial["metadata"]["confirmed_coordinates"] == [[0, 64, -12]]

    position = organizer._create_category_storage(
        SimpleNamespace(), worker_state,
        catalog, "ores", "minecraft:overworld"
    )

    assert position == (0, 64, -12)
    assert calls == [set(), {(0, 64, -12)}]
    verified = catalog.get_slot_reservation(
        "warehouse_01", "category", "ores", 0
    )
    assert verified["state"] == "verified"
    assert verified["metadata"]["confirmed_coordinates"] == [
        [0, 64, -12], [1, 64, -12]
    ]


def test_confirmed_partial_chest_must_still_be_single_and_empty(
    tmp_path, monkeypatch
):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    catalog.register_warehouse(
        "warehouse_01",
        dimension="minecraft:overworld",
        anchor=(0, 64, 0),
        facing="north",
        expansion_direction="positive_local_x",
        aisle_width=3,
    )
    catalog.reserve_slot(
        "warehouse_01",
        "category",
        "ores",
        0,
        paired_coordinates=((0, 64, -12), (1, 64, -12)),
        canonical_coordinate=(0, 64, -12),
        state="building",
        metadata={
            "row": 3,
            "confirmed_coordinates": [[0, 64, -12]],
        },
    )
    monkeypatch.setattr(
        organizer.harness_ops,
        "_block_at",
        lambda _client, x, y, z: (
            "minecraft:stone"
            if y == 63
            else "minecraft:chest"
            if (x, y, z) == (0, 64, -12)
            else "minecraft:air"
        ),
    )
    monkeypatch.setattr(
        organizer,
        "_open_snapshot",
        lambda *_args: (
            {"slots": [{"slot": 0, "id": "minecraft:diamond", "count": 1}]},
            27,
        ),
    )
    monkeypatch.setattr(organizer.harness_ops, "close_container", lambda *_args: None)
    worker_state = SimpleNamespace(
        _warehouse_partial_coordinates={(0, 64, -12)}
    )

    with pytest.raises(RuntimeError, match="not empty"):
        organizer._create_category_storage(
            SimpleNamespace(), worker_state, catalog, "ores", "minecraft:overworld"
        )

    reservation = catalog.get_slot_reservation(
        "warehouse_01", "category", "ores", 0
    )
    assert reservation["state"] == "blocked"
    assert "replaced" in reservation["metadata"]["blocked_reason"]


def test_restart_does_not_adopt_a_catalog_confirmed_partial_chest(
    tmp_path, monkeypatch
):
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    catalog.register_warehouse(
        "warehouse_01",
        dimension="minecraft:overworld",
        anchor=(0, 64, 0),
        facing="north",
        expansion_direction="positive_local_x",
        aisle_width=3,
    )
    catalog.reserve_slot(
        "warehouse_01", "category", "ores", 0,
        paired_coordinates=((0, 64, -12), (1, 64, -12)),
        canonical_coordinate=(0, 64, -12), state="building",
        metadata={"row": 3, "confirmed_coordinates": [[0, 64, -12]]},
    )
    monkeypatch.setattr(
        organizer.harness_ops,
        "_block_at",
        lambda _client, x, y, z: (
            "minecraft:stone"
            if y == 63
            else "minecraft:chest"
            if (x, y, z) == (0, 64, -12)
            else "minecraft:air"
        ),
    )

    with pytest.raises(RuntimeError, match="planned warehouse"):
        organizer._create_category_storage(
            SimpleNamespace(), SimpleNamespace(), catalog, "ores", "minecraft:overworld"
        )

    reservation = catalog.get_slot_reservation(
        "warehouse_01", "category", "ores", 0
    )
    assert reservation["state"] == "blocked"


def test_a_warehouse_out_of_render_distance_is_never_retired(tmp_path, monkeypatch):
    """THE bug: distance alone was enough to delete an immutable layout.

    Every read of an unloaded chunk answers "minecraft:void_air", which
    satisfies `"air" in target` and is not a solid support -- so a warehouse
    the bot had simply walked away from scored as "never placed". Its layout
    was retired and a replacement registered wherever the bot was standing.
    """
    catalog = StorageCatalog(Path(tmp_path) / "catalog.sqlite3", "world-a")
    catalog.register_warehouse(
        "warehouse_01",
        dimension="minecraft:overworld",
        anchor=(-28, 80, -1),
        facing="north",
        expansion_direction="positive_local_x",
        aisle_width=3,
    )
    catalog.reserve_slot(
        "warehouse_01", "intake", "intake", 0,
        paired_coordinates=((-28, 80, -1), (-27, 80, -1)),
        canonical_coordinate=(-28, 80, -1), state="blocked",
    )
    monkeypatch.setattr(
        organizer.harness_ops, "_block_at", lambda *_args: "minecraft:void_air"
    )
    monkeypatch.setattr(
        organizer.harness_ops, "find_double_chest_spot",
        lambda _client, **_kwargs: ((10, 64, 10), (11, 64, 10)),
    )
    far_away = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda _route, _payload=None: {
                "block_position": {"x": -400, "y": 70, "z": 300}
            }
        )
    )

    warehouse, _layout = organizer.ensure_warehouse_layout(
        far_away, catalog, "minecraft:overworld"
    )

    assert warehouse["warehouse_id"] == "warehouse_01", (
        f"retired the layout as {warehouse['warehouse_id']} from 500+ blocks "
        "away, having observed nothing"
    )
    assert catalog.get_warehouse("warehouse_01")["metadata"].get(
        "lifecycle", "active"
    ) != "retired"


def test_an_unreadable_position_never_marks_a_slot_blocked(monkeypatch):
    """`blocked` is persisted reservation state, so it must need real evidence."""
    monkeypatch.setattr(
        organizer.harness_ops, "_block_at", lambda *_args: "minecraft:void_air"
    )

    assert organizer.planned_slot_is_obstructed(
        SimpleNamespace(), ((5, 64, 5), (6, 64, 5))
    ) is False


def test_blocked_intake_then_food_recover_without_reusing_old_sites(tmp_path, monkeypatch, joined_pair):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    dimension = "minecraft:overworld"
    catalog.observe_inventory(
        (2, 64, 2), [{"slot": 0, "id": "minecraft:bread", "count": 12}],
        dimension=dimension, capacity_slots=27, purpose="general_storage",
    )
    _register_verified_intake(catalog)
    warehouse, layout = organizer.ensure_warehouse_layout(None, catalog, dimension)
    intake = catalog.get_slot_reservation("warehouse_01", "intake", "intake", 0)
    organizer.mark_slot_blocked(catalog, warehouse, intake, "failed 54-slot verification")
    food = organizer.reserve_category_slot(catalog, warehouse, layout, "food")
    organizer.mark_slot_blocked(catalog, warehouse, food, "unsupported")
    placed = []
    monkeypatch.setattr(organizer.harness_ops, "_block_at", lambda _, x, y, z:
                        "minecraft:stone" if y == 63 else "minecraft:air")
    monkeypatch.setattr(organizer, "count_item", lambda *_: 2)
    monkeypatch.setattr(organizer, "create_double_chest_at",
                        lambda _, a, b, **kw: placed.append((a, b)) or (a, b))
    monkeypatch.setattr(organizer, "_open_snapshot", lambda *_: (_screen(54), 54))
    monkeypatch.setattr(organizer.harness_ops, "close_container", lambda *_: None)
    for category in ("intake", "food"):
        assert plan_storage_job(catalog).category == category
        slot = layout.slot(category, 1)
        organizer._create_category_storage(None, SimpleNamespace(), catalog, category, dimension)
        assert placed[-1] == slot.coordinates
        assert catalog.get_slot_reservation("warehouse_01", slot.zone, category, 0)["state"] == "blocked"
        assert catalog.get_slot_reservation("warehouse_01", slot.zone, category, 1)["state"] == "verified"
    assert plan_storage_job(catalog).destination == layout.slot("food", 1).canonical_coordinate


def test_exhausted_rows_do_not_starve_other_categories(tmp_path):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    dimension = "minecraft:overworld"
    _register_verified_intake(catalog)
    warehouse, layout = organizer.ensure_warehouse_layout(None, catalog, dimension)
    catalog.observe_inventory(
        (2, 64, 2), [{"slot": 0, "id": "minecraft:bread", "count": 50},
                     {"slot": 1, "id": "minecraft:raw_iron", "count": 1}],
        dimension=dimension, capacity_slots=27, purpose="general_storage",
    )
    for index in range(3):
        slot = organizer.reserve_category_slot(catalog, warehouse, layout, "food")
        assert slot["slot_index"] == index
        organizer.mark_slot_blocked(catalog, warehouse, slot, "occupied")
    with pytest.raises(RuntimeError, match="blocked"):
        organizer.reserve_category_slot(catalog, warehouse, layout, "food")
    assert plan_storage_job(catalog).category == "ores"


@pytest.mark.parametrize("neighbor, expected", [
    ("minecraft:chest", "blocked"), ("minecraft:void_air", "planned"),
])
def test_uncertain_or_occupied_neighbor_prevents_expansion(tmp_path, monkeypatch, neighbor, expected):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    dimension = "minecraft:overworld"
    _register_verified_intake(catalog)
    _, layout = organizer.ensure_warehouse_layout(None, catalog, dimension)
    x, y, z = layout.slot("food", 0).canonical_coordinate
    def read(_, a, b, c):
        if (a, b, c) == (x - 1, y, z):
            return neighbor
        return "minecraft:stone" if b == y - 1 else "minecraft:air"
    monkeypatch.setattr(organizer.harness_ops, "_block_at", read)
    monkeypatch.setattr(organizer, "count_item", lambda *_: pytest.fail("no crafting"))
    with pytest.raises(RuntimeError, match="planned warehouse"):
        organizer._create_category_storage(None, SimpleNamespace(), catalog, "food", dimension)
    assert catalog.get_slot_reservation("warehouse_01", "category", "food", 0)["state"] == expected


def test_retry_never_uses_a_players_possible_other_half(tmp_path, monkeypatch):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    dimension = "minecraft:overworld"
    _register_verified_intake(catalog)
    warehouse, layout = organizer.ensure_warehouse_layout(None, catalog, dimension)
    food = organizer.reserve_category_slot(catalog, warehouse, layout, "food")
    organizer.mark_slot_blocked(catalog, warehouse, food, "unsupported")
    x, y, z = layout.slot("food", 1).canonical_coordinate
    catalog.register_container((x - 1, y, z), dimension=dimension, metadata={"player_owned": True})
    monkeypatch.setattr(organizer.harness_ops, "_block_at", lambda *_: pytest.fail("no probing"))
    with pytest.raises(RuntimeError, match="protected"):
        organizer._create_category_storage(None, SimpleNamespace(), catalog, "food", dimension)
    assert catalog.get_slot_reservation("warehouse_01", "category", "food", 1)["state"] == "blocked"
