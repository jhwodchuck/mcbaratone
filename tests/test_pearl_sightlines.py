"""Prefer open, supported surface approaches without moving to investigate."""

import pytest

from baritone_client.common import pearl_sites as sites
from tests.test_pearl_clearings import ANCHOR, FAR, NEAR, Survey


def _lane(client, feet):
    x, y, z = feet
    client.floors.update((x + i, y - 1, z + step) for step in range(3, 10) for i in (-1, 0, 1))


@pytest.mark.parametrize("obstruction", ["hill", "tree", "overhang", "roof", "drop"])
def test_open_patch_beats_nearby_obstruction_without_another_probe(monkeypatch, obstruction):
    client = Survey(monkeypatch, [NEAR, FAR])
    _lane(client, FAR)
    _lane(client, NEAR)
    x, y, z = NEAR
    if obstruction == "hill":
        client.floors.add((x, y + 1, z - 6))
    elif obstruction == "tree":
        client.trees = {(x, y + 1, z + 11)}
    elif obstruction == "overhang":
        client.floors.add((x + 1, y + 6, z))
    elif obstruction == "roof":
        client.trees = {(x, y + 3, z)}
    elif obstruction == "drop":
        client.floors.remove((x - 1, y - 1, z + 6))
    result = sites.sites(client, ANCHOR, set())
    assert result == [FAR, NEAR]
    assert client.calls.count("find_blocks") == 2
    assert client.calls.count("get_block") == 16


def test_unsupported_ray_is_not_a_preferred_open_lane(monkeypatch):
    client = Survey(monkeypatch, [NEAR, FAR])
    x, y, z = FAR
    client.floors.update((x, y - 1, z + step) for step in range(3, 10))
    assert sites.sites(client, ANCHOR, set()) == [NEAR, FAR]


def test_prefer_level_pad_over_open_high_ledge(monkeypatch):
    high = FAR[0], FAR[1] + 8, FAR[2]
    client = Survey(monkeypatch, [NEAR, high])
    _lane(client, high)
    dispatch = client.dispatch

    def blocks(route, params):
        data = dispatch(route, params)
        if route == "get_block" and params["x"] == high[0] and params["y"] == high[1] - 1:
            data["id"] = "minecraft:grass_block"
        return data

    monkeypatch.setattr(client, "dispatch", blocks)
    assert sites.sites(client, ANCHOR, set()) == [NEAR, high]


def test_lure_distance_beats_preference_but_never_overrides_clearance(monkeypatch):
    client = Survey(monkeypatch, [NEAR, FAR])
    _lane(client, FAR)
    assert sites.sites(client, ANCHOR, set(), target=(23, 75, 0))[0] == NEAR
    client.trees = {(FAR[0], FAR[1] + 2, FAR[2])}
    assert sites.sites(client, ANCHOR, set()) == [NEAR]
