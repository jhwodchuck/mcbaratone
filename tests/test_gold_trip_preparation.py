"""A worn iron tool and a spare stone tool must not deadlock gold work."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import iron_stockpile as trips
from baritone_client.common import piglin_ward, tunnel_miner as tm
from tests.test_iron_stockpile import bot, gold, home, crafted, state, PLANKS, _gold_trip


@pytest.fixture
def worn(bot, gold):
    bot.pick_damage = 250 - tm.PICKAXE_RETURN_RESERVE
    bot.extra = [PLANKS, {"id": "minecraft:stone_pickaxe", "count": 1, "max_damage": 131, "damage": 3}]
    bot.ingots, bot.banked, bot.raw_iron = 4, 0, 36
    return bot


def test_scheduler_can_reach_home_preparation_then_mine(worn, home, crafted, monkeypatch):
    signals = SimpleNamespace(health=20, nearby_hostiles=0)
    assert trips.supply_due(worn, state(), signals, now=1000)
    assert not crafted
    ok, _, goals, record = _gold_trip(worn, monkeypatch, dug_gold=1, mined_iron=0)
    assert ok and goals == [piglin_ward.WARD_STOCK * piglin_ward.WARD_GOLD]
    assert crafted == [(trips.IRON_PICKAXE, 1)]
    assert "gold_next" not in record and record["gold_retry"] == 1000 + trips.SUCCESS_REST


@pytest.mark.parametrize("case", ["rest", "unsafe", "satisfied", "no_wood", "no_iron", "unknown"])
def test_prep_keeps_safety_resource_and_rest_gates(worn, gold, case):
    st = state()
    signals = SimpleNamespace(health=20, nearby_hostiles=0)
    if case == "rest":
        st.custom_data[trips.KEY] = {"gold_next": 1001}
    elif case == "unsafe":
        signals.nearby_hostiles = 1
    elif case == "satisfied":
        gold.gold = False
    elif case == "no_wood":
        worn.extra = worn.extra[1:]
    elif case == "no_iron":
        worn.raw_iron, worn.banked = 0, 38
    else:
        worn.pick_damage = None
    assert not trips.supply_due(worn, st, signals, now=1000)


def test_false_craft_success_stays_home_and_retries_without_spending_trip(worn, home, monkeypatch):
    monkeypatch.setattr("baritone_client.common.inventory.craft", lambda *args: True)
    monkeypatch.setattr(trips, "choose_entrance", lambda *a: pytest.fail("unprepared departure"))
    st = state()
    ok, reason, *_ = trips.run_supply_trip(worn, st, now=1000)
    assert not ok and "durable iron-tier pickaxe" in reason
    record = st.custom_data[trips.KEY]
    assert record["gold_retry"] == 1600 and "next_trip" not in record
    assert "gold_next" not in record
    assert not worn.dug
    worn.raw_iron = worn.ingots = worn.banked = 0
    assert trips.select_mining_job(worn, st, None, 1001).kind is trips.OpportunityKind.IRON_REFILL


def test_failed_snapshot_does_not_authorize_preparation():
    rows = [{"id": trips.IRON_PICKAXE, "count": 1, "slot": 0, "damage": 1, "max_damage": 250}]
    client = SimpleNamespace(transport=SimpleNamespace(
        dispatch=lambda *args: {"snapshot_valid": False, "inventory": rows}))
    assert trips._gold_pickaxe_ready(client) is None


def test_worn_twin_does_not_hide_a_ready_tool(worn):
    worn.extra.append({"id": trips.IRON_PICKAXE, "count": 1, "damage": 0, "max_damage": 250})
    assert trips._gold_pickaxe_ready(worn) is True


@pytest.mark.parametrize("item,count,enough", [
    ("oak_planks", 1, False), ("oak_planks", 2, True),
    ("stick", 1, False), ("stick", 2, True),
    ("warped_stem", 1, False), ("birch_log", 1, True),
])
def test_preparation_needs_a_complete_supported_stick_recipe(worn, item, count, enough):
    worn.extra = [{"id": "minecraft:" + item, "count": count}]
    assert trips.gold_trip_due(worn, state(), now=1000) is enough


def test_wood_lost_during_preparation_cannot_start_a_gather(worn, monkeypatch, crafted):
    monkeypatch.setattr(trips, "_stock_pickaxe_materials", lambda *args: worn.extra.clear())
    worn.ingots = 8
    assert not trips._ensure_iron_pickaxe(worn, state())
    assert not crafted
