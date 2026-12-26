"""An unfinished shelter can be inside the storage radius but outside the base."""

import pytest

from baritone_client.automator.phases import end_game
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_pearl_restock import SHORT, trip
from tests.test_pearl_supplies import HOME, kit


@pytest.mark.parametrize("distance", [29, 32, 33])
@pytest.mark.parametrize("daylight", [True, False])
def test_partial_shortage_reaches_restock_without_a_catalog_tour(trip, monkeypatch, distance, daylight):
    site = (distance, 64, 0)
    transport = trip.client.transport
    transport.position = dict(zip("xyz", site))
    transport.tick = 1000 if daylight else 11000
    dispatch = transport.dispatch
    monkeypatch.setattr(transport, "dispatch", lambda *a: {
        **dispatch(*a), "is_dead": False, "game_mode": "survival", "is_pathing": False})
    data = trip.state.custom_data
    data.update(pearl_scout={}, pearl_shelter=dict(center=list(site), complete=False),
                pearl_build_shortage=True)
    monkeypatch.setattr(end_game, "count_item", lambda c, item: 6 if item.endswith("rod") else 0)
    monkeypatch.setattr(end_game, "withdraw_required_from_catalog", lambda *a, **kw: pytest.fail("catalog"))
    handler = end_game.WorldUnlockHandler()
    modes = []

    def readiness(client, state, *, local_only=False):
        from baritone_client.automator import pearl_supplies

        modes.append(local_only)
        if not local_only:
            pearl_supplies.top_up(client, state)
        return False

    monkeypatch.setattr(handler, "_ensure_combat_readiness", readiness)
    if daylight:
        assert not handler._craft_eyes(trip.client, trip.state, None)
        assert trip.visits and SHORT not in data
        assert trip.walks == ([HOME] if distance > 32 else [])
        assert modes == [False]
    else:
        with pytest.raises(PacingHoldRequired, match="clear daylight"):
            handler._craft_eyes(trip.client, trip.state, None)
        assert not trip.visits and not trip.walks and not modes and data[SHORT]
    assert data["pearl_shelter"] == dict(center=list(site), complete=False)
