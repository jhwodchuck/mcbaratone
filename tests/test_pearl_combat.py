"""Bridge-schema combat fixtures. Only post-kill pickups may move."""

from contextlib import nullcontext
from copy import deepcopy
import pytest

from baritone_client.common import pearl_combat as combat

CENTER = (0, 64, 0)
END = "minecraft:enderman"


def mob(kind=END, x=3.4, health=40, eid=11):
    return dict(type=kind, position=dict(x=x, y=64.0, z=.5), distance=abs(x - .5),
                is_living=kind != "minecraft:item", health=health, can_see_player=x > 6,
                id=eid, uuid=f"entity-{eid}", velocity=dict(x=0, y=0, z=0))


class World:
    def __init__(self):
        self.transport = self
        self.player = dict(position=dict(x=.5, y=64, z=.5), dimension="minecraft:overworld",
                           health=20, food_level=18, screen="none", eyes_in_water=False,
                           on_fire=False, is_dead=False, is_on_ground=True, is_pathing=False,
                           path_calculating=False, is_using_item=False, attack_cooldown=1,
                           main_hand="minecraft:iron_sword")
        self.entities = [mob()]
        self.pearls = 0
        self.extra = {}
        self.moves = []
        self.looks = []
        self.hits = []
        self.drop = True
        self.loot = True
        self.vanish = False
        self.floor = "minecraft:stone"

    def dispatch(self, route, params):
        if route == "get_inventory":
            inventory = [dict(slot=i, count=0, id="minecraft:air") for i in range(36)]
            if self.pearls:
                inventory[0].update(id="minecraft:ender_pearl", count=self.pearls)
            return dict(snapshot_valid=True, inventory=inventory)
        if route == "get_combat_snapshot":
            view = dict(snapshot_version=1, tick=100, count=len(self.entities), skipped_count=0,
                        radius=params["radius"], player=self.player, entities=self.entities)
            view.update(self.extra)
            return deepcopy(view)
        if route == "look_at":
            self.looks.append(params)
            if params["y"] == 64:
                self.entities[0] = mob()
            return {}
        if route == "attack_entity":
            self.hits.append(params)
            self.entities = [] if self.vanish else [mob(health=0)]
            if self.drop:
                self.entities.append(mob("minecraft:item", eid=99))
            return dict(attacked=True, entity_id=11, entity_type=END)
        if route == "get_block":
            return dict(id=self.floor if params["y"] == 63 else "minecraft:air", loaded=True)
        raise AssertionError(route)

    def walk(self, client, *cell, **opts):
        assert self.hits and self.entities[0]["health"] == 0
        assert opts["route_guard"](self.player)
        self.moves.append(cell)
        self.player["position"]["x"] = cell[0] + .5
        if cell != CENTER and self.loot:
            self.pearls += 1
        return True


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(combat.pearl_shelter, "covered", lambda *_: True)
    monkeypatch.setattr(combat.pearl_shelter, "movement_guard", lambda _: nullcontext())
    monkeypatch.setattr(combat.combat_loadout, "equip_best_weapon", lambda *_: True)
    monkeypatch.setattr(combat.combat_telemetry, "record_melee_attack", lambda *_: None)
    monkeypatch.setattr(combat.navigation, "goto", w.walk)
    monkeypatch.setattr(combat.time, "sleep", lambda _: None)
    return w


def test_visible_targets_and_no_other_types(world):
    world.entities = [mob("minecraft:player", eid=1), mob(health=0, eid=2),
                      mob("minecraft:zombie", eid=3), mob(x=18), mob(x=10, eid=4)]
    assert [e["id"] for e in combat.targets(world)] == [4, 11]
    world.entities = []
    assert combat.targets(world) == []


@pytest.mark.parametrize("bad", [dict(count=3), dict(skipped_count=1), dict(radius=4),
                                  dict(snapshot_valid=False), dict(complete=False), dict(status="error"),
                                  dict(status="failed"), dict(status="failure"),
                                  dict(entities=[{}]), dict(entities=[mob(x=float("nan"))])])
def test_bad_scan_is_not_empty(world, bad):
    world.extra = bad
    assert combat.targets(world) is None
    assert combat.engage(world, mob(), CENTER) == "unverified"
    assert not world.hits and not world.moves


def test_lure_looks_at_eyes_then_breaks_gaze_and_picks_up(world):
    world.entities = [mob(x=15)]
    assert combat.engage(world, mob(x=15), CENTER) == "gained"
    assert world.looks[0] == dict(x=15, y=66.55, z=.5)
    assert world.looks[-1]["y"] == 64
    assert world.hits == [dict(entity_id=11, min_cooldown=.95)]
    assert world.moves == [(3, 64, 0), CENTER] and world.pearls == 1


@pytest.mark.parametrize("reason", ["cover", "other", "player", "danger", "nether", "shift", "moved"])
def test_stop_without_strike(world, monkeypatch, reason):
    if reason == "cover":
        monkeypatch.setattr(combat.pearl_shelter, "covered", lambda *_: False)
    elif reason == "other":
        world.entities[0]["uuid"] = "replacement"
    elif reason == "player":
        world.entities[0]["type"] = "minecraft:player"
    elif reason == "danger":
        world.entities.append(mob("minecraft:zombie", eid=22))
    elif reason == "nether":
        world.player["dimension"] = "minecraft:the_nether"
    elif reason == "shift":
        world.player["position"]["z"] = 1.6
    else:
        world.player["is_pathing"] = True
    assert combat.engage(world, mob(), CENTER) in ("unsafe", "lost")
    assert not world.hits and not world.looks and not world.moves


def test_no_kill_or_loot_credit_for_disappearance(world):
    world.vanish = True
    assert combat.engage(world, mob(), CENTER) == "lost"
    assert not world.moves


@pytest.mark.parametrize("mode", ["hazard", "empty", "other_drop"])
def test_no_credit_for_unverified_loot(world, mode):
    world.loot = False
    world.drop = mode != "empty"
    if mode == "hazard":
        world.floor = "minecraft:lava"
    assert combat.engage(world, mob(), CENTER) == "confirmed_kill"
    assert world.moves == ([(3, 64, 0), CENTER] if mode == "other_drop" else [])


def test_no_sweep_near_player(world):
    world.entities.append(mob("minecraft:player", eid=91))
    assert combat.engage(world, mob(), CENTER) == "unsafe"
    assert not world.hits


def test_never_pursue_distant_target(world):
    world.entities = [mob(x=14)]
    original = world.dispatch

    def stationary(route, params):
        if route == "look_at":
            return {}
        return original(route, params)

    world.dispatch = stationary
    assert combat.engage(world, mob(x=14), CENTER) == "timeout"
    assert not world.hits and not world.moves


def test_new_threat_during_pickup_prevents_walk(world, monkeypatch):
    original = world.dispatch

    def guarded(route, params):
        result = original(route, params)
        if route == "attack_entity":
            world.entities.append(mob("minecraft:zombie", eid=23))
        return result

    world.dispatch = guarded
    assert combat.engage(world, mob(), CENTER) == "unsafe"
    assert not world.moves
