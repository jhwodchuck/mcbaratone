"""Offline bridge model checks support, hand, position and postconditions."""
from types import SimpleNamespace

import pytest

from baritone_client.common import pearl_shelter as shelter
from baritone_client.common.tasks import PlayerDeathDetected

CENTER = (0, 64, 0)
STONE = "minecraft:cobblestone"


def coords(p):
    return dict(zip("xyz", p))


class World:
    def __init__(self):
        self.transport = self
        self.state = SimpleNamespace(custom_data={})
        self.pos = CENTER
        self.blocks = {(x, 63, z): "minecraft:grass_block" for x in range(-3, 3) for z in range(-2, 3)}
        self.settings = {"allowPlace": "true", "allowBreak": "true"}
        self.placed = []
        self.trimmed = []
        self.reject = None
        self.loaded = True
        self.entities = []

    def dispatch(self, route, params):
        player = dict(block_position=coords(self.pos), dimension="minecraft:overworld",
                      food_level=20, screen="none", on_fire=False, eyes_in_water=False,
                      has_gui=False, is_using_item=False, path_calculating=False,
                      game_mode="survival", is_on_ground=True, health=20, is_dead=False,
                      position=coords(self.pos), velocity=coords((0, 0, 0)), is_pathing=False, fall_distance=0)
        if route == "get_state":
            return player
        if route == "get_combat_snapshot":
            return dict(radius=12, player=player, entities=self.entities, count=len(self.entities), skipped_count=0,
                        tick=20, snapshot_version=1)
        if route == "settings":
            if "set" in params:
                self.settings[params["set"]] = params["value"]
                return {"status": "requested"}
            return {"key": params["get"], "value": self.settings[params["get"]]}
        if route == "get_view":
            return {"voxels": [dict(coords(p), id=b) for p, b in self.blocks.items()]}
        p = x, y, z = tuple(params[k] for k in "xyz")
        if route == "get_block":
            return {"loaded": self.loaded, "id": self.blocks.get(p, "minecraft:air")}
        if route == "attack_block":
            assert self.blocks[p] == "minecraft:short_grass"
            self.trimmed.append(p)
            del self.blocks[p]
            return {}
        assert route == "place_block"
        assert self.settings == {"allowPlace": "false", "allowBreak": "false"}
        assert params["expected_item"] == params["block"] == STONE
        assert p not in self.blocks
        face = params["support_face"]
        if face == "up":
            assert y < self.pos[1] + 1.62
            assert (x, y - 1, z) in self.blocks
        else:
            assert face in ("south", "east")
            assert (x - int(face == "east"), y, z - int(face == "south")) in self.blocks
            assert self.pos == (x, y - 2, z)
        if self.reject != len(self.placed):
            self.placed.append(p)
            self.blocks[p] = STONE
        return {"accepted": True}


@pytest.fixture
def world(monkeypatch):
    def goto(client, *point, **kwargs):
        assert point not in client.blocks
        assert (point[0], point[1] - 1, point[2]) in client.blocks
        client.pos = point
        return True

    monkeypatch.setattr(shelter.navigation, "goto", goto)
    monkeypatch.setattr(shelter.inventory, "get_inventory", lambda c: {STONE: 29 - len(c.placed)})
    monkeypatch.setattr(shelter.inventory, "select_item", lambda *a, **kw: True)
    return World()


@pytest.mark.parametrize("hazard", ["menu", "enemy", "using", "calculating", "after_selection"])
def test_place_checks_safety_before_and_after_selection(world, monkeypatch, hazard):
    dispatch = world.dispatch
    selected = []

    def observe(route, params):
        frame = dispatch(route, params)
        if route == "get_combat_snapshot":
            if hazard == "enemy":
                mob = dict(type="minecraft:zombie", id=1, distance=1, position=coords((1, 64, 0)),
                           velocity=coords((0, 0, 0)))
                frame.update(entities=[mob], count=1)
            if hazard == "menu" or selected:
                frame["player"].update(screen="ContainerScreen", has_gui=True)
            if hazard == "using":
                frame["player"]["is_using_item"] = True
            if hazard == "calculating":
                frame["player"]["path_calculating"] = True
        return frame

    def select(client, item, **kwargs):
        selected.append(item)
        return True

    monkeypatch.setattr(world, "dispatch", observe)
    monkeypatch.setattr(shelter.inventory, "select_item", select)
    assert not shelter._place(world, (1, 64, 0), "up", CENTER, STONE)
    assert selected == ([STONE] if hazard == "after_selection" else [])
    assert not world.placed


