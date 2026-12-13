"""A failed warehouse pair is not proof of a reusable single chest."""

from types import SimpleNamespace

import pytest

from baritone_client.common import storage_organizer as storage
from baritone_client.common.storage_catalog import StorageCatalog
from baritone_client.common.warehouse_recovery import recovery_job
from tests.test_storage_organizer import _screen

HOME = (0, 64, 0)
SINGLE = (2, 64, 1)
PAIR = (SINGLE, (3, 64, 1))
SOURCE = (4, 64, 5)
DIM = "minecraft:overworld"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    state = SimpleNamespace(checkpoint_dir=tmp_path, custom_data={})
    warehouse = catalog.register_warehouse(
        "main", dimension=DIM, anchor=SINGLE, facing="north",
        expansion_direction="positive_local_x", aisle_width=3,
    )
    for category, z in (("intake", 1), ("food", 17)):
        for i in range(3):
            first = (2 + 3 * i, 64, z)
            second = (3 + 3 * i, 64, z)
            meta = {"blocked_reason": "unsupported"}
            if first == SINGLE:
                meta = dict(confirmed_coordinates=list(map(list, PAIR)), placement_owner=str(tmp_path),
                            blocked_reason="placed pair did not open as 54 slots")
            catalog.reserve_slot(warehouse["warehouse_id"], "intake" if z == 1 else "category",
                                 category, i, paired_coordinates=(first, second), canonical_coordinate=first,
                                 state="blocked", metadata=meta)
    catalog.observe_inventory(SINGLE, [], dimension=DIM, capacity_slots=27, purpose="general_storage")
    catalog.observe_inventory(SOURCE, [dict(slot=0, count=5, id="minecraft:bread"),
                                       dict(slot=1, count=64, id="minecraft:cobblestone")],
                              dimension=DIM, capacity_slots=27, purpose="general_storage")
    block = {"id": "minecraft:chest", "state": {"type": "single", "facing": "north"}}
    info = {"dimension": DIM}
    screen = _screen(27)
    closed = []

    def dispatch(route, payload):
        if route == "get_state":
            return info
        assert route == "get_block" and tuple(payload.values()) == SINGLE
        return block

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(storage, "catalog_for", lambda *_: catalog)
    monkeypatch.setattr("baritone_client.common.food_workstation._fresh_safe_position", lambda *a, **k: HOME)
    monkeypatch.setattr(storage, "_open_snapshot", lambda c, p: (screen, screen["total_slots"] - 36))
    monkeypatch.setattr(storage.harness_ops, "close_container", lambda *_: closed.append(True))
    return client, state, catalog, block, info, screen, closed


def test_recovery_reuses_only_existing_capacity_then_prioritizes_migration(setup):
    client, state, catalog, _, _, _, closed = setup
    from baritone_client.common.warehouse_recovery import priority_recovery
    assert priority_recovery(client, state, HOME)
    assert storage.quartermaster_work_available(client, state, home=HOME)
    result = storage.run_quartermaster_cycle(client, state, home=HOME)
    assert result.success and result.double_chests_created == result.free_slots_added == 0
    assert result.items_moved == 0 and closed == [True]
    job = storage.plan_storage_job(catalog, home=HOME)
    assert (job.source, job.destination, job.category) == (SOURCE, SINGLE, "food")
    assert not priority_recovery(client, state, HOME)
    assert not job.recover_single and recovery_job(catalog, state, HOME) is None
    assert all(r["state"] == "blocked" for r in catalog.list_slot_reservations("main"))


@pytest.mark.parametrize("reason", ["wrong_owner", "protected", "partner", "unconfirmed", "other_chest"])
def test_no_adoption_without_ownership(setup, reason):
    _, state, catalog, *_ = setup
    if reason == "wrong_owner":
        state.checkpoint_dir = "someone-else"
    elif reason == "unconfirmed":
        catalog.update_slot_reservation_state("main", "intake", "intake", 0, "blocked", metadata={})
    elif reason == "other_chest":
        catalog.mark_missing(SINGLE, dimension=DIM)
        catalog.observe_inventory((1, 64, 3), [], dimension=DIM, capacity_slots=27, purpose="general_storage")
    else:
        catalog.register_container(SINGLE if reason == "protected" else PAIR[1], dimension=DIM,
                                   metadata={"player_owned": True})
    assert recovery_job(catalog, state, HOME) is None


@pytest.mark.parametrize("reason", ["occupied", "paired", "wrong_dimension", "unreadable", "joined", "bad_sync"])
def test_live_verification_refuses_changed_single(setup, reason):
    client, state, catalog, block, info, screen, closed = setup
    if reason == "paired":
        block["state"]["type"] = "left"
    elif reason == "wrong_dimension":
        info["dimension"] = "minecraft:the_nether"
    elif reason == "unreadable":
        block.clear()
    elif reason == "joined":
        screen.update(_screen(54))
    elif reason == "bad_sync":
        screen["sync_id"] = 0
    else:
        screen.update(_screen(27, [(0, "minecraft:dirt", 4)]))
    result = storage.run_quartermaster_cycle(client, state, home=HOME)
    assert not result.success
    row = next(r for r in catalog.list_containers() if storage._position(r) == SINGLE)
    assert not storage._container_category(row)
    if reason == "occupied":
        assert row["occupied_slots"] == 1 and recovery_job(catalog, state, HOME) is None
    assert catalog.acquire_lease(storage._container_lease_key(DIM, SINGLE), "new-owner", ttl_seconds=5)


@pytest.mark.parametrize("reason", [
    "the planned food warehouse frontier is blocked",
    "the planned warehouse double chest position is blocked",
    "could not open storage at (2, 64, -5)",
])
def test_known_deferrals_keep_a_safe_reason_in_job_history(setup, monkeypatch, reason):
    client, state, _, *_ = setup
    def blocked(*args, **kwargs):
        raise RuntimeError(reason)
    monkeypatch.setattr(storage, "verify_recovery", blocked)
    result = storage.run_quartermaster_cycle(client, state, home=HOME)
    assert not result.success and result.detail == reason
    assert storage.storage_failure(RuntimeError("unexpected data")).startswith("RuntimeError: ")


@pytest.mark.parametrize("case", ["separate", "joined", "player", "wrong_owner", "category", "unknown"])
def test_other_single_can_hold_gear_only_with_fresh_separation(setup, monkeypatch, case):
    from baritone_client.common.warehouse_recovery import separate_overflow
    client, state, catalog, *_ = setup
    other = PAIR[1]
    catalog.observe_inventory(other, [], dimension=DIM, capacity_slots=27, purpose="checkpointed_storage")
    assert storage.run_quartermaster_cycle(client, state, home=HOME).success
    if case == "player":
        catalog.register_container(other, dimension=DIM, metadata={"player_owned": True})
    if case == "wrong_owner":
        state.checkpoint_dir = "different"
    if case == "category":
        catalog.register_container(other, dimension=DIM, purpose="quartermaster:food")
    def block(_client, pos):
        if case == "unknown":
            return None, None, None
        side = "right" if case == "joined" and pos == other else "single"
        return "minecraft:chest", side, "south"
    monkeypatch.setattr("baritone_client.common.warehouse_recovery._block", block)
    assert separate_overflow(client, catalog, state, other) == (case == "separate")
