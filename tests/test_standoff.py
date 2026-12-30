"""Hostiles that stay put out of reach stop holding the bot (live A1 2026-12-14)."""

import math
from types import SimpleNamespace

import pytest

from baritone_client.common import combat, standoff
from baritone_client.common.defense import AttackStyle, DefenseDecision, DefenseMode, ThreatAssessment

ME = {"x": -398.5, "y": 67.0, "z": -15.8}
HOLD = standoff.STANDOFF_SECONDS


def _zombie(uid, x=-400.3, y=65.0, z=-22.0, distance=6.5):
    entity = {"uuid": uid, "type": "minecraft:zombie", "distance": distance, "position": {"x": x, "y": y, "z": z}}
    return ThreatAssessment(entity, "zombie", distance, 0.0, 50.0, AttackStyle.MELEE, False)


def _state(health=20.0):
    return {"health": health, "position": dict(ME)}


def _evade(threat):
    return DefenseDecision(DefenseMode.EVADE, "multiple threats inside defense radius", threat)


def _client():
    return SimpleNamespace()


def test_a_still_hostile_out_of_reach_is_watched_after_the_hold():
    client, pool = _client(), [_zombie("a"), _zombie("b", z=-22.7), _zombie("c", x=-399.3, z=-21.7)]
    for now in (0.0, 60.0, HOLD - 1):
        decision = standoff.hold_standoff_alert(client, _evade(pool[0]), _state(), pool, now=now)
        assert decision.mode is DefenseMode.EVADE
    decision = standoff.hold_standoff_alert(client, _evade(pool[0]), _state(), pool, now=HOLD)
    assert decision.mode is DefenseMode.ALERT and "standing off" in decision.reason


def test_bobbing_in_place_still_counts_as_still_but_walking_does_not():
    client = _client()
    standoff.observe(client, [_zombie("a")], _state(), now=0.0)
    assert standoff.observe(client, [_zombie("a", x=-399.0)], _state(), now=HOLD) == {"a"}
    standoff.observe(client, [_zombie("a", x=-395.0)], _state(), now=HOLD + 1)  # it moved off
    assert standoff.observe(client, [_zombie("a", x=-395.0)], _state(), now=HOLD + 2) == set()


def test_a_hostile_that_comes_close_counts_again_at_once():
    client = _client()
    standoff.observe(client, [_zombie("a")], _state(), now=0.0)
    assert standoff.observe(client, [_zombie("a", distance=standoff.CLOSE)], _state(), now=HOLD) == set()


def test_losing_health_ends_every_standoff():
    client = _client()
    standoff.observe(client, [_zombie("a")], _state(20.0), now=0.0)
    assert standoff.observe(client, [_zombie("a")], _state(20.0), now=HOLD) == {"a"}
    assert standoff.observe(client, [_zombie("a")], _state(19.0), now=HOLD + 1) == set()
    assert standoff.observe(client, [_zombie("a")], _state(20.0), now=HOLD + 2) == set()  # healing is no reset


def test_one_active_hostile_keeps_the_defence_going():
    client, still = _client(), _zombie("a")
    standoff.observe(client, [still], _state(), now=0.0)
    newcomer = _zombie("b", x=-390.0)
    decision = standoff.hold_standoff_alert(client, _evade(newcomer), _state(), [still, newcomer], now=HOLD)
    assert decision.mode is DefenseMode.EVADE


def test_a_hostile_seen_by_only_one_caller_is_not_forgotten_at_once():
    client = _client()
    standoff.observe(client, [_zombie("a")], _state(), now=0.0)
    standoff.observe(client, [], _state(), now=10.0)  # the other caller filtered it out
    assert standoff.observe(client, [_zombie("a")], _state(), now=HOLD) == {"a"}
    standoff.observe(client, [], _state(), now=HOLD + standoff.FORGET_SECONDS + 1)
    assert standoff.observe(client, [_zombie("a")], _state(), now=2 * HOLD) == set()


def test_other_modes_pass_through_untouched():
    client, still = _client(), _zombie("a")
    standoff.observe(client, [still], _state(), now=0.0)
    recover = DefenseDecision(DefenseMode.RECOVER, "recovering", still)
    assert standoff.hold_standoff_alert(client, recover, _state(), [still], now=HOLD) is recover


def test_local_work_stops_counting_a_standing_off_hostile(monkeypatch):
    monkeypatch.setattr(combat, "_threat_can_reach_player", lambda *_a, **_k: True)
    client = _client()
    zombie = {"uuid": "a", "type": "minecraft:zombie", "position": {"x": -400.3, "y": 65.0, "z": -22.0},
              "distance": 6.5}
    state = {"health": 20.0, "position": dict(ME), "block_position": {"x": -399, "y": 67, "z": -16}}
    assert len(standoff.reaching_threats(client, [zombie], state, now=0.0)) == 1
    assert standoff.reaching_threats(client, [zombie], state, now=HOLD) == []


