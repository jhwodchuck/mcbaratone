"""Synthetic menu and checkpoint tests for repeatable charcoal XP."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import station_jobs, xp_farm as farm
from tests.test_furnace_tending import Kitchen, POS, COAL

LOG = "minecraft:oak_log"
BREAD = "minecraft:bread"
HOME = (POS[0], POS[1], POS[2] - 1)


@pytest.fixture
def site(monkeypatch):
    state = SimpleNamespace(custom_data={
        "base_location": HOME, "structures": {"starter_house": {"origin": HOME}},
        "xp_farm": {"enabled": True},
        "xp_kiln": {"origin": [POS[0], POS[1] - 1, POS[2]], "finished": True},
    })
    sim = Kitchen(monkeypatch, [(LOG, 16), (COAL, 9), (BREAD, 32)])
    sim.live = dict(experience_total=123, experience_level=10, dimension="minecraft:overworld",
                    world_time=5000, is_dead=False, is_on_ground=True, is_pathing=False,
                    health=20, food_level=20, block_position=dict(zip("xyz", HOME)))
    sim.reward = 1
    sim.block = {"id": "minecraft:furnace", "loaded": True, "state": {"lit": "false"}}

    def stack(i, value):
        return dict(slot=i, id=value[0] if value else "minecraft:air", count=value[1] if value else 0)

    def dispatch(route, payload):
        if route == "get_state":
            return sim.live
        if route == "get_block":
            assert tuple(payload[k] for k in "xyz") == POS
            return sim.block
        if route == "get_screen":
            if sim.open:
                screen = sim.dispatch(route, payload)
            else:
                screen = dict(type="InventoryMenu", sync_id=0,
                              slots=[stack(i, sim.pack.get(i-6)) for i in range(46)])
            return dict(screen, cursor=stack(-1, sim.cursor), cursor_empty=not sim.cursor,
                        total_slots=len(screen["slots"]))
        if route == "inventory_click" and payload["type"] == "QUICK_MOVE":
            sim.live["experience_total"] += sim.reward
        return sim.dispatch(route, payload)

    sim.client.transport.dispatch = dispatch
    monkeypatch.setattr(farm, "_travel", lambda *a: True)
    monkeypatch.setattr(station_jobs, "get_nearby_entities", lambda *a, **kw: [])
    monkeypatch.setattr(farm, "time", SimpleNamespace(time=lambda: 1000, sleep=lambda _: None))
    monkeypatch.setattr(farm, "gather_charcoal_logs", lambda *a: 0)
    return state, sim


def test_opt_in_local_daylight_target_and_timer(site):
    state, sim = site
    signals = SimpleNamespace(safe_for_local_work=True, dimension="minecraft:overworld", position=HOME,
                              world_time=1000, free_pack_slots=14, count=sim.carried, experience_level=32)
    assert farm.select(state, signals, True, 1000).kind == farm.OpportunityKind.XP_FARM
    assert not farm.select(state, signals, False, 1000)
    for attr, value in (("world_time", 15000), ("experience_level", 33), ("position", (999, 40, 1)),
                        ("free_pack_slots", 10), ("safe_for_local_work", False), ("dimension", "nether")):
        bad = SimpleNamespace(**{**vars(signals), attr: value})
        assert not farm.select(state, bad, True, 1000)
    for config in ({}, {"enabled": 1}, {"enabled": True, "target_level": 34},
                   {"enabled": True, "next_check": 1001}, {"enabled": True, "target_level": 12}):
        state.custom_data["xp_farm"] = config
        assert not farm.select(state, signals, True, 1000)
    state.custom_data.pop("xp_farm")
    assert not farm.run(sim.client, state)[0] and not sim.calls


def load(state, sim):
    done, why, before, after = farm.run(sim.client, state)
    assert not done and "loaded 8" in why and before == after == 123
    assert sim.open is None and sim.cursor is None
    assert sim.carried(LOG) == 8 and sim.carried(COAL) == 8 and sim.carried(BREAD) == 32
    config = state.custom_data["xp_farm"]
    assert config["pending"]["count"] == 8 and config["next_check"] == 1090
    assert "not due" in farm.run(sim.client, state)[1]
    config["next_check"] = 0
    return config


@pytest.mark.parametrize("reward", [0, 2])
def test_credit_only_after_verified_collection_and_xp_increase(site, reward):
    state, sim = site
    config = load(state, sim)
    sim.reward = reward
    sim.furnaces[POS] = {0: None, 1: None, 2: [farm.kiln.CHARCOAL, 8]}
    ok, why, before, after = farm.run(sim.client, state)
    assert ok is bool(reward) and after == before + reward and before == 123
    assert "pending" not in config and config["last_gain"] == reward
    assert sim.carried(farm.kiln.CHARCOAL) == 8 and sim.open is None
    config["next_check"] = 0
    assert "loaded 4" in farm.run(sim.client, state)[1]
    assert sim.carried(LOG) == 4 and sim.carried(farm.kiln.CHARCOAL) == 7


@pytest.mark.parametrize("reason", ["still cooking", "wrong output", "partial", "wrong location"])
def test_never_take_or_overwrite_a_changed_or_incomplete_batch(site, reason):
    state, sim = site
    config = load(state, sim)
    if reason == "wrong output":
        sim.furnaces[POS] = {0: None, 1: None, 2: ["minecraft:iron_ingot", 8]}
    if reason == "partial":
        sim.furnaces[POS][0][1] -= 1
    if reason == "wrong location":
        config["pending"]["position"][0] += 1
    sim.calls.clear()
    assert not farm.run(sim.client, state)[0]
    assert "inventory_click" not in sim.calls and sim.open is None and config["pending"]


def test_stale_empty_batch_abandoned_before_another_load(site):
    state, sim = site
    config = load(state, sim)
    sim.furnaces[POS][0] = None
    sim.calls.clear()
    done, why, before, after = farm.run(sim.client, state)
    assert not done and "kiln empty" in why and before == after == 123
    assert "pending" not in config and "inventory_click" not in sim.calls
    assert config["next_check"] == 1000 + farm.RETRY
    config["next_check"] = 0
    sim.pack[4][1] = 9
    assert "loaded 4" in farm.run(sim.client, state)[1]


def test_short_batch_collects_while_lit_but_next_load_waits_for_cooldown(site):
    state, sim = site
    sim.pack[3][1] = 10
    assert "loaded 6" in farm.run(sim.client, state)[1]
    config = state.custom_data["xp_farm"]
    config["next_check"] = 0
    sim.furnaces[POS] = {0: None, 1: None, 2: [farm.kiln.CHARCOAL, 6]}
    sim.block["state"]["lit"] = "true"
    assert farm.run(sim.client, state)[0]
    sim.pack[3][1] = 10
    sim.calls.clear()
    config["next_check"] = 0
    assert "waiting for kiln to cool" in farm.run(sim.client, state)[1]
    assert "inventory_click" not in sim.calls and "pending" not in config
    assert config["next_check"] == 1090
    sim.block["state"]["lit"] = "false"
    config["next_check"] = 0
    assert "loaded 6" in farm.run(sim.client, state)[1]


@pytest.mark.parametrize("unknown", [{"loaded": False}, {"loaded": None}, {"state": {}}, {"state": {"lit": 0}}])
def test_no_load_without_observed_cold_furnace(site, unknown):
    state, sim = site
    sim.block.update(unknown)
    assert not farm.run(sim.client, state)[0]
    assert "inventory_click" not in sim.calls and "pending" not in state.custom_data["xp_farm"]


def test_grove_replenishes_logs_without_spending_the_last_crafting_wood(site, monkeypatch):
    state, sim = site
    sim.pack[3][1] = 4

    def gather(client, state, amount, anchor):
        assert amount == 6 and anchor == HOME
        sim.pack[3][1] += amount
        return amount

    monkeypatch.setattr(farm, "gather_charcoal_logs", gather)
    assert "loaded 6" in farm.run(sim.client, state)[1]
    assert sim.carried(LOG) == 4 and sim.carried(COAL) == 8


@pytest.mark.parametrize("reason", ["occupied", "low fuel", "wood", "food", "xp", "target", "bank", "night"])
def test_fails_closed_before_spending(site, reason):
    state, sim = site
    if reason == "occupied":
        sim.furnaces[POS][0] = ["minecraft:raw_iron", 4]
    elif reason == "low fuel":
        sim.pack[4][1] = 8
    elif reason == "wood":
        sim.pack[3][1] = 4
    elif reason == "food":
        sim.pack[5][1] = 31
    elif reason == "xp":
        del sim.live["experience_total"]
    elif reason == "target":
        sim.live["experience_level"] = 33
    elif reason == "bank":
        state.custom_data["furnace_bank"] = {"origin": [POS[0]-1, POS[1]-1, POS[2]-2]}
    elif reason == "night":
        sim.live["world_time"] = 13000
    assert not farm.run(sim.client, state)[0]
    assert "inventory_click" not in sim.calls and sim.open is None


def test_build_only_after_protecting_cobble_reserve(site, monkeypatch):
    state, sim = site
    record = state.custom_data["xp_kiln"]
    record["finished"] = False
    sim.pack[6] = ["minecraft:cobblestone", 64]
    assert "building material reserve" in farm.run(sim.client, state)[1]
    state.custom_data["xp_farm"]["next_check"] = 0
    sim.pack[7] = ["minecraft:cobblestone", 8]

    def build(client, state, blueprint):
        assert blueprint.key == "xp_kiln"
        record["finished"] = True
        return True, "built", 0, 1

    monkeypatch.setattr(farm.blueprint, "run", build)
    load(state, sim)


@pytest.mark.parametrize("protected", [True, False])
def test_top_up_only_from_managed_fuel_stock(site, monkeypatch, tmp_path, protected):
    from baritone_client.common import container_transfer, storage_catalog

    monkeypatch.delenv("MC_SHARED_STORAGE_CATALOG", raising=False)
    state, sim = site
    state.checkpoint_dir = tmp_path
    state.bound_world_identity = SimpleNamespace(stable_hash="synthetic")
    sim.pack[4][1] = 8
    chest = (13, 65, 12)
    catalog = storage_catalog.catalog_for(None, state)
    catalog.observe_inventory(chest, [dict(slot=0, id=COAL, count=64)], dimension="minecraft:overworld",
                              capacity_slots=27, purpose="general_storage")
    if protected:
        catalog.register_container((14, 65, 12), dimension="minecraft:overworld", metadata={"player_owned": True})

    def take(client, pos, items, **kwargs):
        assert not protected and pos == chest and items == [COAL] and kwargs["target_total"] == 9
        sim.pack[4][1] += 1
        return 1

    monkeypatch.setattr(container_transfer, "withdraw_bounded_items", take)
    why = farm.run(sim.client, state)[1]
    assert ("fuel reserve" if protected else "loaded 8") in why
