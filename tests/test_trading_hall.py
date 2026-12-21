"""Offline, stateful simulation of a guarded village construction pass."""

from collections import Counter
from copy import deepcopy
from types import SimpleNamespace
import math

import pytest

from baritone_client.automator import trading_hall as hall
from baritone_client.automator.trading_hall_geometry import Bay, COBBLE, FACES, TORCH

SOIL = "minecraft:grass_block"
AIR = "minecraft:air"
STATION = (0, 5, 0)


def vector(cell):
    return dict(x=cell[0]+.5, y=cell[1], z=cell[2]+.5)


@pytest.fixture
def world(monkeypatch):
    w = SimpleNamespace(
        blocks={(x, 4, z): SOIL for x in range(-9, 10) for z in range(-9, 10)},
        visitor=dict(type="minecraft:villager", profession="cleric", is_baby=False, is_living=True,
                     level=2, id=3, uuid="vendor", position=vector((1, 5, 0))),
        here=(2, 5, 0), lamps={}, saved=[], events=[], actions=[], entities=[], guards=0,
        book={"merchants": {"vendor": dict(profession="cleric")}},
        counts=Counter({COBBLE: hall.COBBLE_KEEP+hall.COBBLE_NEEDED, TORCH: hall.TORCH_KEEP+1}),
    )
    w.blocks[STATION] = hall.STATIONS["cleric"]
    w.entities.append(w.visitor)

    def dispatch(route, params):
        if route == "get_combat_snapshot":
            return dict(player=dict(position=vector(w.here)), entities=w.entities, count=len(w.entities),
                        radius=12, skipped_count=0)
        pos = tuple(params[k] for k in "xyz")
        if route == "get_block":
            return dict(loaded=True, id=w.blocks.get(pos, AIR), block_light=w.lamps.get(pos, 10))
        assert route == "place_block"
        assert w.saved and not w.saved[-1]["halls"]["vendor"]["complete"]
        assert pos not in w.blocks
        item = params["block"]
        assert item == params["expected_item"] == w.selected
        w.actions.append(pos)
        w.counts[item] -= 1
        if len(w.actions) == getattr(w, "interrupt", None):
            return dict(placed=True)
        w.blocks[pos] = item
        return dict(placed=True)

    def goto(client, *stand, **kwargs):
        assert kwargs["timeout"] <= 5 and kwargs["route_guard"]({})
        x, y, z = stand
        assert (x, y-1, z) in w.blocks and (x, y+1, z) not in w.blocks
        assert stand not in w.blocks or w.blocks[stand] == TORCH
        w.here = stand
        return True

    def guard(live=None):
        w.guards += 1
        if w.guards == getattr(w, "close", None):
            raise ValueError("daylight ended")
        return True

    def pack(client):
        return w.counts, 9, {"inventory": [dict(id=k, count=v, plain_for_feed=True) for k, v in w.counts.items()]}

    w.transport = SimpleNamespace(dispatch=dispatch)
    w.tend = lambda: hall.tend(w, None, w.book, w.visitor, guard, lambda: w.saved.append(deepcopy(w.book)))
    w.aisle = lambda: hall.aisle(w, w.book, w.visitor)
    monkeypatch.setattr(hall, "emit_diagnostic", lambda event, **kw: w.events.append(kw))
    monkeypatch.setattr(hall.merchant, "_check", lambda c, v: v)
    monkeypatch.setattr(hall.merchant, "pack", pack)
    monkeypatch.setattr(hall.inventory, "select_item", lambda c, item, **kw: not setattr(w, "selected", item))
    monkeypatch.setattr(hall.navigation, "goto", goto)
    monkeypatch.setattr(hall.shelter, "_view", lambda c, r: w.blocks.copy())
    monkeypatch.setattr(hall.shelter, "_here", lambda c: w.here)
    return w


def test_real_stands_build_one_lit_bay_and_preserve_station_and_reserve(world):
    w = world
    before = w.blocks.copy()
    assert w.tend()
    assert w.guards > len(w.actions)*2
    assert w.counts == hall.KEEP and len(w.actions) == 17
    assert before.items() <= w.blocks.items()
    assert w.events[-1]["outcome"] == "complete"
    assert math.dist(w.aisle(), STATION) == 2
    assert not w.tend() and len(w.actions) == 17
    w.visitor["position"] = vector((8, 5, 0))
    assert w.aisle() is None


