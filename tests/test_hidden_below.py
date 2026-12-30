"""The bot's own hop is not an approach by a mob hidden far below it."""

import math
from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.automator.stall_recovery import maintain_stalled_survival
from baritone_client.common import combat, defense
from baritone_client.common.defense import assess_threats, choose_defense_action, DefenseMode, DefenseRuntime
from baritone_client.common.hidden_below import DEEP, approach_state


def snapshot(depth=14.0, **player):
    """A bot hopping on the surface; a creeper pushing at a cave wall below."""
    state = {
        "entity_id": 7, "health": 20.0, "food_level": 20, "armor_count": 1,
        "position": {"x": 0.5, "y": 80.5, "z": 0.5}, "block_position": {"x": 0, "y": 80, "z": 0},
        "velocity": {"x": 0.0, "y": -0.45, "z": 0.0}, "is_on_ground": False, "fall_distance": 0.6,
        "is_pathing": True, "is_dead": False, "dimension": "minecraft:overworld",
        "eyes_in_water": False, "on_fire": False, **player,
    }
    creeper = {
        "id": 42, "uuid": "c", "type": "minecraft:creeper", "distance": depth,
        "position": {"x": 0.5, "y": state["position"]["y"] - depth, "z": 0.5},
        "velocity": {"x": 0.068, "y": -0.005, "z": 0.0},
        "is_aggressive": False, "can_see_player": False,
    }
    return {"snapshot_version": 1, "tick": 1, "radius": 16, "player": state,
            "entities": [creeper], "count": 1, "skipped_count": 0}


def decide(frame):
    threats = assess_threats(frame["entities"], frame["player"])
    return choose_defense_action(threats, health=20.0, armor_count=1, has_weapon=True, runtime=DefenseRuntime())


def offset(frame, across=5.0, down=13.0):
    """Put the creeper off to the side, so that walking reads as closing in."""
    x, y, z = (frame["player"]["position"][k] for k in "xyz")
    frame["entities"][0].update(position={"x": x + across, "y": y - down, "z": z + across},
                                distance=math.hypot(across, down, across))
    return frame


def test_a_hop_over_a_hidden_cave_creeper_does_not_stop_the_walk(monkeypatch):
    frame = snapshot()
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *_: deepcopy(frame))
    monkeypatch.setattr(combat, "_stop_for_defense", lambda *_: pytest.fail("the walk was cancelled"))
    client = SimpleNamespace(transport=SimpleNamespace(
        dispatch=lambda route, _payload: {"id": "minecraft:air"} if route == "get_block"
        else pytest.fail(f"unexpected {route}")))
    assert combat.defend_or_flee(client) is False


@pytest.mark.parametrize("motion", [
    dict(velocity={"x": 0.25, "y": -0.3, "z": 0.25}),
    dict(velocity={"x": 0.2, "y": -0.0784, "z": 0.2}, is_on_ground=True, fall_distance=0.0),
])
def test_walking_and_hopping_towards_it_do_not_count(motion, monkeypatch):
    assert decide(offset(snapshot(**motion))).mode is not DefenseMode.EVADE
    monkeypatch.setattr(defense, "approach_state", lambda _entity, state: state)
    assert decide(offset(snapshot(**motion))).mode is DefenseMode.EVADE  # what used to happen


class Fled(Exception):
    pass


@pytest.mark.parametrize("extra, walks_on", [
    (None, True),
    ({"id": 9, "uuid": "z", "type": "minecraft:skeleton", "distance": 14.0,
      "position": {"x": 14.5, "y": 80.5, "z": 0.5}, "velocity": {"x": 0.0, "y": 0.0, "z": 0.0},
      "is_aggressive": True, "can_see_player": True}, False),
])
def test_a_long_walk_over_a_restless_creeper_is_not_cut_short(monkeypatch, extra, walks_on):
    clock, tick = [1000.0], [0]
    monkeypatch.setattr(defense.time, "monotonic", lambda: clock[0])

    def frame(*_args):
        tick[0] += 1
        hop = {} if tick[0] % 3 == 0 else dict(
            velocity={"x": 0.2, "y": -0.0784, "z": 0.0}, is_on_ground=True, fall_distance=0.0)
        shot = snapshot(**hop)
        if extra:
            shot["entities"].append(deepcopy(extra))
            shot["count"] = 2
        return shot

    def fled(*_args):
        raise Fled

    monkeypatch.setattr(combat, "_get_combat_snapshot", frame)
    monkeypatch.setattr(combat, "_stop_for_defense", fled)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: {"id": "minecraft:air"}))

    def walk():
        for _ in range(240):  # two minutes, inside the three a standoff needs
            clock[0] += 0.5
            assert combat.defend_or_flee(client) is False

    if walks_on:
        walk()
    else:
        with pytest.raises(Fled):
            walk()


