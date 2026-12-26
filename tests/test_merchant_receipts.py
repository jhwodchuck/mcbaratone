"""A restock can reset the selected counter while the merchant menu is open."""

import pytest

from baritone_client.automator import village_trading as trading
from baritone_client.common import merchant_visit as merchant, pearl_market as market
from tests.test_village_trading import menu, offer, run


def _sales(run, monkeypatch, change):
    client, state, bridge, events = run
    bridge.counts[market.FLESH] = 64
    bridge.counts[market.GEM] = 0
    bridge.entity["level"] = 1
    row = dict(offer(market.FLESH, 32, market.GEM), demand=-7)
    bridge.screen = menu(row, level=1, xp=0)
    dispatch = bridge.dispatch

    def observe(route, params, **kwargs):
        response = dispatch(route, params, **kwargs)
        if route == "get_screen" and bridge.trades == 2 and bridge.opened:
            change(response, response["merchant_offers"][0])
        return response

    monkeypatch.setattr(bridge, "dispatch", observe)
    monkeypatch.setattr(merchant.time, "sleep", lambda _: None)
    assert trading.attempt(client, state, 10)
    assert bridge.trades == 2
    assert bridge.counts[market.FLESH] == 0
    assert any(snapshot.get("pending", {}).get("earn_evidence") == dict(index=0, uses=1, xp=2, max_uses=12, demand=-7)
               for snapshot in bridge.before)
    return events


@pytest.mark.parametrize("remaining", [0, 1])
def test_second_sale_verified_across_restock(run, monkeypatch, remaining):
    def restock(screen, row):
        row.update(uses=remaining, demand=-7 + 2 * (2 - remaining) - 12)

    events = _sales(run, monkeypatch, restock)
    assert events[-1]["trades"] == 2 and not events[-1]["pending"] and events[-1]["emeralds"] == 2
    assert [e["xp"] for e in events if e["event"] == "villager_trade"] == [2, 4]
    assert next(e for e in events if e["event"] == "villager_receipt") == dict(
        event="villager_receipt", status="restocked", xp_before=2, xp_after=4, uses_before=1,
        uses_after=remaining, demand_before=-7, demand_after=-7 + 2 * (2 - remaining) - 12,
    )


def test_lagging_menu_refreshes_without_replaying_second_sale(run, monkeypatch):
    stale = [True]

    def lag(screen, row):
        if stale:
            stale.pop()
            row["uses"] = 1
            screen["merchant"]["trader_xp"] = 2

    events = _sales(run, monkeypatch, lag)
    assert not stale and events[-1]["trades"] == 2 and not events[-1]["pending"]


@pytest.mark.parametrize("fault", [None, "old_sync", "wrong_uses", "wrong_xp", "wrong_demand"])
def test_replaced_active_offer_requires_new_menu_and_server_confirmation(run, monkeypatch, fault):
    bridge = run[2]

    def replace(screen, row):
        row.update(uses=0, demand=-17)
        if bridge.calls.count("entity_interact") == 3:
            if fault != "old_sync":
                screen["sync_id"] = 46
            if fault != "wrong_uses":
                row["uses"] = 1
            if fault == "wrong_xp":
                screen["merchant"]["trader_xp"] = 2
            if fault == "wrong_demand":
                row["demand"] = -16

    events = _sales(run, monkeypatch, replace)
    assert any(e.get("status") == "refresh_required" for e in events)
    assert bridge.calls.count("select_trade") == 2 and bridge.calls.count("inventory_click") == 2
    assert bridge.calls.count("entity_interact") >= 3 and not bridge.opened
    assert events[-1]["pending"] is bool(fault)
    assert events[-1]["trades"] == (1 if fault else 2)


@pytest.mark.parametrize("fault", [
    "different_price", "different_output", "missing_xp", "excess_xp", "wrong_demand",
    "missing_demand", "unchanged_demand", "extra_use", "lost_output",
])
def test_unconfirmed_second_sale_remains_pending(run, monkeypatch, fault):
    def corrupt(screen, row):
        row.update(uses=1, demand=-17)
        if fault == "different_price":
            row["cost_a"]["count"] -= 1
        elif fault == "different_output":
            row["result"]["count"] += 1
        elif fault == "missing_xp":
            screen["merchant"]["trader_xp"] = 2
        elif fault == "excess_xp":
            screen["merchant"]["trader_xp"] = 6
        elif fault == "wrong_demand":
            row["demand"] = -15
        elif fault == "missing_demand":
            del row["demand"]
        elif fault == "unchanged_demand":
            row["demand"] = -7
        elif fault == "extra_use":
            row["uses"] = 3
        elif fault == "lost_output":
            run[2].counts[market.GEM] = 1

    events = _sales(run, monkeypatch, corrupt)
    assert events[-1]["pending"] and events[-1]["trades"] == 1
    assert [e["xp"] for e in events if e["event"] == "villager_trade"] == [2]
