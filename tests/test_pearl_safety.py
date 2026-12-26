"""Only approach a build we can supply. Do not wait in the open on refusal."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from baritone_client.automator import pearl_supplies, village_trading
from baritone_client.common import container_reads, enderman_hunt as hunt, pearl_shelter
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_pearl_restock import SHORT, SITE, trip
from tests.test_pearl_supplies import COBBLE, HOME, STONE, kit


@pytest.mark.parametrize("held", [23, 29, 37])
def test_verified_home_stock_releases_trading_hall_gate(kit, held):
    kit.pack[COBBLE] = held
    kit.state.custom_data[SHORT] = True
    assert not village_trading._can_build(kit.client, kit.state, {})
    pearl_supplies.top_up(kit.client, kit.state)
    assert pearl_supplies._total(kit.pack) >= pearl_supplies.BUILD
    assert village_trading._can_build(kit.client, kit.state, {})


@pytest.mark.parametrize("fault", ["none", "cursor", "pack_changed", "unknown"])
def test_second_source_only_on_proven_refused_approach(kit, monkeypatch, fault):
    kit.state.custom_data[SHORT] = True
    original = pearl_supplies.withdraw_bounded_items
    calls = []
    kit.client.transport = SimpleNamespace(dispatch=lambda *_: dict(sync_id=0, cursor_empty=fault != "cursor"))

    def take(client, pos, items, **kwargs):
        calls.append(pos)
        if len(calls) > 1:
            return original(client, pos, items, **kwargs)
        if fault != "unknown":
            container_reads._access_attempt.get().append((pos, "approach_refused"))
        if fault == "pack_changed":
            kit.pack[COBBLE] -= 1
        return -1

    monkeypatch.setattr(pearl_supplies, "withdraw_bounded_items", take)
    pearl_supplies.top_up(kit.client, kit.state)
    if fault == "none":
        assert len(set(calls)) == 2 and kit.pack[STONE] == 10
        assert SHORT not in kit.state.custom_data
    else:
        assert len(calls) == 1 and kit.state.custom_data[SHORT] is True


def test_unfinished_remote_shelter_requires_supplies_before_walking(trip, monkeypatch):
    trip.client.transport.position = dict(zip("xyz", HOME))
    trip.state.custom_data.update(pearl_scout={}, pearl_shelter=dict(center=list(SITE), complete=False))
    monkeypatch.setattr(hunt, "_travel", lambda *_: pytest.fail("unsupplied departure"))
    assert trip.refuge() == (None, "shelter_materials")
    assert trip.state.custom_data[SHORT] is True


def test_local_build_prices_remaining_roof_and_preserves_plan(trip, monkeypatch):
    trip.state.custom_data.update(pearl_scout={}, pearl_shelter=dict(center=list(SITE), complete=False))
    monkeypatch.setattr(hunt, "_enderman_safety_tick", lambda _: True)
    monkeypatch.setattr(pearl_shelter, "_here", lambda _: SITE)

    def prepare(client, state, center):
        client._pearl_build_stop = "insufficient_blocks"

    monkeypatch.setattr(pearl_shelter, "prepare", prepare)
    assert trip.refuge() == (None, "shelter_materials")
    assert trip.state.custom_data[SHORT] is True
    assert pearl_shelter.saved_center(trip.state) == SITE
    assert trip.events == ["shortage"]


@pytest.mark.parametrize("fault", ["none", "dusk", "threat", "covered", "false_arrival", "travel_interrupted"])
def test_rejected_canopy_returns_without_exposed_wait(trip, monkeypatch, fault):
    trip.state.custom_data.update(pearl_scout={})
    trip.pack[COBBLE] = 2
    if fault == "false_arrival":
        trip.arrival = SITE
    outcomes = []

    def prepare(client, state, center):
        client._pearl_build_stop = "no_clear_site"

    monkeypatch.setattr(hunt, "count_item", lambda *_: 0)
    monkeypatch.setattr(hunt, "_enderman_safety_tick", lambda _: True)
    monkeypatch.setattr(pearl_shelter, "movement_guard", lambda _: nullcontext())
    monkeypatch.setattr(pearl_shelter, "covered", lambda *_: fault == "covered")
    monkeypatch.setattr(pearl_shelter, "_safety_failure", lambda *a, **kw: "danger" if fault == "threat" else None)
    monkeypatch.setattr(pearl_shelter, "prepare", prepare)
    monkeypatch.setattr(hunt.Hunt, "record", lambda self, action, **kw: outcomes.append((action, kw)))
    if fault == "travel_interrupted":
        monkeypatch.setattr(hunt, "_travel", lambda *_: "unsafe")
    if fault == "dusk":
        trip.client.transport.tick = 11000
        with pytest.raises(PacingHoldRequired):
            hunt.hunt_endermen(trip.client, state=trip.state)
    else:
        assert hunt.hunt_endermen(trip.client, state=trip.state) == 0
    if fault in ("none", "dusk", "false_arrival"):
        assert trip.walks == [HOME]
        assert outcomes[-1][0] == "return_home"
        assert outcomes[-1][1]["success"] is (fault != "false_arrival")
    else:
        assert not trip.walks
