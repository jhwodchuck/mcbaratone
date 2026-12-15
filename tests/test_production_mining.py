"""Emergency mining reserves, production in progress and machine supply goals."""

import pytest

from baritone_client.automator import furnace_bank, iron_stockpile as trips, mining_gates
from baritone_client.automator.local_opportunity import OpportunityKind as Job
from baritone_client.common.tunnel_miner import TunnelMiner
from tests.test_iron_stockpile import bot, gold, state


def test_dispatch_targets_gold_below_refill_threshold_with_reserve(bot, gold, monkeypatch):
    bot.ingots, bot.banked = 7, 15
    spine = [[16 + n, 70, 0] for n in range(3)]
    st = state({trips.KEY: {"entrance": spine[0], "spine": spine}})
    assert trips.select_mining_job(bot, st, None, 1000).kind is Job.GOLD_TRIP

    def mine(miner, goal, count):
        bot.raw_gold = 2
        assert count() == 2
        return "deadline"

    monkeypatch.setattr(TunnelMiner, "descend", lambda *_: None)
    monkeypatch.setattr(TunnelMiner, "mine", mine)
    monkeypatch.setattr(TunnelMiner, "retreat", lambda *_: True)
    ok, detail, before, after = trips.run_mining_job(bot, st, Job.GOLD_TRIP, lambda *_: True)
    assert ok and (before, after) == (0, 2)
    assert "raw gold 0->2" in detail


@pytest.mark.parametrize("missing", ["reserve", "pick", "requested", "rest"])
def test_low_stock_requires_carried_reserve_durable_pick_and_eligible_gold(bot, gold, missing):
    bot.ingots, bot.banked = 7, 15
    st = state()
    if missing == "reserve":
        bot.ingots, bot.raw_iron = 6, 1
    elif missing == "pick":
        bot.pick_id = "minecraft:stone_pickaxe"
    elif missing == "requested":
        gold.gold = False
    else:
        trips._record(st)["gold_retry"] = 1001
    assert trips.select_mining_job(bot, st, None, 1000).kind is Job.IRON_REFILL
    assert not trips.run_mining_job(bot, st, Job.GOLD_TRIP, lambda *_: missing != "rest")[0]


def test_pending_batch_delays_refill_but_never_funds_gold(bot, gold):
    bot.ingots, bot.banked = 6, 18
    origin = [0, 70, 0]
    key = ",".join(map(str, furnace_bank.furnaces(origin)[0]))
    row = {"item": trips.RAW_IRON, "count": 8, "ready_at": 1080}
    st = state({furnace_bank.KEY: {"finished": True, "origin": origin, "last_tended": 1000,
                                   "furnaces": {key: row}}})
    assert trips.select_mining_job(bot, st, None, 1000) is None
    assert trips.iron_stock(bot, st) == 24
    assert trips.select_mining_job(bot, st, None, 1141).kind is Job.IRON_REFILL
    row["ready_at"] = 2800  # unfuelled batch
    assert trips.select_mining_job(bot, st, None, 1000).kind is Job.IRON_REFILL
    row.update(count=7, ready_at=1070)
    assert trips.select_mining_job(bot, st, None, 1000).kind is Job.IRON_REFILL


def test_machine_iron_demand_does_not_starve_gold(bot, gold):
    bot.ingots, bot.banked = 17, 15
    st = state({"cane_machine": {"enabled": True, "origin": [0, 70, 0]}})
    assert mining_gates.refill_target(st) == 38
    assert trips.select_mining_job(bot, st, None, 1000).kind is Job.GOLD_TRIP
    gold.gold = False
    assert trips.select_mining_job(bot, st, None, 1000).kind is Job.IRON_REFILL
    bot.ingots += 6
    assert trips.select_mining_job(bot, st, None, 1000) is None
