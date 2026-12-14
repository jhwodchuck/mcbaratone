from unittest.mock import Mock

import pytest

from baritone_client.common import utility_villagers as villagers
from baritone_client.common.villager import VILLAGER_WORKSTATIONS


def job(action="assign"):
    return {"family": "composter", "position": [1, 64, 1], "action": action, "villager_uuid": "u-1"}


def setup_assign(monkeypatch, sequence):
    monkeypatch.setattr(
        villagers.utility_blocks, "inspect_block", lambda *a: {"id": "minecraft:composter"}
    )
    observations = iter(sequence)
    monkeypatch.setattr(villagers, "_villagers", lambda _c: [next(observations)])


def entity(profession="none"):
    return {
        "uuid": "u-1",
        "type": "minecraft:villager",
        "is_baby": False,
        "profession": profession,
        "position": {"x": 1, "y": 64, "z": 1},
        "id": 7,
        "level": 1,
    }


def test_assign_observes_uuid_profession_and_exact_site(monkeypatch):
    setup_assign(monkeypatch, [entity("none"), entity("farmer")])
    result = villagers.run_villager(Mock(), job(), guard=lambda: None)
    assert result["verified"]
    assert result["evidence"]["profession"] == "farmer"
    assert result["evidence"]["poi_ownership_verified"] is False


def test_assign_fails_if_guard_raises(monkeypatch):
    setup_assign(monkeypatch, [entity("none")])

    def guard():
        raise RuntimeError("unsafe")

    with pytest.raises(RuntimeError, match="unsafe"):
        villagers.run_villager(Mock(), job(), guard=guard)


@pytest.mark.parametrize("profession,workstation", VILLAGER_WORKSTATIONS.items())
def test_all_13_professions_map_to_canonical_site_families(profession, workstation):
    family = workstation.removeprefix("minecraft:")
    if profession == "leatherworker":
        family = "cauldron"
    assert villagers._site_ids(family)[0] == profession


def test_assign_places_air_job_site_through_safe_profession_workflow(monkeypatch):
    monkeypatch.setattr(
        villagers.utility_blocks,
        "inspect_block",
        Mock(side_effect=[{"id": "minecraft:air"}, {"id": "minecraft:composter"}]),
    )
    monkeypatch.setattr(
        villagers, "establish_villager_profession", Mock(return_value={"profession_observed": True})
    )
    monkeypatch.setattr(villagers, "select_item", lambda *a, **k: True)
    calls = iter([entity("farmer")])
    monkeypatch.setattr(villagers, "_villagers", lambda _c: [next(calls)])
    result = villagers.run_villager(Mock(), job(), guard=lambda: None)
    assert result["verified"]
    villagers.establish_villager_profession.assert_called_once()


def test_assign_refuses_employed_or_wrong_site(monkeypatch):
    setup_assign(monkeypatch, [entity("librarian")])
    with pytest.raises(RuntimeError, match="already employed"):
        villagers.run_villager(Mock(), job(), guard=lambda: None)
    monkeypatch.setattr(villagers.utility_blocks, "inspect_block", lambda *a: {"id": "minecraft:stone"})
    with pytest.raises(RuntimeError, match="job site"):
        villagers.run_villager(Mock(), job(), guard=lambda: None)


