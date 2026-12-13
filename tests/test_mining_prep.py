"""Home preparation can unlock gold mining without charging a trip attempt."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import iron_stockpile as mine, mining_prep as prep
from baritone_client.automator.adaptive_scheduler import AdaptiveScheduler, DecisionTrace, FleetRole, OpportunityKind
from tests.test_adaptive_scheduler import _post_food_planner, _signals
from tests.test_iron_stockpile import bot, crafted, home, state


@pytest.fixture
def setup(bot, home, monkeypatch):
    monkeypatch.setattr("baritone_client.automator.armor_upkeep.equipped_pieces", lambda _: 4)
    monkeypatch.setattr(prep.piglin_ward, "gold_wanted", lambda *_: True)
    bot.pos = (80, 70, 0)
    bot.ingots = mine.LOW_STOCK + 5
    bot.extra = [{"id": "minecraft:stick", "count": 1}]
    home.planks = 8
    return state()


def test_scheduler_reaches_home_and_unlocks_gold(bot, crafted, home, setup):
    scheduler = AdaptiveScheduler(bot, SimpleNamespace(), setup)
    signals = _signals(inventory={"minecraft:bread": 64})
    assert not mine.gold_trip_due(bot, setup)
    completed = _post_food_planner().completed_phases()
    trace = DecisionTrace(setup, FleetRole.BALANCED, signals, completed, scheduler._COOLDOWNS)
    job = scheduler.select_local_opportunity(signals, completed, trace=trace)
    assert trace.mining_reasons["gold_trip"] == "missing_carried_stick_materials"
    assert job.kind is OpportunityKind.MINING_PREP
    assert not home.fetched
    outcome = scheduler.run_local_opportunity(job)
    assert outcome.success and (outcome.before, outcome.after) == (0, 1)
    assert bot.pos == (0, 70, 0)
    assert home.planks == 6 and crafted == [(mine.IRON_PICKAXE, 1)]
    history = setup.custom_data["adaptive_scheduler"]["opportunities"]
    assert history["mining_prep"]["verified_delta_total"] == 1
    assert mine.select_mining_job(bot, setup, signals, 1000).kind is OpportunityKind.GOLD_TRIP


def test_prep_has_its_own_clock_and_trace(bot, setup):
    mine._record(setup).update(gold_next=5000, next_trip=5000)
    trace = SimpleNamespace(mining_reasons={})
    signals = _signals()
    assert mine.select_mining_job(bot, setup, signals, 1000, trace=trace) is None
    assert prep.select_mining_prep(bot, setup, signals, 1000, lambda *_: True, trace)
    assert prep.select_mining_prep(bot, setup, signals, 1000, lambda *_: False, trace) is None
    assert trace.mining_reasons["mining_prep"] == "cooldown"


@pytest.mark.parametrize("case", ["unreachable", "unsafe", "stale", "empty", "unverified"])
def test_prep_refusals_do_not_claim_progress(bot, home, crafted, setup, monkeypatch, case):
    if case == "unreachable":
        monkeypatch.setattr(mine, "_walk_home", lambda *_: True)  # claimed arrival only
    elif case == "unsafe":
        bot.health = 4
    elif case == "stale":
        bot.pick_id = mine.IRON_PICKAXE
    elif case == "empty":
        home.planks = 0
    else:
        monkeypatch.setattr("baritone_client.common.inventory.craft", lambda *_: True)
    ok, detail, before, after = prep.run_mining_prep(bot, setup)
    assert not ok and before == after == 0 and not crafted
    if case == "empty":
        assert "missing stick materials" in detail
    elif case == "unverified":
        assert "not verified" in detail
    else:
        assert not home.fetched
