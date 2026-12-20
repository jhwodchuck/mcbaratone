"""Offline Nether canopy combat and local collection with a bounded bridge model."""

from copy import deepcopy

import pytest

from baritone_client.common import pearl_combat as combat
from tests.test_pearl_combat import CENTER, World, mob


@pytest.fixture
def warped(monkeypatch):
    w = World()
    w.player.update(dimension="minecraft:the_nether", biome="minecraft:warped_forest",
                    game_mode="survival", fall_distance=0., velocity=dict(x=0., y=-.078, z=0.),
                    block_position=dict(zip("xyz", CENTER)))
    w.blocks = {(x, 63, z): "minecraft:warped_nylium" for x in range(-2, 5) for z in range(-2, 3)}
    w.blocks.update({(x, 66, z): "minecraft:cobblestone" for x in range(-2, 3) for z in range(-2, 3)})
    w.cover = True
    w.settings = dict(allowBreak="true", allowPlace="true", allowParkour="true",
                      maxFallHeightNoWater="3", allowWaterBucketFall="true")
    w.before = dict(w.settings)
    w.change = lambda *args: None
    original = w.dispatch

    def dispatch(route, params):
        w.change(route, params)
        if route == "get_state":
            return deepcopy(w.player)
        if route == "settings":
            if "get" in params:
                return dict(key=params["get"], value=w.settings[params["get"]])
            w.settings[params["set"]] = params["value"]
            return {"status": "requested"}
        if route == "get_view":
            return dict(voxels=[dict(x=x, y=y, z=z, id=block) for (x, y, z), block in w.blocks.items()])
        assert route not in {"use_item", "place_block", "dig_block", "attack_block"}
        return original(route, params)

    def walk(client, *cell, **kwargs):
        assert all(v == "false" if k != "maxFallHeightNoWater" else v == "0"
                   for k, v in w.settings.items())
        assert kwargs["timeout"] <= 4 and not kwargs["on_defense"]()
        assert w.hits
        if not kwargs["route_guard"](combat.navigation._verified_navigation_state(w.player)):
            return False
        w.moves.append(cell)
        w.change("walk", cell)
        w.player["position"].update(x=cell[0] + .5, z=cell[2] + .5)
        w.player["block_position"].update(zip("xyz", cell))
        if not kwargs["route_guard"](combat.navigation._verified_navigation_state(w.player)):
            return False
        if cell != CENTER and w.loot:
            w.pearls += 1
        return True

    monkeypatch.setattr(combat.pearl_shelter, "covered", lambda c, p, *, warped=False:
                        warped and w.cover and combat._cell(w.player) == p == CENTER)
    monkeypatch.setattr(combat.combat_loadout, "equip_best_weapon", lambda *_: True)
    monkeypatch.setattr(combat.combat_telemetry, "record_melee_attack", lambda *_: None)
    monkeypatch.setattr(combat.navigation, "goto", walk)
    monkeypatch.setattr(combat.time, "sleep", lambda _: None)
    w.dispatch = dispatch
    return w


@pytest.mark.parametrize("loot", [True, False])
def test_warped_lure_only_under_cover_and_verify_loot(warped, loot):
    warped.entities = [mob(x=14)]
    warped.loot = loot
    result = combat.engage(warped, mob(x=14), CENTER, warped=True)
    assert result == ("gained" if loot else "confirmed_kill")
    assert warped.looks and len(warped.hits) == 1
    assert warped.moves == [(3, 64, 0), CENTER] and warped.settings == warped.before
    assert warped.pearls == int(loot)


@pytest.mark.parametrize("hazard", [
    dict(biome="minecraft:nether_wastes"), dict(biome="minecraft:crimson_forest"), dict(biome=None),
    dict(dimension="minecraft:overworld"), dict(game_mode="creative"), dict(is_on_ground=False),
    dict(on_fire=True), dict(eyes_in_water=True), dict(fall_distance=.5), dict(velocity=None),
    dict(block_position=dict(x=2, y=64, z=0)), dict(health=12), dict(path_calculating=True)
])
def test_never_attack_outside_supported_stand(warped, hazard):
    warped.player.update(hazard)
    assert combat.engage(warped, mob(), CENTER, warped=True) == "unsafe"
    assert not warped.looks and not warped.hits and not warped.moves


@pytest.mark.parametrize("cell,block", [
    ((4, 63, 1), None), ((1, 63, 0), "minecraft:magma_block"), ((3, 64, 1), "minecraft:lava"),
    ((1, 64, 0), "minecraft:fire"), ((1, 64, -1), "minecraft:soul_fire"),
    ((2, 65, 0), "minecraft:netherrack"), ((3, 66, 0), "minecraft:lava"),
])
def test_lava_fire_edges_or_obstructions_block_loot_walk(warped, cell, block):
    if block is None:
        del warped.blocks[cell]
    else:
        warped.blocks[cell] = block
    assert combat.engage(warped, mob(), CENTER, warped=True) == "confirmed_kill"
    assert not warped.moves and not warped.pearls


@pytest.mark.parametrize("change", ["biome", "new_lava", "aggressor", "fall"])
def test_walk_aborts_on_local_change(warped, change):
    def changed(route, params):
        if route == "walk":
            if change == "biome":
                warped.player["biome"] = "minecraft:nether_wastes"
            elif change == "new_lava":
                warped.blocks[3, 64, 0] = "minecraft:lava"
            elif change == "aggressor":
                warped.entities.append(mob("minecraft:blaze", eid=3))
            else:
                warped.player["is_on_ground"] = False

    warped.change = changed
    assert combat.engage(warped, mob(), CENTER, warped=True) == "unsafe"
    assert warped.moves == [(3, 64, 0)] and not warped.pearls
    assert warped.settings == warped.before


def test_warped_is_opt_in_and_requires_cover(warped):
    assert combat.engage(warped, mob(), CENTER) == "unsafe"
    warped.cover = False
    assert combat.engage(warped, mob(), CENTER, warped=True) == "unsafe"
    assert not warped.moves and not warped.hits


def test_cover_lost_before_loot_departure(warped):
    def changed(route, params):
        if route == "settings":
            warped.cover = False

    warped.change = changed
    assert combat.engage(warped, mob(), CENTER, warped=True) == "unsafe"
    assert not warped.moves and warped.settings == warped.before


def test_unavailable_water_bucket_guard_refuses_walk(warped):
    warped.settings["allowWaterBucketFall"] = "unknown"
    assert combat.engage(warped, mob(), CENTER, warped=True) == "unverified"
    assert not warped.moves
    assert warped.settings["allowBreak"] == warped.settings["allowPlace"] == "true"


def test_no_warped_pursuit_or_out_of_reach_attack(warped):
    warped.entities = [mob(x=15)]
    original = warped.dispatch

    def distant(route, params):
        result = original(route, params)
        if route == "look_at":
            warped.entities = [mob(x=15)]
        return result

    warped.dispatch = distant
    assert combat.engage(warped, mob(x=15), CENTER, warped=True) == "timeout"
    assert len(warped.looks) == 4 and not warped.hits and not warped.moves
