"""Reward partial ward gold without postponing the remaining work."""

import pytest

from baritone_client.automator import iron_stockpile as trips
from tests.test_iron_stockpile import _gold_trip, bot, gold, no_incidental_ores, state


@pytest.mark.parametrize("dug", [1, 7])
def test_partial_gold_return_reopens_after_success_rest(bot, gold, monkeypatch, dug):
    bot.gold_ingots, bot.raw_gold = 1, 1
    ok, _, goals, record = _gold_trip(bot, monkeypatch, dug_gold=dug, mined_iron=0)
    assert goals == [9] and ok
    assert record["gold_failures"] == 0 and "gold_next" not in record
    resume = 1000 + trips.SUCCESS_REST
    assert record["gold_retry"] == resume
    checkpoint = state({trips.KEY: record})
    assert not trips.gold_trip_due(bot, checkpoint, now=resume - 1)
    assert trips.gold_trip_due(bot, checkpoint, now=resume)
    gold.gold = False
    assert not trips.gold_trip_due(bot, checkpoint, now=resume)


@pytest.mark.parametrize("dug", [8, 9])
def test_full_or_over_quota_keeps_the_long_rest(bot, gold, monkeypatch, dug):
    bot.gold_ingots, bot.raw_gold = 1, 1
    ok, _, goals, record = _gold_trip(bot, monkeypatch, dug_gold=dug, mined_iron=0)
    assert goals == [9] and ok
    assert record["gold_next"] == 1000 + trips.GOLD_TRIP_REST
