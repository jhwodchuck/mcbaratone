"""Carrots count toward the expedition food reserve by hunger restored."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_recovery, food_opportunity, pack_upkeep
from baritone_client.automator.end_readiness import FleetRole, prepared_food_reserve, readiness_snapshot
from baritone_client.common import food_supply, home_respawn, livestock_food

CARROT = "minecraft:carrot"
BREAD = "minecraft:bread"
HOME = (0, 64, 0)


@pytest.mark.parametrize(
    ("counts", "reserve"),
    [({}, 0), ({CARROT: 54}, 32), ({CARROT: 53}, 31), ({CARROT: 64}, 38),
     ({BREAD: 10, CARROT: 20}, 22), ({BREAD: 32}, 32), ({"minecraft:beef": 64}, 0)],
)
def test_reserve_counts_carrots_at_three_fifths_of_a_bread(counts, reserve):
    assert prepared_food_reserve(lambda item: counts.get(item, 0)) == reserve


def test_end_readiness_accepts_a_carrot_reserve():
    snapshot = readiness_snapshot({CARROT: 54}, role=FleetRole.BALANCED)
    assert snapshot["supplies"]["prepared_food"] == 32
    assert snapshot["combat_loadout"]["prepared_food_32"] is True
    assert "prepared_food_32" not in snapshot["missing"]


def _signals(counts):
    return SimpleNamespace(observed=True, count=lambda item: counts.get(item, 0))


def test_a_carried_carrot_reserve_releases_the_expedition_hold():
    assert food_opportunity.balanced_prepared_food_hold_reason(_signals({CARROT: 54})) == ""
    assert "31/32" in food_opportunity.balanced_prepared_food_hold_reason(_signals({CARROT: 53}))


@pytest.fixture
def home(monkeypatch):
    """Inventory, banked carrots and a recording withdraw at a home anchor."""
    world = SimpleNamespace(pack={}, banked=128, withdrawals=[], cycles=[])
    monkeypatch.setattr(food_opportunity, "get_inventory", lambda _client: dict(world.pack))
    monkeypatch.setattr(armor_recovery, "_home", lambda _state: HOME)
    monkeypatch.setattr(pack_upkeep, "home_stock", lambda _c, _s, _a, item: world.banked if item == CARROT else 0)

    def withdraw(_client, _state, item, wanted, **kwargs):
        world.withdrawals.append((item, wanted, kwargs["origin"]))
        moved = min(world.banked, wanted - world.pack.get(item, 0))
        world.pack[item] = world.pack.get(item, 0) + moved
        world.banked -= moved

    monkeypatch.setattr(home_respawn, "withdraw_from_home_containers", withdraw)

    def livestock(*_a, **_k):
        world.cycles.append("livestock")
        return SimpleNamespace(detail="no herd")

    def farm(*_a, **_k):
        world.cycles.append("farm")
        return SimpleNamespace(success=False, detail="no verified plot")

    monkeypatch.setattr(livestock_food, "run_livestock_food_cycle", livestock)
    monkeypatch.setattr(food_supply, "run_food_cycle", farm)
    return world


def test_food_work_tops_carrots_up_from_home_before_farming(home):
    success, detail, before, after = food_opportunity.run_balanced_food_production(object(), object())

    assert (success, before, after) == (True, 0, 38)
    assert "topped up carrots from home storage (0 -> 38)" in detail
    assert home.withdrawals == [(CARROT, pack_upkeep.CARRY_LIMITS[CARROT], HOME)]
    assert home.cycles == []  # the reserve is met: no farm trip


def test_a_short_top_up_still_runs_the_farm_and_livestock_cycle(home):
    home.banked = 20

    success, _detail, before, after = food_opportunity.run_balanced_food_production(object(), object())

    assert home.pack[CARROT] == 20 and home.cycles == ["livestock", "farm"]
    assert (success, before, after) == (True, 0, 12)


def test_unknown_inventory_after_withdrawal_prevents_another_trip(home, monkeypatch):
    def observe(_client):
        if home.withdrawals:
            raise RuntimeError("inventory unavailable")
        return dict(home.pack)

    monkeypatch.setattr(food_opportunity, "get_inventory", observe)
    success, _, before, after = food_opportunity.run_balanced_food_production(object(), object())
    assert not success and before == after == 0
    assert len(home.withdrawals) == 1 and not home.cycles


def test_no_banked_carrots_means_no_storage_walk(home):
    home.banked = 0

    success, _detail, before, after = food_opportunity.run_balanced_food_production(object(), object())

    assert home.withdrawals == [] and home.cycles == ["livestock", "farm"]
    assert (success, before, after) == (False, 0, 0)


def test_a_full_carrot_carry_is_not_topped_up_again(home):
    home.pack = {CARROT: 64}

    assert food_opportunity._top_up_carrots(object(), object(), dict(home.pack)) is False
    assert home.withdrawals == []


def test_a_met_reserve_offers_no_food_production():
    completed = [SimpleNamespace(name=name) for name in
                 ("SPAWN_BOOTSTRAP", "INITIAL_GATHERING", "BOOT_SEQUENCE", "FOOD_AND_IRON")]
    state = SimpleNamespace(custom_data={})
    carried = food_opportunity.select_balanced_food_production_opportunity(
        _signals({CARROT: 64}), state, completed, True)
    short = food_opportunity.select_balanced_food_production_opportunity(
        _signals({CARROT: 32}), state, completed, True)
    assert carried is None
    assert short is not None and "19/32" in short.reason
