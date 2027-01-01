"""Home source eligibility, live absence evidence and world isolation."""

from types import SimpleNamespace

import pytest

from baritone_client.common.storage_catalog import catalog_for, seed_from_state
from baritone_client.common.storage_reconcile import home_sources, OVERWORLD

HOME = (0, 65, 0)
FIRST = (2, 65, 0)
SECOND = (6, 65, 0)
LOG = "minecraft:birch_log"
CHEST = {"id": "minecraft:chest", "state": {"type": "single"}, "loaded": True}
AIR = {"id": "minecraft:air", "loaded": True}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("MC_SHARED_STORAGE_CATALOG", raising=False)
    state = SimpleNamespace(custom_data={}, checkpoint_dir=tmp_path,
                            bound_world_identity=SimpleNamespace(stable_hash="world"))
    catalog = catalog_for(None, state)
    blocks = {FIRST: AIR, SECOND: CHEST}

    def dispatch(route, params):
        if route == "get_state":
            return {"dimension": OVERWORLD}
        assert route == "get_block"
        return blocks[tuple(params[k] for k in "xyz")]

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    for pos, count, purpose in [(FIRST, 8, "general_storage"), (SECOND, 2, "mining_overflow")]:
        catalog.observe_inventory(pos, [dict(slot=0, count=count, id=LOG)],
                                  capacity_slots=27, dimension=OVERWORLD, purpose=purpose)
    return client, state, catalog, blocks


def test_missing_before_mining_overflow_skips_only_the_current_world(home):
    client, state, catalog, _ = home
    other = type(catalog)(catalog.path, "other")
    other.observe_inventory(FIRST, [dict(slot=0, id=LOG, count=11)], dimension=OVERWORLD, capacity_slots=27)
    assert home_sources(client, state, [LOG], HOME) == [SECOND]
    assert catalog.lost_after_scan(FIRST, dimension=OVERWORLD)
    assert catalog.item_count(LOG) == 2
    assert other.item_count(LOG) == 11


@pytest.mark.parametrize("block", [
    dict(AIR, loaded=False), dict(AIR, id="minecraft:"), dict(AIR, id="minecraft:void_air"), {"id": "minecraft:air"},
    dict(CHEST, state={"type": "left"}), dict(CHEST, id="minecraft:barrel"),
])
def test_unverified_source_is_skipped_without_retirement(home, block):
    client, state, catalog, blocks = home
    blocks[FIRST] = block
    assert home_sources(client, state, [LOG], HOME) == [SECOND]
    assert catalog.item_count(LOG) == 10


@pytest.mark.parametrize("reason", ["owner", "adjacent", "reserved", "machine", "noncanonical"])
def test_mining_overflow_does_not_override_reservations(home, reason):
    client, state, catalog, blocks = home
    del blocks[SECOND]  # A protected source must not even be probed.
    if reason == "machine":
        state.custom_data["iron_farm_work"] = {"approved_output": SECOND}
    else:
        cell = (7, 65, 0) if reason == "adjacent" else SECOND
        metadata = {"reserved": {"category": "ores"}, "noncanonical": {"canonical_coordinate": FIRST}}
        catalog.register_container(cell, dimension=OVERWORLD, purpose="mining_overflow",
                                   metadata=metadata.get(reason, {"player_owned": True}))
    assert not home_sources(client, state, [LOG], HOME)


def test_changed_snapshot_is_preserved(home):
    _, _, catalog, _ = home
    assert not catalog.retire_snapshot(FIRST, dimension=OVERWORLD, last_seen=1)
    assert catalog.item_count(LOG) == 10


def test_restart_outside_home_dimension_never_seeds_home_landmarks(home):
    client, state, catalog, _ = home
    state.custom_data["structures"] = {"starter_house": {"supply_chest": HOME}}
    state.custom_data["locations"] = {"chest": [dict(x=1, y=65, z=0, dimension="minecraft:the_nether")]}
    assert seed_from_state(client, state) == 1
    client.transport.dispatch = lambda *_: {"dimension": "minecraft:the_nether"}
    assert seed_from_state(client, state) == 0
    assert not home_sources(client, state, [LOG], HOME)
    assert all(r["dimension"] == OVERWORLD for r in catalog.list_containers())


def test_spent_tools_do_not_mask_a_usable_spare(home):
    client, state, catalog, blocks = home
    blocks[FIRST] = CHEST
    item = "minecraft:stone_pickaxe"
    for pos, damage in [(FIRST, [100, 99]), (SECOND, [98])]:
        catalog.observe_inventory(pos, [dict(slot=i, count=1, id=item, damage=d) for i, d in enumerate(damage)],
                                  capacity_slots=27, dimension=OVERWORLD, purpose="mining_overflow")
    assert home_sources(client, state, [item], HOME, max_damage_taken=98) == [SECOND]