def test_the_defence_tick_uses_the_standoff_hold():
    import inspect

    assert "hold_alerts(client, decision, state, assessments)" in inspect.getsource(combat.defend_or_flee)


def _engage(threat):
    return DefenseDecision(DefenseMode.ENGAGE, "equipped for bounded melee", threat)


@pytest.mark.parametrize("bot,mob,distance", [
    ((-415, 72, -37), (-412.5, 67, -31.2), 8.8),  # live A1 2026-12-30 00:58
    ((-391, 76, -20), (-394.4, 71, -12.5), 9.5),  # 01:27
    ((-390, 75, -20), (-392.4, 71, -14.1), 7.9),  # 01:28
])
def test_a_zombie_in_the_cave_below_is_watched_not_chased(bot, mob, distance):
    x, y, z = mob
    state = {"health": 20.0, "block_position": dict(zip("xyz", bot))}
    threat = _zombie("a", x=x, y=float(y), z=z, distance=distance)
    decision = standoff.hold_alerts(_client(), _engage(threat), state, [threat])
    assert decision.mode is DefenseMode.ALERT and "another level" in decision.reason


@pytest.mark.parametrize("rise,distance", [(2.0, 8.0), (-1.0, 8.0), (3.0, 3.5)])
def test_a_zombie_on_this_level_or_in_reach_is_still_fought(rise, distance):
    threat = _zombie("a", y=ME["y"] + rise, distance=distance)
    client = _client()
    assert standoff.hold_off_level_alert(client, _engage(threat), _state(), [threat]).mode is DefenseMode.ENGAGE
    assert standoff.without_watched(client, [threat], _state()) == [threat]


def test_only_melee_mobs_are_left_alone_on_another_level():
    entity = {"type": "minecraft:skeleton", "position": dict(ME, y=ME["y"] - 5), "distance": 8.0}
    assert not standoff.off_level(entity, _state())
    assert standoff.off_level(dict(entity, type="minecraft:spider"), _state())
    assert not standoff.off_level(dict(entity, type="minecraft:zombie"), {})
    assert not standoff.off_level(dict(entity, type="minecraft:zombie", distance=4.0), _state())
    assert not standoff.off_level(dict(entity, type="minecraft:drowned"), _state())  # tridents
    assert standoff.off_level(  # out of sight and calm: still not worth following
        dict(entity, type="minecraft:zombie", can_see_player=False, is_aggressive=False), _state())


@pytest.mark.parametrize("purpose,approaches", [("hostile_defense", False), ("hostile_hunt", True)])
def test_a_defended_mob_that_drops_a_level_is_let_go(monkeypatch, purpose, approaches):
    zombie = {"id": 7, "type": "minecraft:zombie", "health": 20.0, "distance": 6.0,
              "position": {"x": 3, "y": 59, "z": 0}}
    state = {"health": 20.0, "food_level": 20, "block_position": {"x": 0, "y": 64, "z": 0}}
    walks = []
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a: {}))
    monkeypatch.setattr(combat, "_get_combat_snapshot",
                        lambda *_a, **_k: {"player": state, "entities": [zombie]})
    monkeypatch.setattr(combat, "equip_best_weapon", lambda *_a: True)
    monkeypatch.setattr(combat, "goto", lambda *_a, **_k: walks.append(1) and False)
    monkeypatch.setattr(combat.time, "sleep", lambda _s: None)
    assert not combat.safe_combat(client, 7, purpose=purpose, target_metadata=zombie, max_duration=2)
    assert bool(walks) is approaches


def _cave_zombie(uid="a", y=ME["y"] - 5, distance=7.0):
    return {"id": 7, "uuid": uid, "type": "minecraft:zombie", "health": 20.0, "distance": distance,
            "is_aggressive": True, "can_see_player": True, "position": dict(ME, y=y, z=ME["z"] + 5)}


class _World:
    def __init__(self, *entities):
        self.entities, self.calls = list(entities), []
        self.state = {"health": 20.0, "food_level": 20, "armor_count": 4, "is_pathing": False,
                      "position": dict(ME), "block_position": {k: math.floor(v) for k, v in ME.items()}}
        self.client = SimpleNamespace(transport=SimpleNamespace(dispatch=self.dispatch))

    def dispatch(self, route, payload):
        self.calls.append(route)
        if route == "get_state":
            return self.state
        if route == "get_inventory":
            return {"inventory": [{"id": "minecraft:stone_sword", "count": 1, "slot": 0}], "selected_slot": 0}
        if route == "get_entities":
            return {"entities": self.entities}
        if route == "get_combat_snapshot":
            return {"player": self.state, "entities": self.entities, "complete": True, "skipped_count": 0}
        return {}


