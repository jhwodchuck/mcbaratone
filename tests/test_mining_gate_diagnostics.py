"""Mining decisions report the first real blocker without extra bridge calls."""

from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import iron_stockpile as trips, mining_prep
from baritone_client.automator.adaptive_scheduler import GameSignals
from baritone_client.automator.end_readiness import FleetRole
from baritone_client.automator.scheduler_diagnostics import DecisionTrace
from baritone_client.automator.state_manager import Phase
from tests.test_gold_trip_preparation import worn
from tests.test_iron_stockpile import bot, gold, state


def decide(client, st, *, health=20):
    signals = SimpleNamespace(health=health, nearby_hostiles=0, observed=True, safe_for_local_work=True)
    trace = DecisionTrace(st, FleetRole.BALANCED, signals, (Phase.SPAWN_BOOTSTRAP,), {})
    offer = trips.select_mining_job(client, st, signals, 1000, None, trace)
    if offer:
        trace.offers.append(offer)
    return trace


def gates(trace):
    return trace._gates(1000, None, {}, trace.state.custom_data.get(trips.KEY, {}), 32)


@pytest.mark.parametrize("reason", [
    "missing_carried_stick_materials", "insufficient_carried_iron",
    "iron_pickaxe_unverified", "gold_not_requested",
])
def test_gold_material_blockers_share_the_selection_reads(worn, gold, monkeypatch, reason):
    if reason == "missing_carried_stick_materials":
        worn.extra = worn.extra[1:]
    elif reason == "insufficient_carried_iron":
        worn.raw_iron, worn.banked = 0, 40
    elif reason == "iron_pickaxe_unverified":
        worn.pick_damage = None
    else:
        gold.gold = False
    calls = []
    dispatch = worn.dispatch

    def counted(route, payload):
        calls.append(route)
        return dispatch(route, payload)

    monkeypatch.setattr(worn, "dispatch", counted)
    assert trips.select_mining_job(worn, state(), SimpleNamespace(health=20), 1000) is None
    baseline = calls.copy()
    calls.clear()
    trace = decide(worn, state())
    result = gates(trace)
    assert result["gold_trip"]["reason"] == reason
    assert result["iron_refill"]["reason"] == "stock_met"
    assert trace.mining_stock == worn.ingots + worn.banked + worn.raw_iron
    assert calls == baseline


def test_stock_and_cooldown_are_independent(bot):
    trace = decide(bot, state())
    result = gates(trace)
    assert result["gold_trip"]["reason"] == "iron_refill_required"
    assert result["iron_refill"]["reason"] == "offered"
    bot.armed = False
    trace = decide(bot, state({trips.KEY: {"gold_next": 1200}}))
    result = gates(trace)
    assert result["gold_trip"]["reason"] == "cooldown"
    assert result["gold_trip"]["not_before"] == 1200
    assert result["iron_refill"]["reason"] == "missing_usable_weapon"
    assert trace.mining_stock is None


def test_resumed_empty_trip_reports_effective_retry_and_no_stale_rest(bot):
    stock = {"last_attempt": 500, "gold_failures": 3,
             "gold_retry": 1100, "gold_next": 500 + trips.GOLD_TRIP_REST}
    trace = decide(bot, state({trips.KEY: stock}))
    gate = gates(trace)["gold_trip"]
    assert gate["not_before"] == gate["gold_retry"] == 1100
    assert "gold_next" not in gate
    later = trace._gates(1101, None, {"gold_trip": 1150}, stock, 32)["gold_trip"]
    assert later["not_before"] == 1150
    assert "gold_next" not in later and "gold_retry" not in later
    stock["last_attempt"] = 300
    assert gates(trace)["gold_trip"]["not_before"] == stock["gold_next"]


def test_signals_can_block_before_observation(bot, monkeypatch):
    monkeypatch.setattr(bot, "dispatch", lambda *args: pytest.fail("extra read"))
    result = gates(decide(bot, state(), health=14))
    assert result["iron_refill"]["reason"] == result["gold_trip"]["reason"] == "low_health"


def test_emitted_decision_distinguishes_prep_from_trip(worn, monkeypatch):
    worn.extra = worn.extra[1:]
    st = state()
    signals = GameSignals(observed=True, entities_observed=True, dimension="minecraft:overworld",
                          health=20, food=20, inventory={})
    trace = DecisionTrace(st, FleetRole.BALANCED, signals, (Phase.SPAWN_BOOTSTRAP,), {})
    assert trips.select_mining_job(worn, st, signals, 1000, None, trace) is None
    prep = mining_prep.select_mining_prep(worn, st, signals, 1000, lambda *_: True, trace)
    assert prep is not None
    trace.offers.append(prep)
    events = []
    monkeypatch.setattr(observability, "emit_event", lambda name, **fields: events.append((name, fields)))
    monkeypatch.setattr(worn, "dispatch", lambda *args: pytest.fail("extra read during logging"))
    trace.emit(local=prep)
    event, = [fields for name, fields in events if name == "scheduler_decision"]
    assert event["selected"] == "mining_prep"
    assert event["mining_stock"] == 40
    assert event["gates"]["mining_prep"]["reason"] == "offered"
    assert event["gates"]["gold_trip"]["reason"] == "missing_carried_stick_materials"
    assert event["gates"]["iron_refill"]["reason"] == "stock_met"
