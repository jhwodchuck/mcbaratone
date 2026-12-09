"""Arrows resting in a block are spent; the mob that shot them is the threat.

Live A1 2026-12-08 12:15-12:18 CST: arrows lying 0.3-2 m from the player at
velocity (0, 0, 0) outranked two skeletons 7-15 m away, so defense evaded and
relocated from dead arrows for 30-40 s per try while the skeletons drained
health 20 -> 0.4.
"""

from types import SimpleNamespace

import pytest

from baritone_client.common import combat
from baritone_client.common.defense import assess_threats
from baritone_client.common.projectile_rest import at_rest

PLAYER_ID = 7
STILL = {"x": 0.0, "y": 0.0, "z": 0.0}


def _player(**extra):
    value = {
        "entity_id": PLAYER_ID,
        "health": 11.4,
        "armor_count": 4,
        "block_position": {"x": -141, "y": 86, "z": -47},
    }
    value.update(extra)
    return value


def _arrow(entity_id, distance, x, y, z, velocity=STILL, kind="arrow"):
    return {
        "id": entity_id,
        "type": f"minecraft:{kind}",
        "distance": distance,
        "position": {"x": x, "y": y, "z": z},
        "velocity": dict(velocity) if isinstance(velocity, dict) else velocity,
    }


def _skeleton(entity_id, distance, x, z):
    return {
        "id": entity_id,
        "type": "minecraft:skeleton",
        "distance": distance,
        "position": {"x": x, "y": 86.0, "z": z},
        "velocity": {"x": 0.03, "y": -0.0784, "z": 0.0},
        "is_living": True,
        "health": 20.0,
        "is_aggressive": True,
        "can_see_player": True,
        "target_id": PLAYER_ID,
    }


def _live_12_17_02():
    """The decision snapshot that chose a resting arrow over two skeletons."""
    return [
        _arrow(7398112, 1.11, -139.95, 86.53, -45.67),
        _arrow(7398113, 1.5, -140.2, 86.05, -45.6),
        _arrow(7398114, 1.9, -139.4, 86.05, -45.9),
        _arrow(7398115, 1.8, -141.9, 86.05, -45.4),
        _skeleton(7398001, 7.7, -148.4, -46.3),
        _skeleton(7398002, 7.3, -133.4, -46.3),
    ]


def test_live_resting_arrows_no_longer_outrank_the_skeletons():
    threats = assess_threats(_live_12_17_02(), _player())

    assert [threat.entity_type for threat in threats] == ["skeleton", "skeleton"]
    assert threats[0].entity["id"] == 7398002


def test_resting_arrow_is_spent_even_when_the_player_walks_toward_it():
    arrow = _arrow(1, 3.0, -138.0, 86.0, -47.0)
    walking = _player(velocity={"x": 0.2, "y": 0.0, "z": 0.0})

    assert assess_threats([arrow], walking) == []


def test_moving_arrow_at_contact_range_stays_urgent():
    # The live 12:15:23 sample: an arrow still falling 1.1 m from the player.
    falling = _arrow(2, 1.13, -140.08, 88.11, -48.83, {"x": 0.06, "y": -0.345, "z": 0.076})
    incoming = _arrow(3, 6.0, -135.0, 86.0, -47.0, {"x": -1.6, "y": 0.0, "z": 0.0})

    threats = assess_threats([falling, incoming], _player())

    assert sorted(threat.entity["id"] for threat in threats) == [2, 3]


@pytest.mark.parametrize(
    "velocity",
    [
        None,
        {},
        {"x": 0.0, "y": 0.0},
        {"x": None, "y": 0.0, "z": 0.0},
        {"x": "0", "y": 0.0, "z": 0.0},
        {"x": False, "y": False, "z": False},
        {"x": float("nan"), "y": 0.0, "z": 0.0},
    ],
)
def test_unknown_velocity_is_not_rest(velocity):
    arrow = _arrow(4, 1.0, -140.0, 86.0, -47.0, velocity)

    assert not at_rest("minecraft:arrow", arrow)
    assert [threat.entity["id"] for threat in assess_threats([arrow], _player())] == [4]


@pytest.mark.parametrize("kind", ["arrow", "spectral_arrow", "trident"])
def test_sticking_projectiles_rest(kind):
    assert assess_threats([_arrow(5, 1.0, -140.0, 86.0, -47.0, kind=kind)], _player()) == []


@pytest.mark.parametrize(
    "kind", ["fireball", "small_fireball", "wither_skull", "shulker_bullet", "wind_charge"]
)
def test_projectiles_that_never_stick_stay_threats_at_zero_velocity(kind):
    projectile = _arrow(6, 1.0, -140.0, 86.0, -47.0, kind=kind)

    assert not at_rest(projectile["type"], projectile)
    assert [threat.entity["id"] for threat in assess_threats([projectile], _player())] == [6]


@pytest.mark.parametrize(
    "velocity,resting",
    [
        ({"x": 0.005, "y": 0.0, "z": 0.005}, True),
        ({"x": 0, "y": 0, "z": 0}, True),
        ({"x": 0.02, "y": 0.0, "z": 0.0}, False),
        ({"x": 0.0, "y": -0.05, "z": 0.0}, False),
    ],
)
def test_rest_means_essentially_motionless(velocity, resting):
    assert at_rest("arrow", {"velocity": velocity}) is resting


def test_failed_escape_flees_the_skeleton_not_a_resting_arrow(monkeypatch):
    fled = []
    relocated = []
    client = SimpleNamespace(
        transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}),
        _last_escape_failure_reason=None,
    )
    monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *_a: False)
    monkeypatch.setattr(
        combat, "run_away", lambda _client, threat: fled.append(threat["id"]) or True
    )
    monkeypatch.setattr(
        combat,
        "_relocate_away_from",
        lambda _client, threat: relocated.append(threat["id"]) or False,
    )

    assert combat.defend_or_flee(
        client,
        observed_snapshot={"player": _player(), "entities": _live_12_17_02()},
    )
    assert fled == [7398002]
    assert relocated == []