def test_a_watched_zombie_no_longer_blocks_chests_shelter_and_local_work():
    world = _World(_cave_zombie())
    assert combat.scan_for_threats(world.client)  # not yet judged by the defence
    assert combat.defend_or_flee(world.client) is False
    assert "goto" not in world.calls and "attack_entity" not in world.calls
    assert combat.scan_for_threats(world.client) == []
    assert combat.scan_for_threats(world.client, player_state=world.state) == []
    assert standoff.reaching_threats(world.client, world.entities, world.state) == []
    assert combat.scan_for_threats(world.client, include_watched=True)


@pytest.mark.parametrize("change", ["reach", "level", "company", "other"])
def test_a_watched_zombie_counts_again_when_anything_changes(change):
    world = _World(_cave_zombie())
    combat.defend_or_flee(world.client)
    if change == "reach":
        world.entities[0]["distance"] = 4.0
    elif change == "level":
        world.entities[0]["position"]["y"] = ME["y"]
    elif change == "company":
        world.entities.append(_cave_zombie("b"))
    else:
        world.entities[0]["uuid"] = "c"
    assert len(combat.scan_for_threats(world.client)) == len(world.entities)


def test_the_watch_ends_when_the_defence_judges_the_mob_differently(monkeypatch):
    world = _World(_cave_zombie())
    combat.defend_or_flee(world.client)
    world.state["health"] = 10.0  # hurt: evade it, and let callers know it is there
    monkeypatch.setattr(combat, "run_away", lambda *_a, **_k: True)
    assert combat.defend_or_flee(world.client)
    assert combat.scan_for_threats(world.client)


def test_a_watched_zombie_drifting_away_does_not_start_a_flight(monkeypatch):
    world = _World(_cave_zombie())
    combat.defend_or_flee(world.client)
    combat._defense_runtime(world.client).entered_at -= 60
    world.entities[0]["distance"] = 11.0
    monkeypatch.setattr(combat, "run_away", lambda *_a, **_k: pytest.fail("fled from a watched mob"))
    assert combat.defend_or_flee(world.client) is False


def test_a_fight_that_drops_a_level_reports_that_it_stopped_the_route(monkeypatch):
    world = _World(_cave_zombie(y=ME["y"]))

    def fight(*_args, **_kwargs):
        world.entities[0]["position"]["y"] = ME["y"] - 5
        return False

    monkeypatch.setattr(combat, "_fight_defensive_target", fight)
    monkeypatch.setattr(combat, "run_away", lambda *_a, **_k: pytest.fail("fled from a mob that left"))
    assert combat.defend_or_flee(world.client) is True  # callers resume a stopped route
    assert combat.defend_or_flee(world.client) is False


def test_watching_a_mob_leaves_the_tool_in_hand():
    # The defence ticks once a second; a sword swap restarts every dig.
    world = _World(_cave_zombie())
    for _ in range(3):
        assert combat.defend_or_flee(world.client) is False
    assert not {"select_slot", "get_inventory", "equip"} & set(world.calls)


def test_a_hopping_mob_on_this_level_is_still_fought(monkeypatch):
    slime = {"id": 7, "type": "minecraft:magma_cube", "health": 20.0, "distance": 6.0,
             "position": {"x": 6, "y": 64.0, "z": 0}}
    state = {"health": 20.0, "food_level": 20, "block_position": {"x": 0, "y": 64, "z": 0}}
    heights, walks = iter([66.3, 66.6, 66.2]), []
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a: {}))

    def look(*_args, **_kwargs):
        slime["position"]["y"] = next(heights, 64.0)
        return {"player": state, "entities": [slime]}

    monkeypatch.setattr(combat, "_get_combat_snapshot", look)
    monkeypatch.setattr(combat, "equip_best_weapon", lambda *_a: True)
    monkeypatch.setattr(combat, "goto", lambda *_a, **_k: walks.append(1) and False)
    monkeypatch.setattr(combat.time, "sleep", lambda _s: None)
    combat.safe_combat(client, 7, purpose="hostile_defense", target_metadata=slime, max_duration=2)
    assert walks


@pytest.mark.parametrize("kind,expected", [("zombie", True), ("parched", False), ("skeleton", False)])
def test_only_known_melee_mobs_are_left_on_another_level(kind, expected):
    # An unlisted kind may shoot: the parched is an archer without a profile.
    mob = {"id": 9, "type": f"minecraft:{kind}", "distance": 7.8, "position": {"x": 6, "y": 59, "z": 0}}
    assert standoff.off_level(mob, {"block_position": {"x": 0, "y": 64, "z": 0}}) is expected