def test_build_verify_reuse_and_repair(world):
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29
    assert shelter.saved_center(world.state) == CENTER
    assert shelter.covered(world, CENTER)
    assert world.settings == {"allowPlace": "true", "allowBreak": "true"}
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29
    del world.blocks[world.placed.pop()]
    assert not shelter.covered(world, CENTER)
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29
    world.pos = (1, 64, 0)
    assert not shelter.covered(world, CENTER)


def test_partial_build_resumes_from_physical_evidence(world):
    world.reject = 10
    assert shelter.prepare(world, world.state, CENTER) is None
    assert len(world.placed) == 10
    assert not world.state.custom_data["pearl_shelter"]["complete"]
    assert world.settings["allowBreak"] == "true"
    world.reject = None
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29


@pytest.mark.parametrize("failure", ["water", "chest", "pit", "player", "home", "unloaded", "inventory"])
def test_aborts_without_mutation(world, failure, monkeypatch):
    if failure == "water":
        world.blocks[CENTER] = "minecraft:water"
    elif failure == "chest":
        world.blocks[(0, 66, 0)] = "minecraft:chest"
    elif failure == "pit":
        del world.blocks[(0, 63, 0)]
    elif failure == "player":
        world.entities = [dict(type="minecraft:player", id=1, distance=1, position=coords((1, 64, 0)),
                               velocity=coords((0, 0, 0)))]
    elif failure == "home":
        world.state.custom_data["base_location"] = list(CENTER)
    elif failure == "unloaded":
        world.loaded = False
    elif failure == "inventory":
        monkeypatch.setattr(shelter.inventory, "get_inventory", lambda c: {STONE: 28})
    assert shelter.prepare(world, world.state, CENTER) is None
    assert not world.placed


def test_natural_cover_and_observation_failure(world, monkeypatch):
    for x, y, z in shelter._square(CENTER):
        world.blocks[x, y + 2, z] = "minecraft:stone"
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert not world.placed
    world.blocks[(0, 65, 0)] = "minecraft:stone"
    assert not shelter.covered(world, CENTER)

    def death(*a):
        raise PlayerDeathDetected()

    monkeypatch.setattr(world, "dispatch", death)
    with pytest.raises(PlayerDeathDetected):
        shelter.covered(world, CENTER)
    with pytest.raises(PlayerDeathDetected):
        shelter.prepare(world, world.state, CENTER)


def test_short_grass_on_flat_natural_site_only(world):
    targets = [(2, 64, 2), (-3, 64, -2), (-3, 64, -1)]
    for p in targets:
        world.blocks[p] = "minecraft:short_grass"
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert set(world.trimmed) == set(targets)
    assert len(world.placed) == 29


@pytest.mark.parametrize("hazard", ["changed", "flower", "soil", "danger", "no_break"])
def test_trim_refuses_unverified_site_or_change(world, hazard, monkeypatch):
    p = (2, 64, 2)
    world.blocks[p] = "minecraft:short_grass"
    if hazard == "soil":
        world.blocks[(0, 63, 1)] = "minecraft:farmland"
    if hazard == "flower":
        world.blocks[(0, 64, 1)] = "minecraft:poppy"
    dispatch = world.dispatch

    def observe(route, params):
        if hazard == "changed" and route == "get_block":
            world.blocks[p] = "minecraft:chest"
        if hazard == "danger" and route == "get_combat_snapshot":
            world.entities = [{}]
        if hazard == "no_break" and route == "attack_block":
            return {"accepted": True}
        return dispatch(route, params)

    monkeypatch.setattr(world, "dispatch", observe)
    assert shelter.prepare(world, world.state, CENTER) is None
    assert not world.trimmed and not world.placed
