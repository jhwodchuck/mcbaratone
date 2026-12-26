"""End preparation may revisit confirmed stock without repeating chest tours."""

from types import SimpleNamespace as NS

import pytest

from baritone_client.common import inventory, storage_catalog, storage_discovery as discovery


PEARL = "minecraft:ender_pearl"
ROD = "minecraft:blaze_rod"
DIM = "minecraft:overworld"
HOME = (0, 70, 0)


@pytest.fixture
def search(tmp_path, monkeypatch):
    catalog = storage_catalog.StorageCatalog(tmp_path / "test.sqlite", "test")
    state = NS(custom_data={"base_location": HOME})
    live = {"dimension": DIM, "block_position": dict(zip("xyz", HOME))}
    client = NS(transport=NS(dispatch=lambda *_: live))
    opened, plans = [], []
    clock = [1000]
    monkeypatch.setattr(discovery, "time", NS(monotonic=lambda: clock[0]))
    monkeypatch.setattr(discovery, "emit_diagnostic", lambda _, **fields: plans.append(fields))
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_: catalog)
    monkeypatch.setattr(inventory, "count_item", lambda *_: 0)
    monkeypatch.setattr(inventory, "withdraw_required_from_chest",
                        lambda _, cell, *a, **kw: opened.append(cell) or -1)

    def run(needs=None, limit=3):
        opened.clear()
        inventory.withdraw_required_from_catalog(
            client, needs or {PEARL: 12}, state=state, max_containers=limit,
            max_travel_distance=96, max_vertical_distance=32,
        )
        return opened.copy()

    def record(cell, item=PEARL, *, recent=False):
        catalog.observe_inventory(cell, [{"slot": 0, "id": item, "count": 2}],
                                  dimension=DIM, observed_at=None if recent else 1)

    return NS(**locals())


def test_failing_unknown_and_stale_probes_rotate_without_repeated_walks(search):
    s = search
    # Positive but unreachable hits cannot use up the local discovery budget.
    for cell in [(0, 30, 0), (0, 109, 0), (120, 70, 0)]:
        s.record(cell)
    unknown, stale = (2, 70, 0), (4, 70, 0)
    s.catalog.register_container(unknown, dimension=DIM, purpose="checkpointed_storage")
    s.record(stale, "minecraft:dirt")
    s.record((1, 70, 0), "minecraft:dirt", recent=True)
    assert s.run() == [unknown]
    for _ in range(20):
        assert not s.run()
    assert s.plans[-1]["reason"] == "discovery_cooldown"
    s.clock[0] += discovery.DISCOVERY_SECONDS
    assert s.run() == [stale]


def test_new_pearls_and_rods_bypass_discovery_delay_and_keep_visit_order(search):
    s = search
    cell, other = (6, 70, 0), (10, 70, 1)
    s.catalog.register_container(cell, dimension=DIM)
    assert s.run() == [cell]
    s.record(cell)
    s.record(other, ROD)
    s.catalog.register_container((1, 70, 0), dimension=DIM)
    assert s.run({PEARL: 12, ROD: 6}) == [cell, other]
    assert s.run({PEARL: 12, ROD: 6}, limit=1) == [cell]
    assert s.plans[-1]["reason"] == "known_stock"


def test_ownership_and_machine_exclusions_apply_to_hits_and_discovery(search):
    s = search
    private = (1, 70, 1)
    s.catalog.register_container(private, dimension=DIM, metadata={"player_owned": True})
    s.record((2, 70, 1))
    s.catalog.machine_cells = {(4, 70, 1)}
    s.record((4, 70, 1))
    s.record((7, 70, 1))
    s.state._storage_access_retries = {(7, 70, 1): float("inf")}
    assert not s.run()


def test_no_speculative_tours_far_from_home_or_underground(search):
    s = search
    s.catalog.register_container((0, 65, 0), dimension=DIM)
    s.catalog.register_container((48, 70, 0), dimension=DIM)
    assert not s.run()
    s.live["block_position"]["x"] = 48
    assert not s.run()
    s.record((48, 70, 0))
    assert s.run() == [(48, 70, 0)]
    s.live["block_position"].pop("x")
    assert not s.run()


def test_discovery_quota_is_scoped_and_never_delays_regular_supply_tours(search):
    s = search
    for n in (1, 2, 3):
        s.catalog.register_container((n, 70, 0), dimension=DIM)
    assert not s.run(limit=0)
    assert s.run() == [(1, 70, 0)]
    assert not s.run()
    assert s.run({"minecraft:bread": 5}) == [(n, 70, 0) for n in (1, 2, 3)]
    s.catalog.world_id = "second"
    s.catalog.register_container((2, 70, 0), dimension=DIM)
    assert s.run() == [(2, 70, 0)]
