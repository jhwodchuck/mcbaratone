"""A previously empty pair must not monopolize the next scouting window."""
from collections import Counter
from types import SimpleNamespace

import pytest

from baritone_client.common import enderman_hunt, pearl_rotation as rotation, pearl_sites
from tests.test_pearl_sites import World, ANCHOR

A = (5, 70, 5)
B = (41, 70, 8)


def hunt():
    return SimpleNamespace(counts=Counter(), record=lambda *a, **kw: None)


def test_rotate_past_two_empty_roofs_and_reconsider_later(monkeypatch):
    monkeypatch.setattr(rotation.time, "time", lambda: 1000)
    scout = {"dry": 2, "alternate": list(B), "alternate_complete": True}
    state = SimpleNamespace(custom_data={"pearl_shelter": dict(center=list(A), complete=True)})
    for point in (B, B, A, A):
        rotation.note_watch(scout, point, "dawn", hunt(), False)
    assert rotation.rested_sites(scout) == [B, A]
    assert enderman_hunt._resume(state, scout, A, hunt()) is None
    assert enderman_hunt._resume(state, scout, A, hunt()) is None
    assert "pearl_shelter" not in state.custom_data
    monkeypatch.setattr(rotation.time, "time", lambda: 8201)
    assert not rotation.rested_sites(scout)


@pytest.mark.parametrize("reason", ["timeout", "weather", "scan_unavailable", "safety_stop"])
def test_uncertain_or_interrupted_hunts_are_not_empty_windows(reason):
    scout = {"dry": 2}
    rotation.note_watch(scout, A, reason, hunt(), False)
    assert scout == {"dry": 2}


def test_sighting_and_pickup():
    scout = {"dry": 2}
    log = hunt()
    log.counts["encounter"] = 1
    rotation.note_watch(scout, A, "dawn", log, False)
    assert "empty_watches" not in scout
    rotation.note_watch(scout, B, "dawn", hunt(), False)
    assert not rotation.rested_sites(scout)
    rotation.note_watch(scout, B, "dawn", hunt(), False)
    assert rotation.rested_sites(scout) == [B]
    rotation.note_watch(scout, A, "safety_stop", log, True)
    assert not rotation.rested_sites(scout) and scout["empty_watches"] == 0


def test_loaded_plains_hint_is_surveyed_not_used_as_a_walk_order(monkeypatch):
    client = World()
    client._protected_home_anchor = ANCHOR
    scout = {"dry": 2}
    rotation.note_watch(scout, ANCHOR, "dawn", hunt(), False)
    rotation.note_watch(scout, ANCHOR, "dawn", hunt(), False)
    client._automation_state = SimpleNamespace(custom_data={"pearl_scout": scout})
    point = (ANCHOR[0] + 80, ANCHOR[1] - 1, ANCHOR[2])
    original = client.dispatch
    scans = []

    def dispatch(route, params):
        if route == "scan_biomes":
            return {"biomes": [{"id": "minecraft:plains", "position": dict(zip("xyz", point))}]}
        if route == "find_blocks":
            scans.append(tuple(params["center"].values()))
            return dict(center=params["center"], complete=True, dimension=pearl_sites.OVERWORLD, found=[])
        return original(route, params)

    monkeypatch.setattr(client, "dispatch", dispatch)
    assert pearl_sites.sites(client, ANCHOR, set()) == []
    assert scans[0] == point and len(scans) == pearl_sites.MAX_SCANS


def test_bad_biome_observation_is_optional():
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: {"complete": False}))
    assert rotation.clearings(client, A, A, [B]) == []