def _trade_client():
    client = Mock()
    state = {"closed": False, "traded": False}

    def dispatch(route, payload):
        if route == "get_entities":
            return {"entities": [entity("farmer")]}
        if route == "entity_interact":
            return {"accepted": True}
        if route == "close_screen":
            state["closed"] = True
            return {"success": True}
        if route == "get_screen":
            return (
                {"sync_id": 0, "cursor_empty": True, "type": "InventoryMenu"}
                if state["closed"]
                else {
                    "sync_id": 8,
                    "cursor_empty": True,
                    "type": "MerchantMenu",
                    "merchant_offers": [
                        {
                            "disabled": False,
                            "result": {"id": "minecraft:bread", "count": 1},
                            "cost_a": {"id": "minecraft:emerald", "count": 1},
                            "cost_b": {"id": "minecraft:air", "count": 0},
                            "uses": 0,
                            "xp": 2,
                            "reward_exp": True,
                        }
                    ],
                }
            )
        if route == "get_inventory":
            return {
                "selected_slot": 0,
                "inventory": [
                    {"slot": 0, "id": "minecraft:air", "count": 0},
                    {"slot": 9, "id": "minecraft:emerald", "count": 5 if not state["traded"] else 4},
                    {"slot": 10, "id": "minecraft:bread", "count": 0 if not state["traded"] else 1},
                ],
            }
        if route == "select_trade":
            state["traded"] = True
            return {
                "sync_id": 8,
                "selected_index": 0,
                "requested_count": 1,
                "completed_count": 1,
                "uses_before": 0,
                "uses_after": 1,
                "selected_offer": {"result": {"id": "minecraft:bread"}},
                "acquired_results": [{"id": "minecraft:bread", "count": 1}],
            }
        return {"status": "error"}

    client.transport.dispatch.side_effect = dispatch
    return client


def test_trade_verifies_offer_uses_payment_and_inventory_gain(monkeypatch):
    monkeypatch.setattr(
        villagers.utility_blocks, "inspect_block", lambda *a: {"id": "minecraft:composter"}
    )
    client = _trade_client()
    request = job("lock") | {
        "offer_index": 0,
        "expected_result_id": "minecraft:bread",
        "expected_payment_ids": ["minecraft:emerald"],
        "payment_caps": {"minecraft:emerald": 1},
    }
    result = villagers.run_villager(client, request, guard=lambda: None)
    assert result["verified"]
    evidence = result["evidence"]
    assert evidence["uses_after"] == evidence["uses_before"] + 1
    assert evidence["payment_consumed"] and evidence["inventory_gain"] == 1
    assert [c.args[0] for c in client.transport.dispatch.call_args_list].count("select_trade") == 1


def test_trade_raises_without_retry_if_completion_unconfirmed(monkeypatch):
    monkeypatch.setattr(
        villagers.utility_blocks, "inspect_block", lambda *a: {"id": "minecraft:composter"}
    )
    client = _trade_client()
    real_dispatch = client.transport.dispatch.side_effect
    client.transport.dispatch.side_effect = lambda route, payload: (
        {"success": False, "completed_count": 0}
        if route == "select_trade"
        else real_dispatch(route, payload)
    )
    request = job("trade") | {
        "offer_index": 0,
        "expected_result_id": "minecraft:bread",
        "expected_payment_ids": ["minecraft:emerald"],
        "payment_caps": {"minecraft:emerald": 1},
    }
    with pytest.raises(RuntimeError, match="do not retry"):
        villagers.run_villager(client, request, guard=lambda: None)
    assert [c.args[0] for c in client.transport.dispatch.call_args_list].count("select_trade") == 1


def test_trade_aggregates_duplicate_payment_items_against_cap(monkeypatch):
    monkeypatch.setattr(
        villagers.utility_blocks, "inspect_block", lambda *a: {"id": "minecraft:composter"}
    )
    client = _trade_client()
    dispatch = client.transport.dispatch.side_effect

    def duplicate_costs(route, payload):
        response = dispatch(route, payload)
        if route == "get_screen":
            response["merchant_offers"][0]["cost_b"] = {"id": "minecraft:emerald", "count": 1}
        return response

    client.transport.dispatch.side_effect = duplicate_costs
    request = job("trade") | {
        "offer_index": 0,
        "expected_result_id": "minecraft:bread",
        "expected_payment_ids": ["minecraft:emerald"],
        "payment_caps": {"minecraft:emerald": 1},
    }
    with pytest.raises(RuntimeError, match="per-item payment cap"):
        villagers.run_villager(client, request, guard=lambda: None)
    assert not any(c.args[0] == "select_trade" for c in client.transport.dispatch.call_args_list)