def test_the_mob_is_still_watched():
    frame = snapshot()
    assert [t.entity["id"] for t in assess_threats(frame["entities"], frame["player"])] == [42]


@pytest.mark.parametrize("change", [
    {"can_see_player": True}, {"can_see_player": None}, {"is_aggressive": True}, {"is_aggressive": None},
    {"target_id": 7}, {"target_uuid": "me"}, {"is_attacking": True}, {"angry_at_player": True},
    {"type": "minecraft:skeleton"}, {"velocity": {}}, {"distance": 13.0}, {"distance": float("nan")},
])
def test_a_mob_that_may_know_of_the_bot_keeps_the_normal_rule(change):
    frame = snapshot()
    frame["entities"][0].update(change)
    assert approach_state(frame["entities"][0], frame["player"]) is frame["player"]


@pytest.mark.parametrize("change", [
    {"fall_distance": 1.5}, {"fall_distance": None}, {"is_on_ground": None},
    {"velocity": {"x": 0.0, "y": -0.9, "z": 0.0}}, {"velocity": {}}, {"velocity": None}, {"position": None},
])
def test_a_real_fall_or_missing_evidence_keeps_the_normal_rule(change):
    frame = snapshot()
    frame["player"].update(change)
    assert approach_state(frame["entities"][0], frame["player"]) is frame["player"]


def test_a_nearer_creeper_still_stops_the_bot():
    assert decide(snapshot(depth=DEEP - 0.5)).mode is DefenseMode.EVADE


def test_a_deep_creeper_climbing_towards_the_bot_still_counts():
    frame = snapshot()
    frame["entities"][0]["velocity"] = {"x": 0.0, "y": 0.42, "z": 0.0}
    assert decide(frame).mode is DefenseMode.EVADE


def grounded(depth=14.0, **player):
    return snapshot(depth, velocity={"x": 0.0, "y": -0.0784, "z": 0.0}, is_on_ground=True,
                    fall_distance=0.0, world_time=1000, **player)


def quiet_client(monkeypatch, frame):
    """A bot standing still over the creeper; any flight fails the test."""
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *_: deepcopy(frame))
    monkeypatch.setattr(combat, "get_nearby_entities", lambda *_a, **_k: deepcopy(frame["entities"]))
    monkeypatch.setattr(combat, "_stop_for_defense", lambda *_: pytest.fail("fled"))

    def dispatch(route, _payload):
        if route == "get_state":
            return deepcopy(frame["player"])
        assert route == "get_block", route
        return {"id": "minecraft:air"}

    return SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))


def test_a_hungry_bot_still_goes_for_food_above_it(monkeypatch):
    client = quiet_client(monkeypatch, grounded(food_level=8))
    meals = []
    monkeypatch.setattr(combat, "acquire_emergency_food", lambda *_a, **_k: meals.append(1))
    assert maintain_stalled_survival(client) == "food_recovery"
    assert meals


def test_a_recovered_pack_can_be_secured_above_it(monkeypatch):
    client = quiet_client(monkeypatch, grounded())
    clock = [0.0]
    monkeypatch.setattr(combat.time, "time", lambda: clock[0])
    monkeypatch.setattr(combat.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    assert combat.secure_recovery_area(client)


@pytest.mark.parametrize("change", [
    {"can_see_player": True}, {"velocity": {"x": 0.0, "y": 0.42, "z": 0.0}},
])
@pytest.mark.parametrize("known", [True, False])
def test_waiting_work_still_sees_a_creeper_that_may_come(monkeypatch, change, known):
    frame = grounded()
    client = quiet_client(monkeypatch, frame)
    state = {"player_state": frame["player"]} if known else {}
    assert combat.scan_for_threats(client, **state) == []
    assert len(combat.scan_for_threats(client, include_watched=True, **state)) == 1
    frame["entities"][0].update(change)
    assert len(combat.scan_for_threats(client, **state)) == 1


def test_a_change_after_a_long_watch_gets_its_own_time_limit(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(defense.time, "monotonic", lambda: clock[0])
    frame = grounded()
    client = quiet_client(monkeypatch, frame)
    for _ in range(120):
        clock[0] += 0.5
        assert combat.defend_or_flee(client) is False
    # One step down the stairs: now under DEEP, and an ordinary alert again.
    shallow = grounded(DEEP - 0.5)
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *_: deepcopy(shallow))
    clock[0] += 0.5
    assert combat.defend_or_flee(client) is False
