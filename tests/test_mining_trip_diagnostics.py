"""Offline trip summaries include refusals, interruptions and verified digs."""

import json

import pytest

from baritone_client import observability
from baritone_client.automator import iron_preparation, iron_stockpile as trips
from baritone_client.common import tunnel_miner as tm
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from tests.test_iron_stockpile import bot, gold, state, with_ore


@pytest.fixture
def summary(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)

    def read():
        rows = (tmp_path / "telemetry" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        event, = [row for row in map(json.loads, rows) if row["event"] == "mining_trip"]
        assert 0 < event["started_at"] <= event["ended_at"] <= event["unix_time"]
        assert event["duration_ms"] >= 0
        return event

    return read


@pytest.mark.parametrize("stock,kind", [(0, "iron"), (trips.LOW_STOCK, "gold")])
def test_refusal_before_descent_reaches_the_journal_once(bot, monkeypatch, summary, stock, kind):
    bot.banked = stock
    reason = "not enough verified inventory space for iron"
    monkeypatch.setattr(iron_preparation, "prepare_iron_inventory", lambda *_: reason)
    assert trips.run_supply_trip(bot, state()) == (False, reason, stock, stock)
    event = summary()
    assert event["kind"] == kind and event["stop_reason"] == reason
    assert event["moves"] == event["ores_dug"] == 0 and event["ores_by_block"] == {}
    assert event["torches_placed"] == 0 and event["path_light_checks"] == {}
    assert event["returned"] is None and not event["success"]


def test_path_lighting_is_separate_from_new_dig_progress(summary):
    stats = tm.TripStats(torches=1, path_light_checks={"covered": 3, "placed": 1})
    trips._TripObservation(stats=stats).emit(False, "time")
    event = summary()
    assert event["torches_placed"] == 1
    assert event["path_light_checks"] == {"covered": 3, "placed": 1}
    assert event["moves"] == event["ores_dug"] == 0 and not event["success"]


def test_completed_trip_counts_only_observed_ore_blocks(bot, summary, monkeypatch):
    monkeypatch.setattr(trips, "MAX_RAW_PER_TRIP", 3)
    with_ore(bot, 64)
    ok, detail, _, _ = trips.run_supply_trip(bot, state())
    event = summary()
    assert event["success"] == ok is True and event["returned"]
    assert event["kind"] == "iron" and event["stop_reason"] == "quota"
    assert event["moves"] > 0 and f"{event['moves']} tunnel moves" in detail
    iron = sum(block == "minecraft:iron_ore" for _, block in bot.dug)
    assert 0 < iron == event["ores_dug"] < len(bot.dug)
    assert event["ores_by_block"] == {"minecraft:iron_ore": iron}


def test_gold_abort_keeps_digs_even_if_the_drop_is_never_picked_up(bot, gold, monkeypatch, summary):
    def mine(miner, *_):
        cell = (1, 65, 1)
        bot.blocks[cell] = "minecraft:deepslate_gold_ore"
        miner.dig(cell)
        miner.dig(cell)  # already open
        raise tm.MineAbort("health low")

    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    trips.run_supply_trip(bot, state())
    event = summary()
    assert event["kind"] == "gold" and event["stop_reason"] == "health low"
    assert event["ores_by_block"] == {"minecraft:deepslate_gold_ore": 1}
    assert event["returned"] and event["ores_dug"] == 1


def test_retreat_failure_preserves_mining_stop_reason(bot, monkeypatch, summary):
    def mine(miner, *_):
        bot.state_error = True
        return "quota"

    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    assert not trips.run_supply_trip(bot, state())[0]
    event = summary()
    assert not event["returned"] and event["mining_stop_reason"] == "quota"
    assert "get_state failed" in event["stop_reason"]


@pytest.mark.parametrize("exc", [PlayerDeathDetected(), SurvivalRecoveryRequired(), ValueError()])
def test_exception_emits_once_and_propagates_unchanged(bot, monkeypatch, summary, exc):
    def descend(miner, _spine):
        miner.stats.moves = 7
        raise exc

    monkeypatch.setattr(tm.TunnelMiner, "descend", descend)
    with pytest.raises(type(exc)) as caught:
        trips.run_supply_trip(bot, state())
    assert caught.value is exc
    event = summary()
    assert event["moves"] == 7 and event["stop_reason"] == type(exc).__name__
    assert not event["success"] and event["returned"] is None


def test_failed_event_sink_cannot_change_trip_result(bot, monkeypatch):
    def failed(*args, **kwargs):
        raise OSError("journal unavailable")

    monkeypatch.setattr(observability, "emit_event", failed)
    monkeypatch.setattr(iron_preparation, "prepare_iron_inventory", lambda *_: "pack full")
    assert trips.run_supply_trip(bot, state()) == (False, "pack full", 0, 0)
