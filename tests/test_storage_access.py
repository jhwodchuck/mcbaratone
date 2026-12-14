"""Offline recovery checks for blocked storage and warehouse placement."""

from types import SimpleNamespace

import pytest

from baritone_client.common import container_reads, harness_ops, navigation, storage_organizer as storage
from baritone_client.common.storage_access import AccessRefused, PlacementRefused, defer_access, unavailable
from baritone_client.common.storage_catalog import StorageCatalog
from tests.test_container_approach import Room, CHEST
from tests.test_storage_organizer import _register_verified_intake, _screen


DIM = "minecraft:overworld"
OTHER = (1, 64, 0)
STAND = (1, 64, -1)


@pytest.mark.parametrize("case", ["clear", "wrong_facing", "split", "small", "changed_after_open", "unsafe"])
def test_safe_other_half_requires_reciprocal_pair_and_full_screen(monkeypatch, case):
    room = Room()
    room.position = (9, 64, 0)
    room.blocks.update({OTHER: "chest", (0, 63, 1): "oak_slab", (1, 63, -1): "stone"})
    opened = []
    dispatch = room.dispatch

    def read(route, payload):
        if route == "get_screen":
            return _screen(27 if case == "small" else 54)
        result = dispatch(route, payload)
        if route == "get_block" and result["id"] == "minecraft:chest":
            other = payload["x"] == 1
            side = "right" if other else "left"
            if (case == "split" and room.moves) or (case == "changed_after_open" and opened):
                side = "single"
            result["state"] = {"type": side, "facing": "south" if other and case == "wrong_facing" else "north"}
        return result

    def walk(client, x, y, z, **kwargs):
        room.position = x, y, z
        room.moves.append(room.position)
        if case == "unsafe":
            room.health = 1
        return True

    room.transport.dispatch = read
    monkeypatch.setattr(navigation, "goto", walk)
    monkeypatch.setattr(harness_ops, "available", lambda: True)
    monkeypatch.setattr(harness_ops, "open_container", lambda c, p, **kw: opened.append(p) or True)
    monkeypatch.setattr(harness_ops, "close_container", lambda _: None)
    screen = container_reads.open_verified_container(room, CHEST, attempts=3, allow_recovery_access=False)
    assert (screen is not None) == (case == "clear")
    assert room.moves == ([] if case == "wrong_facing" else [STAND])
    assert opened == ([OTHER] if case in ("clear", "small", "changed_after_open") else [])


def test_access_deferral_rotates_jobs_and_preserves_player_protection(tmp_path, monkeypatch):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    _register_verified_intake(catalog)
    primary, fallback, private = (3, 64, 3), (6, 64, 3), (9, 64, 3)
    for pos, qty in [(primary, 64), (fallback, 16), (private, 64)]:
        catalog.observe_inventory(pos, [{"slot": 0, "id": "minecraft:bread", "count": qty}],
                                  dimension=DIM, capacity_slots=27, purpose="general_storage")
    owner = (8, 64, 3)
    catalog.register_container(owner, dimension=DIM, metadata={"player_owned": True})
    state = SimpleNamespace()
    monkeypatch.setattr("baritone_client.common.food_workstation._fresh_safe_position", lambda *a, **kw: CHEST)
    assert storage._home_job(None, catalog, CHEST, state).source == primary
    defer_access(state, AccessRefused(primary))
    defer_access(state, AccessRefused(owner))
    assert storage._home_job(None, catalog, CHEST, state).source == fallback
    defer_access(state, PlacementRefused("food"))
    assert storage._home_job(None, catalog, CHEST, state) is None
    assert catalog.container_inventory(primary, dimension=DIM)["minecraft:bread"] == 64
    state._storage_access_retries = {key: 0 for key in unavailable(state)}
    assert storage._home_job(None, catalog, CHEST, state).source == primary


@pytest.mark.parametrize("wrong", [None, (5, 64, 0)])
def test_54_slots_alone_do_not_prove_new_warehouse_pair(tmp_path, monkeypatch, wrong):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    _register_verified_intake(catalog)
    monkeypatch.setattr(harness_ops, "_block_at", lambda _, x, y, z:
                        "minecraft:stone" if y == 63 else "minecraft:air")
    monkeypatch.setattr(storage, "count_item", lambda *_: 2)
    monkeypatch.setattr(storage, "create_double_chest_at", lambda c, a, b, **kw: (a, b))
    monkeypatch.setattr(storage, "_open_snapshot", lambda *_: (_screen(54), 54))
    monkeypatch.setattr(storage, "chest_partner", lambda *_: wrong)
    monkeypatch.setattr(harness_ops, "close_container", lambda *_: None)
    with pytest.raises(PlacementRefused):
        storage._create_category_storage(None, SimpleNamespace(), catalog, "food", DIM)
    assert not catalog.list_containers()
    assert catalog.get_slot_reservation("warehouse_01", "category", "food", 0)["state"] != "verified"


def test_reopen_confirmed_pair_after_interrupted_access_without_placing_again(tmp_path, monkeypatch):
    catalog = StorageCatalog(tmp_path / "catalog.db", "world")
    _register_verified_intake(catalog)
    pair = ((10, 64, -6), (11, 64, -6))
    catalog.reserve_slot("warehouse_01", "category", "food", 0, paired_coordinates=pair,
                         canonical_coordinate=pair[0], state="building",
                         metadata={"row": 4, "confirmed_coordinates": list(pair)})
    state = SimpleNamespace(_warehouse_partial_coordinates=set(pair))
    monkeypatch.setattr(harness_ops, "_block_at", lambda _, x, y, z:
                        "minecraft:chest" if (x, y, z) in pair else "minecraft:air")
    monkeypatch.setattr(storage, "count_item", lambda *_: 0)
    monkeypatch.setattr(storage, "create_double_chest_at", lambda *a, **kw: pytest.fail("duplicate placement"))
    monkeypatch.setattr(storage, "_open_snapshot", lambda *_: (_screen(54), 54))
    monkeypatch.setattr(storage, "chest_partner", lambda *_: pair[1])
    monkeypatch.setattr(storage, "observed_dimension", lambda _: DIM)
    monkeypatch.setattr(harness_ops, "close_container", lambda *_: None)
    assert storage._create_category_storage(None, state, catalog, "food", DIM) == pair[0]
    assert catalog.get_slot_reservation("warehouse_01", "category", "food", 0)["state"] == "verified"
