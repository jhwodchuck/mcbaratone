"""Prepared-food work converts carried ingredients before gathering more."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import food_opportunity
from baritone_client.automator.adaptive_scheduler import AdaptiveScheduler
from baritone_client.automator.local_opportunity import LocalOpportunity, OpportunityKind
from baritone_client.automator.work_retry import retry_cooldown
from baritone_client.common import food_supply, livestock_food
from baritone_client.common.tasks import PlayerDeathDetected


def _no_departure(*_args, **_kwargs):
    pytest.fail("carried grain must be prepared before gathering more food")


def test_incidental_harvest_cannot_mask_stalled_reserve(monkeypatch):
    state = SimpleNamespace(custom_data={"food_worker": {"other_edible_crops_harvested": 0}})
    scheduler = AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), state)
    job = LocalOpportunity(OpportunityKind.FOOD_PRODUCTION, 215, "reserve", assigned_role="balanced")
    inventory = {}
    calls = []
    monkeypatch.setattr(food_opportunity, "get_inventory", lambda _: dict(inventory))
    monkeypatch.setattr(livestock_food, "run_livestock_food_cycle",
                        lambda *_a, **_k: SimpleNamespace(detail="no meat"))

    def cycle(_client, _state, **options):
        calls.append(options)
        worker = state.custom_data["food_worker"]
        worker["other_edible_crops_harvested"] += 12
        worker["crops_replanted"] = len(calls)
        if len(calls) == 3:
            inventory[food_supply.BREAD] = 2
        return SimpleNamespace(success=True, detail="harvested")

    monkeypatch.setattr(food_supply, "run_food_cycle", cycle)
    for _ in range(2):
        assert not scheduler.run_local_opportunity(job).success
    assert calls == [{"personal_food_reserve": 32, "reserve_mode": True}] * 2
    ledger = state.custom_data["productive_work"]
    assert ledger["no_progress_streak"] == 2
    assert retry_cooldown(state, "food_production", 60) == 120
    assert scheduler.run_local_opportunity(job).success
    assert ledger["last_delta"] == {"adaptive_scheduler.food_production.verified_delta_total": 2}
    assert retry_cooldown(state, "food_production", 60) == 60


@pytest.mark.parametrize("initial,cooked", [(32, 0), (31, 1)])
def test_met_reserve_stops_before_farm_travel(monkeypatch, initial, cooked):
    inventory = {food_supply.BREAD: initial}
    monkeypatch.setattr(food_opportunity, "get_inventory", lambda _: dict(inventory))
    monkeypatch.setattr(food_supply, "run_food_cycle", _no_departure)

    def cook(*_args, **_kwargs):
        assert cooked
        inventory["minecraft:cooked_beef"] = cooked
        return SimpleNamespace(detail="cooked food")

    monkeypatch.setattr(livestock_food, "run_livestock_food_cycle", cook)
    success, _, before, after = food_opportunity.run_balanced_food_production(object(), object())
    assert (success, before, after) == (bool(cooked), initial, 32)


@pytest.mark.parametrize("bread_delta", [0, 3])
def test_balanced_carried_grain_uses_only_verified_prepared_delta(monkeypatch, bread_delta):
    counts = {food_supply.WHEAT: 12, food_supply.BREAD: 1}
    monkeypatch.setattr(food_opportunity, "get_inventory", lambda _client: dict(counts))
    monkeypatch.setattr(livestock_food, "run_livestock_food_cycle", _no_departure)

    def production(_client, _state, **kwargs):
        assert kwargs == {"personal_food_reserve": 32, "carried_wheat_only": True}
        counts[food_supply.BREAD] += bread_delta
        return SimpleNamespace(success=True, detail="bounded preparation")

    monkeypatch.setattr(food_supply, "run_food_cycle", production)
    result = food_opportunity.run_balanced_food_production(object(), object())
    assert result == (bool(bread_delta), "bounded preparation", 1, 1 + bread_delta)


@pytest.mark.parametrize("failure_at", [1, 2])
def test_balanced_unknown_inventory_fails_closed(monkeypatch, failure_at):
    reads = []
    cycles = []

    def inventory(_client):
        reads.append(True)
        if len(reads) == failure_at:
            raise RuntimeError("inventory unavailable")
        return {food_supply.WHEAT: 9, food_supply.BREAD: 2}

    monkeypatch.setattr(food_opportunity, "get_inventory", inventory)
    monkeypatch.setattr(livestock_food, "run_livestock_food_cycle", _no_departure)
    monkeypatch.setattr(
        food_supply, "run_food_cycle",
        lambda *_args, **_kwargs: cycles.append(True) or SimpleNamespace(success=True, detail="accepted"),
    )
    success, detail, before, after = food_opportunity.run_balanced_food_production(object(), object())
    assert not success and before == after
    assert cycles == ([] if failure_at == 1 else [True])
    assert "inventory unavailable" in detail or "could not verify" in detail


def test_balanced_inventory_loss_inside_craft_is_not_production(monkeypatch):
    monkeypatch.setattr(food_opportunity, "get_inventory", lambda _client: {food_supply.WHEAT: 9})
    monkeypatch.setattr(livestock_food, "run_livestock_food_cycle", _no_departure)

    def lost_inventory(*_args, **_kwargs):
        raise RuntimeError("current inventory unavailable")

    monkeypatch.setattr(food_supply, "run_food_cycle", lost_inventory)
    result = food_opportunity.run_balanced_food_production(object(), object())
    assert result[0] is False and result[2:] == (0, 0)


def test_balanced_death_still_yields_to_survival_recovery(monkeypatch):
    def died(_client):
        raise PlayerDeathDetected("death during observation")

    monkeypatch.setattr(food_opportunity, "get_inventory", died)
    with pytest.raises(PlayerDeathDetected):
        food_opportunity.run_balanced_food_production(object(), object())


@pytest.mark.parametrize(
    "capacity,expected",
    [(0, 0), (2, 2), (64, 64), (768, 64)],
)
def test_bread_batch_respects_output_space_and_cycle_bound(monkeypatch, capacity, expected):
    counts = {food_supply.WHEAT: 300, food_supply.BREAD: 0}
    monkeypatch.setattr(food_supply, "get_inventory", lambda _client: dict(counts))
    monkeypatch.setattr(food_supply, "_bread_output_capacity", lambda _client: capacity)
    monkeypatch.setattr(food_supply, "resolve_storage_location", lambda *_a, **_k: None)
    attempted = []

    def craft_home(_client, _state, _anchor, amount, **_kwargs):
        attempted.append(amount)
        counts[food_supply.BREAD] += amount
        counts[food_supply.WHEAT] -= 3 * amount
        return True

    monkeypatch.setattr(food_supply, "craft_bread_at_saved_home", craft_home)
    assert food_supply._prepare_bread(object(), SimpleNamespace(custom_data={}), 32, 8) == (expected, 0)
    assert attempted == ([expected] if expected else [])


def test_failed_carried_craft_does_not_harvest_more_ingredients(monkeypatch):
    counts = {food_supply.WHEAT: 12}
    monkeypatch.setattr(food_supply, "get_inventory", lambda _client: dict(counts))
    monkeypatch.setattr(food_supply, "_bread_output_capacity", lambda _client: 64)
    monkeypatch.setattr(food_supply, "_survival_ready", lambda _client: True)
    monkeypatch.setattr(food_supply, "eat_until_hunger", lambda *_a, **_k: True)
    monkeypatch.setattr(food_supply, "craft_bread_at_saved_home", lambda *_a, **_k: True)
    monkeypatch.setattr(food_supply, "resolve_storage_location", lambda *_a, **_k: None)
    monkeypatch.setattr(food_supply, "prepare_house_door_for_departure", _no_departure)
    state = SimpleNamespace(custom_data={"base_location": [0, 70, 0]})
    result = food_supply.run_food_cycle(object(), state, carried_wheat_only=True)
    assert not result.success and result.bread_crafted == 0
    assert "no verified bread" in result.detail
    assert counts == {food_supply.WHEAT: 12}


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"success": False, "inventory": []},
        {
            "inventory": [
                {"slot": slot, "id": "minecraft:stone", "count": 64}
                for slot in range(36)
            ],
            "offhand": [{"slot": 0, "id": food_supply.BREAD, "count": 1}],
        },
    ],
)
def test_unknown_or_offhand_capacity_cannot_admit_a_bread_craft(monkeypatch, payload):
    # The aggregated food total can include offhand bread; only compatible
    # partial stacks in the carried inventory provide output space.
    counts = {food_supply.WHEAT: 6, food_supply.BREAD: 1}
    monkeypatch.setattr(food_supply, "get_inventory", lambda _client: dict(counts))
    monkeypatch.setattr(food_supply, "craft_bread_at_saved_home", _no_departure)
    monkeypatch.setattr(food_supply, "resolve_storage_location", lambda *_a, **_k: None)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a: payload))
    result = food_supply._prepare_bread(client, SimpleNamespace(custom_data={}), 32, 8)
    assert result == (0, 0)


@pytest.mark.parametrize("free", [0, 1, 2, None])
def test_stalled_grain_alternates_only_with_verified_room(monkeypatch, free):
    calls = []
    counts = {food_supply.WHEAT: 3}
    state = SimpleNamespace(custom_data={})
    slots = [dict(slot=n, id="minecraft:wheat" if n == 0 else "minecraft:dirt", count=3)
             for n in range(36)]
    for n in range(free or 0):
        slots[35-n].update(id="minecraft:air", count=0)
    raw = dict(inventory=slots, snapshot_valid=free is not None)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: raw))
    monkeypatch.setattr(food_opportunity, "get_inventory", lambda _: dict(counts))
    monkeypatch.setattr(food_opportunity, "_top_up_carrots", lambda *_: False)
    result = SimpleNamespace(detail="carried wheat produced no verified bread", success=False)
    monkeypatch.setattr(livestock_food, "run_livestock_food_cycle", lambda *args, **kw: result)

    def cycle(*args, **kw):
        calls.append(kw.get("reserve_mode", False))
        return result

    monkeypatch.setattr(food_supply, "run_food_cycle", cycle)
    for _ in range(3):
        assert not food_opportunity.run_balanced_food_production(client, state)[0]
    assert calls == [False, free == 2, False]
