from unittest.mock import Mock
import pytest
from baritone_client.common import villager


@pytest.mark.parametrize("profession,block", villager.VILLAGER_WORKSTATIONS.items())
def test_find_all_workstation_types(profession, block, monkeypatch):
    monkeypatch.setattr(
        villager,
        "_find_blocks",
        lambda *a, **k: [
            {"x": 4, "y": 5, "z": 6, "distance": 3, "block": block},
            {"x": 1, "y": 2, "z": 3, "distance": 1, "block": block},
        ],
    )
    assert villager.find_villager_workstation(Mock(), profession) == (1, 2, 3)


def test_find_rejects_malformed_distance_coordinates_and_id(monkeypatch):
    monkeypatch.setattr(
        villager,
        "_find_blocks",
        lambda *a, **k: [
            {"x": 0, "y": 0, "z": 0, "distance": float("nan"), "block": "minecraft:lectern"},
            {"x": 2, "y": 3, "z": 4, "distance": 2, "block": "minecraft:stone"},
            {"x": "bad", "y": 5, "z": 5, "distance": 0, "block": "minecraft:lectern"},
            {"x": 7, "y": 7, "z": 7, "distance": 1, "block": "minecraft:lectern"},
        ],
    )
    assert villager.find_villager_workstation(Mock(), "librarian") == (7, 7, 7)
    assert villager.find_villager_workstation(Mock(), "nitwit") is None


def test_leatherworker_includes_all_cauldron_variants(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        villager, "_find_blocks", lambda _c, blocks, **k: (seen.setdefault("blocks", blocks), [])[1]
    )
    villager.find_villager_workstation(Mock(), "leatherworker")
    assert set(seen["blocks"]) == {
        "minecraft:cauldron",
        "minecraft:water_cauldron",
        "minecraft:lava_cauldron",
        "minecraft:powder_snow_cauldron",
    }


def _ready_observations(monkeypatch, after):
    before = {
        "uuid": "v-1",
        "profession": "none",
        "is_baby": False,
        "position": {"x": 2, "y": 3, "z": 4},
    }
    after_entity = {
        "uuid": "v-1",
        "profession": after,
        "is_baby": False,
        "position": {"x": 2, "y": 3, "z": 4},
    }
    calls = 0

    def entities(*a, **k):
        nonlocal calls
        calls += 1
        return [before if calls == 1 else after_entity]

    monkeypatch.setattr(villager, "_villagers", entities)


def test_establish_places_once_only_with_readback_and_profession(monkeypatch):
    _ready_observations(monkeypatch, "farmer")
    client = Mock()
    client.transport.dispatch.side_effect = [
        {"id": "minecraft:air", "loaded": True},
        {"position": {"x": 2, "y": 3, "z": 4}},
        {"placed": True, "postcondition_verified": True},
        {"id": "minecraft:composter", "loaded": True},
    ]
    result = villager.establish_villager_profession(
        client, "v-1", "farmer", 2, 3, 4, timeout=0.1, poll_interval=0.01
    )
    assert result["profession_observed"] and result["poi_ownership_verified"] is False
    calls = client.transport.dispatch.call_args_list
    assert calls[2].args == ("place_block", {"x": 2, "y": 3, "z": 4, "block": "minecraft:composter"})
    assert [c.args[0] for c in calls].count("place_block") == 1


@pytest.mark.parametrize(
    "placement",
    [
        {"placed": False, "postcondition_verified": False},
        {"placed": True, "postcondition_verified": False},
        {"status": "error"},
    ],
)
def test_establish_stops_on_uncertain_or_failed_place(monkeypatch, placement):
    _ready_observations(monkeypatch, "farmer")
    client = Mock()
    client.transport.dispatch.side_effect = [
        {"id": "minecraft:air", "loaded": True},
        {"position": {"x": 2, "y": 3, "z": 4}},
        placement,
    ]
    assert villager.establish_villager_profession(client, "v-1", "farmer", 2, 3, 4) is None
    assert [c.args[0] for c in client.transport.dispatch.call_args_list].count("place_block") == 1


@pytest.mark.parametrize(
    "entity",
    [
        {"uuid": "v-1", "is_baby": False, "profession": "none"},
        {"uuid": "v-1", "is_baby": False, "profession": ""},
        {"uuid": "v-1", "is_baby": False, "profession": "farmer", "position": {"x": 2, "y": 3, "z": 4}},
        {"uuid": "v-1", "is_baby": True, "profession": "none", "position": {"x": 2, "y": 3, "z": 4}},
    ],
)
def test_establish_fails_closed_on_malformed_or_ineligible_entity(monkeypatch, entity):
    monkeypatch.setattr(villager, "_villagers", lambda *a, **k: [entity])
    client = Mock()
    assert villager.establish_villager_profession(client, "v-1", "farmer", 2, 3, 4) is None
    client.transport.dispatch.assert_not_called()


def test_establish_requires_proximity_and_free_target(monkeypatch):
    _ready_observations(monkeypatch, "farmer")
    client = Mock()
    client.transport.dispatch.return_value = {"id": "minecraft:stone"}
    assert villager.establish_villager_profession(client, "v-1", "farmer", 2, 3, 4) is None
    assert villager.establish_villager_profession(client, "v-1", "farmer", float("inf"), 3, 4) is None
