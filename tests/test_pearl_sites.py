"""Scouting checks exact bridge evidence without creating movement goals."""

from math import dist

import pytest

from baritone_client.common import pearl_sites as survey
from baritone_client.common.tasks import PlayerDeathDetected

ANCHOR = (-100, 112, 40)


class World:
    def __init__(self):
        self.transport = self
        self.state = dict(dimension=survey.OVERWORLD, biome="minecraft:plains", world_time=6000,
                          position=dict(zip("xyz", ANCHOR)))
        self.calls = []
        self.change = lambda *args: None

    def dispatch(self, route, params):
        self.calls.append(route)
        if route == "get_state":
            return self.state
        if route == "find_blocks":
            center = params["center"]
            x, y, z = (center[k] for k in "xyz")
            data = dict(center=center, complete=True, dimension=self.state["dimension"], found=[
                dict(x=x + dx, y=y, z=z + dz, block=params["blocks"][0])
                for dx in range(-1, 2) for dz in range(-1, 2)
            ])
        else:
            assert route == "get_block"
            floor = survey.FLOORS[self.state["dimension"]][0]
            data = dict(id=floor if params["y"] < ANCHOR[1] else "minecraft:air", loaded=True, block_light=0)
        self.change(route, data, params)
        return data


def test_daylight_shelter_preparation_high_ground_and_new_directions():
    client = World()
    first = survey.sites(client, ANCHOR, set())
    assert len(first) == 3 and dist(ANCHOR, first[0]) <= 12
    assert all(p[1] == 112 for p in first)
    visited = set(first)
    more = survey.sites(client, ANCHOR, visited)
    assert more and all(dist(a, b) > 9 for a in first for b in more)
    assert visited == set(first)


def test_sighting_prioritizes_nearest_site_in_lure_range():
    client = World()
    mob = (-71, 112, 40)
    sites = survey.sites(client, ANCHOR, set(), target=mob)
    assert sites and 8 <= dist(mob, sites[0]) <= 25 and dist(ANCHOR, sites[0]) <= 12


def test_excludes_home_and_known_drowning_spots():
    client = World()
    client._protected_home_anchor = ANCHOR
    first = survey.sites(client, ANCHOR, set())
    assert first and all(dist(p, ANCHOR) > 27 for p in first)
    client._drowning_hazards = [first[0]]
    assert first[0] not in survey.sites(client, ANCHOR, set())


def test_warped_forest_only_and_no_overworld_home_in_nether():
    client = World()
    client._protected_home_anchor = ANCHOR
    client.state.update(dimension=survey.NETHER, biome="minecraft:nether_wastes")
    assert not survey.sites(client, ANCHOR, set())
    client.state.update(biome="minecraft:warped_forest")
    assert survey.sites(client, ANCHOR, set())


@pytest.mark.parametrize("fault", ["unloaded", "light", "missing_light", "ceiling", "cliff", "lava", "partial"])
def test_refuse_unsafe_or_incomplete_evidence_with_fixed_read_cap(fault):
    client = World()

    def change(route, data, params):
        if route == "find_blocks":
            if fault == "partial":
                data["complete"] = False
            if fault == "cliff":
                data["found"].pop()
        elif fault == "unloaded":
            data["loaded"] = False
        elif fault == "light":
            data["block_light"] = 2
        elif fault == "missing_light":
            del data["block_light"]
        elif fault == "ceiling" and params["y"] == ANCHOR[1] + 2:
            data["id"] = "minecraft:stone"
        elif fault == "lava" and client.calls[-6:].count("get_block") >= 5:
            data["id"] = "minecraft:lava"

    client.change = change
    assert not survey.sites(client, ANCHOR, set())
    assert len(client.calls) <= 55


def test_does_not_swallow_death():
    def stop(*args):
        raise PlayerDeathDetected("interrupted")

    client = World()
    client.change = stop
    with pytest.raises(PlayerDeathDetected):
        survey.sites(client, ANCHOR, set())

@pytest.mark.parametrize("offset", [-12, 12])
def test_surface_scan_works_from_pillar_or_hollow(offset):
    client = World()
    anchor = (ANCHOR[0], ANCHOR[1] - offset, ANCHOR[2])

    def terrain(route, data, params):
        if route == "find_blocks":
            for cell in data["found"]:
                cell["y"] += offset

    client.change = terrain
    found = survey.sites(client, anchor, set())
    assert found and all(site[1] == ANCHOR[1] for site in found)


def test_prefer_clear_pad_with_scaffold_support():
    client = World()

    def terrain(route, data, params):
        if route == "find_blocks":
            center = data["center"]
            for i, j in survey.PAD:
                data["found"].append(dict(x=center["x"] + 5 + i, y=center["y"], z=center["z"] + j,
                                          block="minecraft:grass_block"))

    client.change = terrain
    selected = survey.sites(client, ANCHOR, set())
    assert selected and all(abs(site[0] - ANCHOR[0]) in (2, 12, 5, 15) for site in selected)


def test_barren_sector_rotates_without_claiming_a_visit():
    client = World()
    scans = []
    visited = set()

    def barren(route, data, params):
        scans.append(params["center"])
        data["found"] = []

    client.change = barren
    assert not survey.sites(client, ANCHOR, visited)
    first = list(scans)
    scans.clear()
    assert not survey.sites(client, ANCHOR, visited)
    assert scans and all(center not in first for center in scans) and not visited


@pytest.mark.parametrize("plant", ["minecraft:short_grass", "minecraft:tall_grass"])
def test_outer_pad_near_previous_visit_and_only_short_grass_is_trimmable(plant):
    client = World()
    pad = (ANCHOR[0] + 19, ANCHOR[1], ANCHOR[2] + 7)

    def terrain(route, data, params):
        if route == "find_blocks" and params["center"]["x"] == pad[0] - 12 and params["center"]["z"] == pad[2]:
            data["found"].extend(dict(x=pad[0] + i, y=pad[1] - 1, z=pad[2] + j,
                                      block="minecraft:grass_block") for i, j in survey.PAD)
            data["found"].append(dict(x=pad[0] + 1, y=pad[1], z=pad[2], block=plant))
        if route == "get_block" and tuple(params[k] for k in "xyz") == (pad[0] + 1, pad[1], pad[2]):
            data["id"] = plant

    client.change = terrain
    visited = {(pad[0] - 1, pad[1], pad[2])}
    options = survey.sites(client, ANCHOR, visited)
    assert (options[0] == pad) == (plant == "minecraft:short_grass")
    assert pad not in survey.sites(client, ANCHOR, visited | {pad})
