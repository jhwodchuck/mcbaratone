"""After a bow kill the bot walks over to useful drops, only while it is quiet."""

from types import SimpleNamespace

import pytest

import baritone_client.common.combat as combat
import baritone_client.common.navigation as navigation
from baritone_client.common import kill_drops

HERE = (0.0, 64.0, 0.0)
SPOT = {"x": 15.0, "y": 64.0, "z": 0.0}


def _item(name, x=15.0, y=64.0, z=0.5):
    return {"type": "minecraft:item", "name": name, "position": {"x": x, "y": y, "z": z}}


def _arrow(owner="minecraft:player", x=10.0, moving=False):
    return {"type": "minecraft:arrow", "owner_type": owner, "position": {"x": x, "y": 64.0, "z": 3.0},
            "velocity": {"x": 0.5 if moving else 0.0, "y": 0.0, "z": 0.0}}


def test_only_wanted_items_and_own_spent_arrows_near_the_kill():
    entities = [
        _item("Arrow"), _item("Bow", z=1.0), _item("String"), _item("Gunpowder"),
        _item("Rotten Flesh"), _item("Bone"),
        _item("Feather", x=15.0 + kill_drops.DROP_RADIUS + 1),     # too far from the kill
        _item("Flint", y=64.0 + kill_drops.MAX_VERTICAL + 1),     # too far below
        _arrow(), _arrow(owner="minecraft:skeleton"), _arrow(moving=True),
        {"type": "minecraft:zombie", "position": {"x": 15, "y": 64, "z": 0}},
    ]
    found = kill_drops.wanted_drops(entities, (15.0, 64.0, 0.0), HERE)
    assert found[0] == (10.0, 64.0, 3.0)  # nearest first: the bot's own arrow
    assert sorted(found[1:]) == [(15.0, 64.0, 0.5)] * 3 + [(15.0, 64.0, 1.0)]


def test_walks_no_further_than_the_reach_and_caps_the_count():
    far = [_item("Arrow", x=kill_drops.MAX_WALK + 2, z=0.0)]
    assert kill_drops.wanted_drops(far, (kill_drops.MAX_WALK + 2, 64.0, 0.0), HERE) == []
    many = [_item("Arrow", z=i * 0.1) for i in range(10)]
    assert len(kill_drops.wanted_drops(many, (15.0, 64.0, 0.0), HERE)) == kill_drops.MAX_ITEMS


@pytest.fixture
def field(monkeypatch):
    world = SimpleNamespace(entities=[_item("Arrow"), _item("String", z=1.5)], walks=[], reach=True)
    monkeypatch.setattr(combat, "get_nearby_entities", lambda *_a, **_k: list(world.entities))

    def goto(_client, x, y, z, **_kwargs):
        world.walks.append((x, y, z))
        return world.reach

    monkeypatch.setattr(navigation, "goto", goto)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda route, _p: (
        {"position": {"x": 0.0, "y": 64.0, "z": 0.0}, "health": 20.0} if route == "get_state" else {})))
    return world, client


def test_collects_each_wanted_drop(field):
    world, client = field
    assert kill_drops.collect_kill_drops(client, SPOT) == 2
    assert world.walks == [(15, 64, 0), (15, 64, 1)]


def test_a_failed_walk_stops_collection(field):
    world, client = field
    world.reach = False
    assert kill_drops.collect_kill_drops(client, SPOT) == 0
    assert len(world.walks) == 1


def test_a_nearby_hostile_postpones_collection(field):
    world, client = field
    world.entities.append({"id": 3, "type": "minecraft:zombie", "distance": 5.0,
                           "position": {"x": 5.0, "y": 64.0, "z": 0.0},
                           "velocity": {"x": 0, "y": 0, "z": 0}})
    assert kill_drops.collect_kill_drops(client, SPOT) == 0
    assert world.walks == []


def test_never_walks_from_inside_another_walks_defence_tick(field):
    world, client = field
    client._navigation_defense_callback_active = True
    assert kill_drops.collect_kill_drops(client, SPOT) == 0
    assert kill_drops.collect_kill_drops(SimpleNamespace(), {}) == 0
    assert world.walks == []
