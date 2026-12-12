"""Repeated water hazards constrain optional farm work, never escape routes."""

from types import SimpleNamespace

import pytest

from baritone_client.automator.common.crop_opportunity import run_crop_opportunity
from baritone_client.common import combat, farm_site_travel as travel, farming, navigation
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from baritone_client.common.water_hazards import bind_drowning_hazards, record_drowning


def _setup(monkeypatch, *positions):
    state = SimpleNamespace(custom_data={})
    record_drowning(state, (40, 50, 0))
    record_drowning(state, (41, 50, 0))
    calls = []
    readings = iter(positions)

    def dispatch(route, payload, **kwargs):
        calls.append(route)
        if route == "get_state":
            x = next(readings)
            return {"health": 20, "food_level": 20, "air_supply": 300,
                    "block_position": {"x": x, "y": 70, "z": 0}, "is_pathing": False}
        return {}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    bind_drowning_hazards(client, state)
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)
    monkeypatch.setattr(navigation, "run_navigation_defense", lambda *_: False)
    monkeypatch.setattr(navigation.time, "sleep", lambda _: None)
    return state, client, calls


def test_repeated_trap_excludes_steep_farm_sites_and_harvest_before_dispatch(monkeypatch):
    state, client, calls = _setup(monkeypatch)
    target = (43, 70, 1)
    assert travel.farm_site_fenced(state, target)
    assert not travel.approach_candidate(client, target)
    assert not farming.harvest_wheat_farm(client, *target)
    result = run_crop_opportunity(client, SimpleNamespace(location=target), 10, state=state)
    assert not result[0]
    assert state.custom_data["crop_site_cooldowns"]["43,70,1"] > 0
    assert not calls


def test_single_or_malformed_death_does_not_create_a_permanent_farm_exclusion(monkeypatch):
    state, client, _ = _setup(monkeypatch, 39)
    state.custom_data["drowning_hazards"] = [
        {"x": 40, "y": 50, "z": 0, "deaths": 1},
        {"x": 40, "y": 50, "z": 0, "deaths": "many"},
        {"x": 40, "y": float("nan"), "z": 0, "deaths": 3},
    ]
    bind_drowning_hazards(client, state)
    assert not travel.farm_site_fenced(state, (40, 70, 0))
    assert travel.approach_candidate(client, (40, 70, 0))


@pytest.mark.parametrize("horizontal", [True, False])
def test_crossing_fence_stops_once_even_for_safe_destination(monkeypatch, horizontal):
    _, client, calls = _setup(monkeypatch, *([0] if horizontal else []), 0, 24, 24)
    if horizontal:
        assert not travel.approach_candidate(client, (80, 70, 0))
    else:
        assert not farming.goto(client, 80, 70, 0)
    assert calls.count("chat" if horizontal else "goto") == 1
    assert calls.count("cancel") == 1
    assert client._last_navigation_outcome == "route_guard_abort"
    assert client._last_navigation_evidence["cancel_status"] == "stopped"


def test_late_wet_poll_surfaces_and_aborts_without_replaying_movement(monkeypatch):
    _, client, calls = _setup(monkeypatch, 0, 34, 34)
    monkeypatch.setattr(combat, "_player_is_in_water", lambda *_: True)
    monkeypatch.setattr(combat, "_surface_after_aquatic_hunt",
                        lambda _c, timeout: calls.append("surface"))
    assert not farming.goto(client, 80, 70, 0)
    assert calls.index("surface") < calls.index("cancel")
    assert calls.count("goto") == 1


def test_escape_from_inside_and_non_farm_recovery_remain_available(monkeypatch):
    _, client, _ = _setup(monkeypatch, 40, 50, 60, 60, 60, 40, 40)
    assert farming.goto(client, 60, 70, 0)
    assert navigation.recovery_goto(client, 40, 70, 0)


def test_native_farming_stops_on_observed_drift_into_fence(monkeypatch):
    _, client, _ = _setup(monkeypatch, 10, 26)
    assert farming.farm_surface_safe(client)
    assert not farming.farm_surface_safe(client)


def test_unknown_position_does_not_claim_candidate_arrival():
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: {}))
    assert not travel.approach_candidate(client, (8, 70, 8))


@pytest.mark.parametrize("signal", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_siting_does_not_suppress_survival_signals(monkeypatch, signal):
    _, client, _ = _setup(monkeypatch, 0)

    def interrupt(*args, **kwargs):
        raise signal()

    monkeypatch.setattr(navigation, "goto_xz", interrupt)
    with pytest.raises(signal):
        travel.approach_candidate(client, (80, 70, 0))
