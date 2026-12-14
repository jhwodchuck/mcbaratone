"""Machines enabled without an origin choose and prepare their own site."""

import json
import time
from types import SimpleNamespace as NS

import pytest

from baritone_client.automator import (blueprint, cane_machine, crafter_machine, home_works, machine_config,
                                       machine_sites as sites)
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.common import farming
from tests.test_furnace_bank import AIR, COBBLE, GROUND_Y, Site, _signals, _state

PLANT, WATER = "minecraft:short_grass", "minecraft:water"


class Yard(Site):
    """A grass world under a meadow of short grass; water can be poured."""

    def __init__(self, monkeypatch, pour=True, **kwargs):
        super().__init__(monkeypatch, **kwargs)
        self.poured = []
        for x in range(103 - 30, 103 + 31):
            for z in range(98 - 30, 98 + 31):
                self.blocks[(x, GROUND_Y + 1, z)] = PLANT
        self.pour = pour
        monkeypatch.setattr(farming, "ensure_farm_water", self.water)

    def water(self, _client, x, y, z, _state=None, *, size=5):
        self.poured.append(((x, y, z), size))
        if self.pour:
            self.blocks[(x, y, z)] = WATER
        return self.pour


def _enabled(**machines):
    return _state(**{key: {"enabled": True, **extra} for key, extra in machines.items()})


def _prepare(yard, state, key, passes=8):
    for _ in range(passes):
        ok, detail, *_ = sites.prepare(yard.client, state, key)
        if "origin" in state.custom_data[key] or not ok:
            return ok, detail
    return ok, detail


# --- the site shapes match each machine's own survey ----------------------------------

def test_the_site_floors_are_what_each_machine_accepts():
    assert sites.CANE_SOIL == cane_machine.SOIL and sites.CANE_FLOOR == cane_machine.FLOOR
    assert sites.CRAFTER_FLOOR == crafter_machine.FLOOR


def test_the_cane_pad_covers_the_machine_its_chest_row_and_the_water_wall():
    origin = (0, 64, 0)
    cane = sites._at(origin, sites.CANE_AT)
    floor = {(x - cane[0], z - cane[2]) for x, y, z in blueprint.cells_of(sites.CANE_SITE, origin) if y == 64}
    assert floor == {(dx, dz) for dx in range(-1, 3) for dz in range(-3, 4)}
    assert sites._at(origin, sites.WATER_AT) == (cane[0] + 1, cane[1], cane[2])
    cleared = {cell for cell, role, _b in blueprint.plan(sites.CANE_SITE, origin) if role == "clear"}
    assert (cane[0], 64 + 4, cane[2] + 3) in cleared  # head room over the rear stance
    assert len(cleared) == 4 * 7 * 4


def test_the_crafter_stands_in_the_middle_of_its_floor_one_block_up():
    origin = (0, 64, 0)
    assert sites._at(origin, sites.CRAFTER_AT) == (2, 65, 2)
    cleared = {cell for cell, role, _b in blueprint.plan(sites.CRAFTER_SITE, origin) if role == "clear"}
    assert cleared == {(x, y, z) for x in range(5) for y in range(65, 68) for z in range(5)}


def test_a_plant_is_not_cleared_but_air_is():
    assert not blueprint.matches(PLANT, "clear", "") and blueprint.matches(AIR, "clear", "")
    assert blueprint.matches(PLANT, "dig", "")  # an ordinary build leaves plants be


def test_a_machine_does_not_keep_out_of_its_own_site_but_others_do():
    state = _state(cane_site={"origin": [0, 64, 0]})
    assert blueprint.keep_out_of(state, (100, 64, 100), "cane_machine") == blueprint.keep_out_of(
        _state(), (100, 64, 100), "cane_machine")
    assert (0, 0, 3, 6) in blueprint.keep_out_of(state, (100, 64, 100), "crafter_machine")


# --- preparing a site --------------------------------------------------------------------

def test_the_cane_site_is_levelled_cleared_watered_and_handed_to_the_machine(monkeypatch):
    yard = Yard(monkeypatch, home={COBBLE: 200})
    state = _enabled(cane_machine={})
    ok, detail = _prepare(yard, state, "cane_machine")
    origin = blueprint.origin_of(state, "cane_site")
    cane = sites._at(origin, sites.CANE_AT)
    assert ok and state.custom_data["cane_machine"]["origin"] == list(cane) and "ready" in detail
    assert yard.poured == [(sites._at(origin, sites.WATER_AT), 1)]
    assert all(yard.block((x, y + 1, z)) == AIR for x, y, z in blueprint.cells_of(sites.CANE_SITE, origin))
    assert cane_machine._site(state) == cane  # the machine accepts the site it was given


def test_the_crafter_site_is_handed_over_without_water(monkeypatch):
    yard = Yard(monkeypatch, home={COBBLE: 200})
    state = _enabled(crafter_machine={"recipe": "iron_ingot"})
    ok, _detail = _prepare(yard, state, "crafter_machine")
    origin = blueprint.origin_of(state, "crafter_site")
    assert ok and yard.poured == []
    assert crafter_machine._site(state)[0] == sites._at(origin, sites.CRAFTER_AT)


