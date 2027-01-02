"""A dry roof can leave a fully equipped hunter short of the next canopy."""

from time import time
from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_upkeep, pearl_armor, pearl_armor_kit, pearl_supplies
from baritone_client.common import enderman_hunt, food_workstation, navigation
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_enderman_hunt_safety import HuntTransport
from tests.test_pearl_supplies import COBBLE, HOME, STONE, kit


SITE = (60, 64, 0)
SHORT = "pearl_build_shortage"


@pytest.fixture
def trip(kit, monkeypatch):
    client, state = kit.client, kit.state
    client.transport = HuntTransport()
    client.transport.position = dict(zip("xyz", SITE))
    scout = dict(dry=2, resting=[dict(center=list(SITE), until=time() + 3600)])
    state.custom_data.update(pearl_scout=scout, pearl_shelter=dict(center=list(SITE), complete=True))
    kit.pack[STONE] = 5  # 28 eligible blocks, plus three unusable stone bricks
    kit.events = []
    kit.walks = []
    kit.arrival = HOME
    hunt = SimpleNamespace(record=lambda action, **kw: kit.events.append(action))
    kit.refuge = lambda: enderman_hunt._refuge(client, state, hunt, time() + 60)

    def walk(c, *goal, route_guard, **kwargs):
        kit.walks.append(goal)
        assert route_guard({"dimension": "minecraft:overworld"})
        assert not route_guard({"dimension": "minecraft:the_nether"})
        if kit.arrival:
            c.transport.position = dict(zip("xyz", kit.arrival))
            return True
        return False

    def position(c, *, require_grounded):
        assert require_grounded
        return tuple(c.transport.position[k] for k in "xyz")

    monkeypatch.setattr(food_workstation, "_fresh_safe_position", position)
    monkeypatch.setattr(pearl_supplies, "_fresh_safe_position", position)
    monkeypatch.setattr(navigation, "recovery_goto", walk)
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda _: [])
    monkeypatch.setattr(pearl_armor_kit, "gaps", lambda _: {})
    monkeypatch.setattr(pearl_armor, "equip_home_spares", lambda *_: kit.events.append("home"))
    monkeypatch.setattr(enderman_hunt.pearl_combat, "targets", lambda _: None)
    return kit


def test_empty_roof_rotation_returns_for_materials_even_in_full_gear(trip):
    assert trip.refuge() == (None, "shelter_materials")
    assert trip.events == ["rotate", "shortage"] and trip.state.custom_data[SHORT] is True
    pearl_supplies.top_up(trip.client, trip.state)
    assert not trip.visits
    assert pearl_armor.prepare_home_armor(trip.client, trip.state)
    assert trip.walks == [HOME] and trip.events[-1] == "home"
    assert trip.state.custom_data[SHORT] is True
    pearl_supplies.top_up(trip.client, trip.state)
    assert trip.visits and pearl_supplies._total(trip.pack) >= 29
    assert trip.refuge() == (None, "scan_unavailable")
    assert SHORT not in trip.state.custom_data


@pytest.mark.parametrize("weather", [dict(world_time=10500), dict(world_time=16000),
                                     dict(is_raining=True), dict(is_thundering=True), dict(is_raining=None)])
def test_remote_restock_waits_for_verified_clear_daylight(trip, monkeypatch, weather):
    assert trip.refuge() == (None, "shelter_materials")
    dispatch = trip.client.transport.dispatch
    monkeypatch.setattr(trip.client.transport, "dispatch", lambda *a: {**dispatch(*a), **weather})
    with pytest.raises(PacingHoldRequired, match="clear daylight"):
        pearl_armor.prepare_home_armor(trip.client, trip.state)
    assert not trip.walks and trip.state.custom_data[SHORT] is True


@pytest.mark.parametrize("site", [(20, 53, 0), (40, 64, 0)])
def test_short_walk_home_does_not_wait_outside_for_dawn(trip, site):
    """Live: seven holds in a hollow 26 blocks from the door ended beside a creeper."""
    trip.client.transport.position = dict(zip("xyz", site))
    trip.client.transport.tick = 16000
    trip.state.custom_data[SHORT] = True
    assert pearl_armor.prepare_home_armor(trip.client, trip.state)
    assert trip.walks == [HOME] and trip.events == ["home"]


@pytest.mark.parametrize("arrival", [None, SITE])
def test_failed_or_unverified_home_arrival_keeps_shortage(trip, arrival):
    assert trip.refuge() == (None, "shelter_materials")
    trip.arrival = arrival
    assert not pearl_armor.prepare_home_armor(trip.client, trip.state)
    assert trip.walks == [HOME] and "home" not in trip.events
    assert trip.state.custom_data[SHORT] is True


def test_explicit_shortage_overrides_saved_complete_roof_at_home(kit):
    kit.state.custom_data.update(pearl_shelter=dict(center=list(SITE), complete=True),
                                 pearl_build_shortage=True)
    pearl_supplies.top_up(kit.client, kit.state)
    assert kit.visits and pearl_supplies._total(kit.pack) >= 29


def test_exactly_one_canopy_does_not_request_more(trip):
    trip.pack[COBBLE] += 1
    assert trip.refuge() == (None, "scan_unavailable")
    assert pearl_armor.prepare_home_armor(trip.client, trip.state)
    assert SHORT not in trip.state.custom_data and not trip.walks


@pytest.mark.parametrize("verified", [True, False])
def test_reusing_a_roof_clears_shortage_only_after_verification(trip, monkeypatch, verified):
    trip.state.custom_data.update(pearl_build_shortage=True, pearl_scout={"dry": 0})
    monkeypatch.setattr(enderman_hunt, "_travel", lambda *_: "arrived")
    monkeypatch.setattr(enderman_hunt, "_enderman_safety_tick", lambda _: True)
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", lambda *_: SITE if verified else None)
    assert trip.refuge() == ((SITE, "ready") if verified else (None, "shelter_deferred"))
    assert (SHORT in trip.state.custom_data) is not verified
