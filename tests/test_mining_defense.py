"""A background defense tick must not abandon a dig for a distant hidden zombie."""

from types import SimpleNamespace

import pytest

from baritone_client.common import combat, tunnel_work


@pytest.fixture
def case(monkeypatch):
    calls = []
    mob = dict(type="minecraft:zombie", id=7, distance=9, can_see_player=False,
               is_aggressive=False, position=dict(x=9, y=32, z=0), velocity=dict(x=0, y=0, z=0))
    player = dict(entity_id=1, health=20, armor_count=4, is_dead=False, on_fire=False,
                  eyes_in_water=False, dimension="minecraft:overworld", is_on_ground=True,
                  position=dict(x=0, y=32, z=0), velocity=dict(x=0.2, y=0, z=0))
    frame = dict(snapshot_version=1, tick=42, count=1, skipped_count=0, radius=16,
                 entities=[mob], player=player)
    inventory = [dict(slot=0, count=1, id="minecraft:iron_pickaxe", max_damage=250, damage=5)]

    def dispatch(route, payload):
        assert route == "get_inventory"
        return dict(inventory=inventory, snapshot_valid=True)

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *_: frame)
    monkeypatch.setattr(combat, "_stop_for_defense", lambda *_: calls.append("stop"))
    monkeypatch.setattr(combat, "equip_best_weapon", lambda *_: calls.append("equip") or bool(inventory))
    monkeypatch.setattr(combat, "_fight_defensive_target", lambda *a, **kw: calls.append("fight") or True)
    monkeypatch.setattr(combat, "run_away", lambda *_: calls.append("evade") or True)
    return client, frame, calls, inventory


def test_same_transport_keeps_mining_without_equipping_or_fleeing(case):
    client, frame, calls, _ = case
    with tunnel_work.working(SimpleNamespace(transport=client.transport)):
        assert not combat.defend_or_flee(client)
        assert client._mcbaratone_defense_runtime.mode is combat.DefenseMode.ALERT
        assert not calls
    assert combat.defend_or_flee(client)
    assert calls == ["equip", "stop", "fight"]


@pytest.mark.parametrize("change", [
    dict(distance=3, position=dict(x=3, y=32, z=0)),
    dict(distance=7, position=dict(x=7, y=32, z=0)),
    dict(can_see_player=True), dict(can_see_player=None), dict(is_aggressive=True),
    dict(target_id=1), dict(position=dict(x=2, y=32, z=0)), dict(type="minecraft:drowned"),
])
def test_normal_engagement_retained(case, change):
    client, frame, calls, _ = case
    frame["entities"][0].update(change)
    with tunnel_work.working(client):
        assert combat.defend_or_flee(client)
    assert calls == ["equip", "stop", "fight"]


@pytest.mark.parametrize("change", ["health", "ranged", "armor", "inventory", "multiple"])
def test_evasion_retained(case, change):
    client, frame, calls, inventory = case
    if change == "health":
        frame["player"]["health"] = 10
    elif change == "armor":
        frame["player"]["armor_count"] = 1
    elif change == "inventory":
        inventory.clear()
    elif change == "ranged":
        frame["entities"][0]["type"] = "minecraft:skeleton"
    else:
        frame["entities"].append(dict(frame["entities"][0], id=8))
        frame["count"] = 2
    with tunnel_work.working(client):
        assert combat.defend_or_flee(client)
    assert calls[-2:] == ["stop", "evade"]
