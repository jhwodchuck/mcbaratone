"""Ordinary jobs must not fill, drain or reorganize dedicated machine outputs."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import spent_gear, station_supplies
from baritone_client.common import inventory, space_reclaim, storage_catalog, storage_organizer, storage_safety
from baritone_client.common.storage_machines import reserved_output

WORLD = "minecraft:overworld"
CANE, NEIGHBOR, BARREL, IRON = (0, 64, 0), (1, 64, 0), (5, 64, 0), (10, 64, 0)
FREE = (6, 64, 0)
ITEM = "minecraft:bread"
LIVE = dict(dimension=WORLD, block_position=dict(x=0, y=64, z=0))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("MC_SHARED_STORAGE_CATALOG", raising=False)
    monkeypatch.setenv("MC_RUN_DIR", str(tmp_path))
    state = SimpleNamespace(checkpoint_dir=tmp_path, bound_world_identity=SimpleNamespace(stable_hash="example"),
                            custom_data={
                                "cane_machine": dict(enabled=False, origin=[0, 63, 2]),
                                "crafter_machine_runtime": dict(origin=[4, 64, 0]),
                                "iron_farm_work": dict(approved_output=list(IRON), last_output=[14, 64, 0]),
                            })
    client = SimpleNamespace(_automation_state=state)
    catalog = storage_catalog.catalog_for(client, state)
    for pos in (CANE, NEIGHBOR, BARREL, IRON, FREE):
        catalog.observe_inventory(pos, [dict(slot=0, id=ITEM, count=2)], dimension=WORLD, capacity_slots=27,
                                  container_type="minecraft:barrel" if pos == BARREL else "minecraft:chest",
                                  purpose="general_storage")
    return client, state, catalog


def test_paused_outputs_still_excluded_from_general_jobs(home, monkeypatch):
    client, state, catalog = home
    assert len(catalog.list_containers()) == 5
    assert catalog.item_count(ITEM) == 2
    assert catalog.inventory_totals() == {ITEM: 2}
    assert [r["x"] for r in station_supplies._Stock(state).find_item(ITEM)] == [6]
    assert [r["x"] for r in storage_organizer._managed_rows(catalog)] == [6]
    assert spent_gear.home_chests_with_room(catalog, CANE) == [FREE]
    assert {CANE, NEIGHBOR, BARREL, IRON, (14, 64, 0)} <= spent_gear.reserved_home_cells(catalog)
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda c: catalog)
    assert storage_safety.nearby_storage_positions(client, LIVE) == [FREE]
    client.transport = SimpleNamespace(dispatch=lambda *_: dict(id="minecraft:chest", loaded=True))
    assert space_reclaim.nearest_usable_container(client, LIVE, 10) == FREE


@pytest.mark.parametrize("metadata", [{"player_owned": True}, {"category": "food"}])
def test_machine_owner_still_respects_other_reservations(home, metadata):
    _, _, catalog = home
    assert IRON not in spent_gear.reserved_home_cells(catalog, include_machines=False)
    catalog.register_container(IRON, dimension=WORLD, metadata=metadata)
    assert IRON in spent_gear.reserved_home_cells(catalog, include_machines=False)


@pytest.mark.parametrize("pos", [CANE, NEIGHBOR, BARREL, IRON])
def test_generic_direct_transfers_stop_before_opening(home, pos, monkeypatch):
    client, state, _ = home
    def read(command, params):
        assert command == "get_state"
        return LIVE
    client.transport = SimpleNamespace(dispatch=read)
    monkeypatch.setattr(inventory, "count_item", lambda *_: 0)
    assert inventory.deposit_excess_to_chest(client, pos) == -1
    assert inventory.withdraw_required_from_chest(client, pos, {ITEM: 1}) == -1
    assert not reserved_output(client, state, pos, dict(dimension="minecraft:the_nether"))


def test_overflow_will_not_place_on_machine_or_join_its_output(home, monkeypatch):
    client, _, _ = home
    client.transport = SimpleNamespace(dispatch=lambda *_: LIVE)
    monkeypatch.setattr(inventory, "count_item", lambda *_: 2)
    ops = SimpleNamespace(find_single_chest_spot=lambda c: BARREL,
                          find_double_chest_spot=lambda c, dry_only: (NEIGHBOR, (2, 64, 0)))
    assert storage_safety.create_overflow_storage(client, ops) is None