@pytest.mark.parametrize("front", FACES)
def test_each_face_visible_and_supported_from_stand(front):
    bay = Bay((1, 5, 2), front)
    blocks = {bay.at(x, z, -1) for x in range(3) for z in range(-1, 4)}
    check_rays(bay, blocks, bay.at(2, 1))


def check_rays(bay, blocks, keep_free):
    for target, support, face, stand, item in bay.plan():
        assert support in blocks and target not in blocks
        assert stand != keep_free
        assert stand not in blocks and (stand[0], stand[1]-1, stand[2]) in blocks
        dx, dy, dz = delta = tuple(t-s for t, s in zip(target, support))
        assert face == ("up" if dy else FACES[dx, dz])
        eye = (stand[0]+.5, stand[1]+1.62, stand[2]+.5)
        hit = tuple(s+.5+d*.5 for s, d in zip(support, delta))
        assert math.dist(eye, hit) < 4.5
        for i in range(100):
            assert tuple(math.floor(a+(b-a)*i/100) for a, b in zip(eye, hit)) not in blocks
        blocks.add(target)


def test_reuse_existing_lit_stall_and_reject_later_obstruction(world):
    w = world
    w.counts.clear()
    w.blocks[0, 9, 0] = w.blocks[1, 9, 0] = COBBLE
    assert not w.tend() and w.events[-1]["outcome"] == "reused"
    assert not w.actions and w.aisle() == (1, 5, 0)
    w.blocks[1, 6, 0] = COBBLE
    assert w.aisle() is None and not w.tend() and not w.actions


@pytest.mark.parametrize("block", ["minecraft:wheat", "minecraft:oak_door", "minecraft:water",
                                  "minecraft:dirt_path", "minecraft:chest", "minecraft:short_grass"])
def test_no_clear_or_replace(block, world):
    w = world
    w.blocks.update({(x, 5, z): block for x, _, z in w.blocks if x or z})
    assert not w.tend()
    assert not w.actions and w.events[-1]["reason"] == "no_clear_site"


def test_interrupted_build_preserves_anchor_and_rechecks_each_block(world):
    w = world
    w.interrupt = 6
    with pytest.raises(ValueError, match="placement_unverified"):
        w.tend()
    assert not w.saved[-1]["halls"]["vendor"]["complete"]
    old = w.saved[-1]["halls"]["vendor"]["aisle"]
    w.book = deepcopy(w.saved[-1])
    w.counts[COBBLE] += 1
    assert w.tend()
    assert w.saved[-1]["halls"]["vendor"]["aisle"] == old
    assert len(set(w.actions)) == 17 and len(w.actions) == 18


def test_no_build_if_pending_ambiguous_or_below_reserve(world):
    w = world
    w.book["pending"] = {}
    assert not w.tend()
    del w.book["pending"]
    w.blocks[0, 5, 1] = w.blocks[STATION]
    assert not w.tend()
    del w.blocks[0, 5, 1]
    w.counts[COBBLE] -= 1
    assert not w.tend() and not w.actions


def test_reject_entities_guard_changes_and_dark_roof(world):
    w = world
    w.entities = [{"position": vector(p)} for p in w.blocks]
    with pytest.raises(ValueError, match="placement_changed"):
        w.tend()
    w.entities.clear()
    w.close = w.guards+4
    with pytest.raises(ValueError, match="daylight"):
        w.tend()
    assert not w.actions
    x, y, z = w.book["halls"]["vendor"]["aisle"]
    w.lamps[x, y+3, z] = 0
    assert w.tend() and w.aisle() is None
    assert w.events[-1]["outcome"] == "partial"


def test_distant_site_cannot_draw_builder_away_from_station(world):
    w = world
    w.visitor["position"] = vector((3, 5, 0))
    w.blocks[1, 5, 0] = "minecraft:farmland"
    assert not w.tend()
    assert not w.actions and w.events[-1]["reason"] == "no_clear_site"


def test_farmer_preserves_workstation_and_access(world):
    w = world
    w.visitor["profession"] = w.book["merchants"]["vendor"]["profession"] = "farmer"
    w.blocks[STATION] = "minecraft:composter"
    assert w.tend()
    assert w.blocks[STATION] == "minecraft:composter"
    assert (1, 5, 0) not in w.blocks and (1, 6, 0) not in w.blocks
    assert w.aisle() == (2, 5, 0)