def test_two_machines_get_separate_sites(monkeypatch):
    yard = Yard(monkeypatch, home={COBBLE: 400})
    state = _enabled(cane_machine={}, crafter_machine={"recipe": "iron_ingot"})
    _prepare(yard, state, "cane_machine")
    _prepare(yard, state, "crafter_machine")
    assert cane_machine._site(state) and crafter_machine._site(state)
    cane, crafter = (blueprint.origin_of(state, key) for key in ("cane_site", "crafter_site"))
    assert cane[0] + 3 < crafter[0] or crafter[0] + 4 < cane[0] or cane[2] + 6 < crafter[2] or crafter[2] + 4 < cane[2]


def test_water_that_will_not_pour_leaves_the_machine_without_a_site(monkeypatch):
    yard = Yard(monkeypatch, pour=False, home={COBBLE: 200})
    state = _enabled(cane_machine={})
    ok, detail = _prepare(yard, state, "cane_machine")
    assert not ok and "water" in detail and "origin" not in state.custom_data["cane_machine"]
    assert state.custom_data["cane_site"]["next_check"] >= time.time() + sites.FAIL_RETRY_SECONDS - 5


def test_sites_stay_clear_of_farm_plots(monkeypatch):
    plain = _enabled(cane_machine={})
    _prepare(Yard(monkeypatch, home={COBBLE: 200}), plain, "cane_machine")
    farm = plain.custom_data["cane_machine"]["origin"]  # put a wheat farm right where the pad went
    state = _enabled(cane_machine={}, wheat_farm={"origin": farm})
    _prepare(Yard(monkeypatch, home={COBBLE: 200}), state, "cane_machine")
    x, _y, z = blueprint.origin_of(state, "cane_site")
    assert x + 3 < farm[0] - 4 or x > farm[0] + 4 or z + 6 < farm[2] - 4 or z > farm[2] + 4
    assert cane_machine._site(state) is not None


def test_a_site_stays_close_enough_for_the_machine_to_accept_it():
    from dataclasses import replace
    from tests.test_furnace_bank import ANCHOR, _voxels

    center = (103, 65, 103)
    voxels = _voxels(center=center, radius=32)
    taken = [(60, 60, 115, 150), (60, 60, 150, 113)]  # free ground only 23 m out, to the south-east
    assert blueprint.find_site(sites.CANE_SITE, voxels, center, anchor=ANCHOR, keep_out=taken) is None
    farther = replace(sites.CANE_SITE, max_from_home=blueprint.MAX_FROM_HOME)
    assert blueprint.find_site(farther, voxels, center, anchor=ANCHOR, keep_out=taken) is not None


# --- choosing a pass ------------------------------------------------------------------------

def test_offered_only_for_an_enabled_machine_with_no_origin():
    assert sites.select_machine_site(_state(), _signals(), True) is None
    pick = sites.select_machine_site(_enabled(cane_machine={}), _signals(), True)
    assert pick.kind is OpportunityKind.MACHINE_SITE and "cane_machine" in pick.reason
    assert sites.select_machine_site(_enabled(cane_machine={"origin": [1, 64, 1]}), _signals(), True) is None
    assert sites.select_machine_site(_enabled(cane_machine={}), _signals(), False) is None
    assert sites.select_machine_site(_enabled(cane_machine={}), _signals(nearby_hostiles=2), True) is None
    assert sites.select_machine_site(_enabled(cane_machine={}, cane_site={"next_check": time.time() + 600}),
                                     _signals(), True) is None


def test_home_works_offers_and_runs_the_site_pass():
    assert OpportunityKind.MACHINE_SITE in home_works.KINDS
    picks = home_works.select(_enabled(crafter_machine={"recipe": "iron_ingot"}), _signals(), lambda *_a: True)
    assert [pick.kind for pick in picks if pick.kind is OpportunityKind.MACHINE_SITE] == [OpportunityKind.MACHINE_SITE]


# --- settings --------------------------------------------------------------------------------

@pytest.fixture
def checkpoint(tmp_path):
    return NS(checkpoint_dir=tmp_path, custom_data={"base_location": [0, 65, 0],
                                                    "structures": {"starter_house": {"origin": [0, 65, 0]}}})


def _activate(checkpoint, **values):
    raw = {"world_signature": "w", **values}
    (checkpoint.checkpoint_dir / "home_machines.json").write_text(json.dumps(raw), encoding="utf-8")
    machine_config.configure_machines(checkpoint, NS(stable_hash="w", strength="strong"))


def test_machines_can_be_enabled_without_an_origin_and_keep_the_one_chosen(checkpoint):
    _activate(checkpoint, cane_machine={"enabled": True}, crafter_machine={"enabled": True, "recipe": "hay_block"})
    data = checkpoint.custom_data
    assert data["cane_machine"] == {"enabled": True} and data["crafter_machine"]["enabled"] is True
    data["cane_machine"]["origin"] = [10, 65, 10]  # chosen by the site pass
    checkpoint.custom_data = machine_config.checkpoint_data(data)
    _activate(checkpoint, cane_machine={"enabled": True})
    assert checkpoint.custom_data["cane_machine"] == {"enabled": True, "origin": [10, 65, 10]}


def test_a_named_origin_still_may_not_move_a_chosen_site(checkpoint):
    checkpoint.custom_data["cane_machine"] = {"enabled": False, "origin": [10, 65, 10]}
    _activate(checkpoint, cane_machine={"enabled": True, "origin": [20, 65, 20]})
    assert checkpoint.custom_data["cane_machine"]["enabled"] is False
