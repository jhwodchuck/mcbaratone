"""Gold branches use the verified descent and retain it through checkpoints."""

import pytest

from baritone_client.automator import iron_stockpile, mining_checkpoint
from baritone_client.automator.gold_branch import MiningRoute, RETRY_KEY
from baritone_client.common import tunnel_miner as tm
from tests.test_iron_stockpile import bot, gold, state  # noqa: F401


def staircase(rise=8):
    return [(16 + i, 70 - i, 0) for i in range(19)] + [(34 + i, 52 + i, 0) for i in range(1, rise + 1)]


def test_gold_uses_last_deepest_cell_only_after_substantial_rise():
    short = staircase(7)
    assert MiningRoute([], short, {}, gold=True).spine == short
    full = staircase()
    full[17] = (33, 52, 0)
    assert MiningRoute([], full, {}, gold=False).spine == full
    route = MiningRoute(full[:3], full[3:], {}, gold=True)
    assert route.spine == full[3:19]
    assert route.complete(route.spine) == full
    assert route.complete(route.spine[:-1]) == full[:18]
    fork = [(34, 52, 1)]
    assert route.complete(route.spine + fork) == full[:19] + fork


@pytest.mark.parametrize("returned,reason,gain,retry", [
    (True, "no safe route", 0, True),
    (False, "no safe route", 0, False),
    (True, "inventory full", 0, False),
    (True, "no safe route", 1, False),
])
def test_only_returned_empty_exhaustion_changes_next_gold_start(
        bot, gold, monkeypatch, returned, reason, gain, retry):  # noqa: F811
    full = staircase()
    saved = tm.saved_route(full)
    rec = {"entrance": saved[0], "spine": saved}
    st = state({iron_stockpile.KEY: rec})
    bot.torches = 12
    observed = []
    monkeypatch.setattr(mining_checkpoint, "checkpoint_progress", lambda *_: observed.append)
    monkeypatch.setattr("baritone_client.common.tunnel_travel_defense.intact_route_start", lambda *_: 2)
    monkeypatch.setattr(iron_stockpile, "_at_cell", lambda *_: True)
    monkeypatch.setattr("baritone_client.common.navigation.goto", lambda *a, **kw: True)

    def descend(miner, spine):
        assert spine == miner.trail == full[2:19]
        assert miner.min_y == -16
        assert full[-1] not in miner.own
        x, y, z = full[-1]
        assert (x, y - 1, z) in miner._protected_floors(spine[-1])
        miner._note_progress()

    def mine(miner, goal, count):
        bot.raw_gold = gain
        return reason

    monkeypatch.setattr(tm.TunnelMiner, "descend", descend)
    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _: returned)
    ok, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)
    assert observed == [full] and rec["spine"] == saved
    assert rec["return_pending"] == (not returned)
    assert ok == bool(gain)
    assert (RETRY_KEY in rec) == retry
    if not gain:
        assert rec["gold_retry"] == 1600 and "gold_next" not in rec
    route = MiningRoute([], full, rec, gold=True)
    end = 19 - tm.BACKTRACK_STEPS - 1 if retry else 19
    assert route.spine == full[:end]
    assert MiningRoute([], full, rec, gold=False).spine == full


def test_retry_clears_on_gain_and_does_not_follow_an_unrelated_endpoint():
    full = staircase()
    rec = {"spine": tm.saved_route(full)}
    route = MiningRoute([], full, rec, gold=True)
    route.record_result(rec, route.spine, "no safe route", False)
    assert MiningRoute([], full[:-1], rec, gold=True).spine == full[:-1]
    route.record_result(rec, route.spine, "quota", True)
    assert RETRY_KEY not in rec


def test_exhausted_retries_cannot_strand_search_at_the_entrance():
    full = staircase()
    rec = {"spine": tm.saved_route(full)}
    route = MiningRoute([], full, rec, gold=True)
    route.record_result(rec, route.spine, "no safe route", False)
    earlier = MiningRoute([], full, rec, gold=True)
    assert len(earlier.spine) < len(route.spine)
    earlier.record_result(rec, earlier.spine, "no safe route", False)
    assert MiningRoute([], full, rec, gold=True).spine == route.spine
    earlier.record_result(rec, earlier.spine[:2], "no safe route", False)
    assert RETRY_KEY not in rec
