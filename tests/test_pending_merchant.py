"""Read-only merchant follow-up after a lost emerald sale receipt."""
from copy import deepcopy
import time

import pytest

from baritone_client.automator import pending_merchant as recovery, village_trading as trips
from baritone_client.common import pearl_market as market
from tests.test_village_trading import DEST, GEM, HOME, location, menu, offer, run


@pytest.fixture
def ticket(run, monkeypatch):
    client, state, bridge, events = run
    monkeypatch.delenv(recovery.APPROVED_AT, raising=False)
    monkeypatch.setattr(trips.pearl_supplies, "_sources", lambda *a, **k: pytest.fail("cargo load"))
    monkeypatch.setattr(trips.trading_hall, "tend", lambda *a, **k: pytest.fail("build attempt"))
    bridge.entity["level"] = 1
    bridge.screen = menu(offer(market.FLESH, 32, GEM, uses=3), level=1, xp=6)
    bridge.counts[GEM] = 3
    seen = time.time() - 800
    known = dict(level=1, xp=4, profession="cleric", position=list(DEST), seen=seen,
                 buys=[market.FLESH], sells_pearls=False)
    order = dict(villager="adult", before=2, paid_before=32, payment=market.FLESH,
                 result=GEM, price=32, quantity=1, at=seen + .01,
                 earn_evidence=dict(xp=2, index=0, uses=2))
    book = state.custom_data[trips.KEY] = dict(world="world", merchants={"adult": known},
                                             visits=[], pending=order)
    yield book
    assert "select_trade" not in bridge.calls and "inventory_click" not in bridge.calls
    assert bridge.loc == HOME and not bridge.opened


@pytest.mark.parametrize("legacy", [True, False])
def test_reconcile_earned_emerald_without_order_or_duplicating_credit(run, ticket, monkeypatch, legacy):
    client, state, bridge, events = run
    if legacy:
        ticket["pending"].pop("earn_evidence")
        monkeypatch.setenv(recovery.APPROVED_AT, str(ticket["pending"]["at"] + 1))
        assert not trips.attempt(client, state, 8)
        assert not bridge.calls
        monkeypatch.setenv(recovery.APPROVED_AT, str(ticket["pending"]["at"]))
    else:
        bridge.screen["merchant_offers"][0]["uses"] = 0  # Restock
    state.get_locations = lambda k: {k: [location((50, 70, 0)), location(DEST)]}
    assert trips.attempt(client, state, 8)
    assert "pending" not in ticket and "pending" not in bridge.before[-1]
    assert ticket["merchants"]["adult"]["xp"] == 6
    assert bridge.calls.count("entity_interact") == 1
    assert not any(e["event"] == "villager_trade" for e in events)
    assert any(e.get("reason") == "earned_confirmed" for e in events)
    assert events[-1]["trades"] == events[-1]["emeralds"] == 0
    assert events[-1]["returned"] and events[-1]["destination"] == list(DEST)
    assert not trips.attempt(client, state, 8)


@pytest.mark.parametrize("fault", ["none", "different_base", "demand", "wrong_discount", "custom"])
def test_later_reputation_discount_requires_exact_original_base(run, ticket, fault):
    client, state, bridge, events = run
    row = bridge.screen["merchant_offers"][0]
    row.update(base_cost_a=dict(row["cost_a"], plain_for_feed=fault != "custom"),
               special_price=-2 if fault == "wrong_discount" else -1,
               demand=1 if fault == "demand" else -2)
    row["cost_a"]["count"] -= 1
    if fault == "different_base":
        row["base_cost_a"]["id"] = market.CARROT
    assert trips.attempt(client, state, 8)
    assert ("pending" not in ticket) == (fault == "none")


@pytest.mark.parametrize("fault", ["wrong_world", "no_world", "wrong_xp", "preexisting", "no_evidence",
                                   "uncertain", "new_offer", "invalid_order", "different", "role", "unsafe",
                                   "missing_result", "change_unreturned", "too_many", "negative",
                                   "save_failure", "after_close", "uses", "expired", "bad_order_time"])
def test_never_release_without_exact_durable_evidence(run, ticket, monkeypatch, fault):
    client, state, bridge, events = run
    order = ticket["pending"]
    if fault == "wrong_world":
        ticket["world"] = "other"
    if fault == "no_world":
        del ticket["world"]
    if fault == "wrong_xp":
        bridge.screen["merchant"]["trader_xp"] = 8
    if fault == "preexisting":
        ticket["merchants"]["adult"]["xp"] = 6
    if fault == "no_evidence":
        order.pop("earn_evidence")
    if fault == "uncertain":
        bridge.screen["merchant_offers"].append(offer(market.FLESH, 32, GEM, index=1))
    if fault == "new_offer":
        bridge.screen["merchant_offers"][0]["cost_a"]["count"] -= 1
    if fault == "invalid_order":
        order["quantity"] = True
    if fault == "different":
        bridge.entity["uuid"] = "another"
    if fault == "role":
        bridge.entity["profession"] = "minecraft:farmer"
    if fault == "unsafe":
        bridge.tick = 15000
    if fault == "missing_result":
        bridge.counts[GEM] -= 1
    if fault == "change_unreturned":
        bridge.counts[market.FLESH] = 1
    if fault == "too_many":
        bridge.counts[GEM] += 1
    if fault == "negative":
        order["price"] = -1
    if fault == "save_failure":
        save = state.save_checkpoint
        state.save_checkpoint = lambda counts: save(counts) if "pending" in ticket else None
    if fault == "after_close":
        bridge.refund[GEM] = 1
    if fault == "uses":
        bridge.screen["merchant_offers"][0]["uses"] = 4
    if fault == "expired":
        ticket["merchants"]["adult"]["seen"] -= trips.STALE
        order["at"] -= trips.STALE
    if fault == "bad_order_time":
        order["at"] -= 100
    copy = deepcopy(ticket)
    trips.attempt(client, state, 8)
    assert ticket["pending"] == copy["pending"]
    assert ticket["merchants"] == copy["merchants"]
    assert not any(e.get("reason") == "earned_confirmed" for e in events)
    if fault in ("save_failure", "after_close"):
        assert bridge.calls.count("close_screen") == 1
        assert bridge.before[-1]["pending"] == order


@pytest.mark.parametrize("demand,confirmed", [(-13, True), (-14, False), (None, False)])
def test_pending_sale_after_restock_requires_exact_demand_change(run, ticket, demand, confirmed):
    client, state, bridge, events = run
    ticket["pending"]["earn_evidence"].update(max_uses=12, demand=-5)
    bridge.screen["merchant_offers"][0].update(uses=1, demand=demand)
    assert trips.attempt(client, state, 8)
    assert ("pending" not in ticket) == confirmed
    assert any(e.get("reason") == "earned_confirmed" for e in events) == confirmed
