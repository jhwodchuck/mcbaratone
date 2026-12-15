"""The composter: surplus seeds and saplings become bone meal."""

import random
from types import SimpleNamespace

import pytest

from baritone_client.automator import blueprint, composting, furnace_bank, home_works, machine_materials
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.common import inventory, navigation, utility_processing, utility_production
from tests.test_machine_materials import STATE, home as crafting_home
from tests.test_furnace_bank import COBBLE, Site, _signals, _state

SEEDS, CARROT, OAK_SAPLING = "minecraft:wheat_seeds", "minecraft:carrot", "minecraft:oak_sapling"
MEAL, COMPOSTER = composting.BONE_MEAL, composting.COMPOSTER
OAK_PLANKS, OAK_SLAB = "minecraft:oak_planks", "minecraft:oak_slab"
BIN_ORIGIN = (90, 64, 110)
BUILT = {composting.KEY: {"origin": list(BIN_ORIGIN), "finished": True}}


class Bin:
    """A composter that rises one level per accepted item and gives bone meal at 8."""

    def __init__(self, monkeypatch, pack=None, stored=None, home=None, odds=1.0):
        self.pack = dict(pack or {})
        self.stored = dict(stored or {})
        self.home = dict(home or {})
        self.level = 0
        self.odds = odds
        self.held = None
        self.stood = None
        self.composted = []
        self.random = random.Random(4)
        mp = monkeypatch
        mp.setattr(inventory, "count_item", lambda _c, item: self.pack.get(item, 0))
        mp.setattr(inventory, "select_item", self.select)
        mp.setattr(furnace_bank, "_stored", lambda _s, item: self.stored.get(item, 0))
        mp.setattr(blueprint, "stock", self.stock)
        mp.setattr(navigation, "goto", lambda _c, *cell, **_k: setattr(self, "stood", cell) or True)
        mp.setattr(utility_processing, "compost_item", self.compost)
        mp.setattr(utility_processing, "extract_compost", self.extract)
        mp.setattr(utility_production, "_select_empty_hand", lambda _c: setattr(self, "held", None))
        mp.setattr(composting.time, "sleep", lambda _s: self.ripen())
        self.client = SimpleNamespace()

    def stock(self, _client, _state, item, wanted, _label=""):
        taken = min(self.home.get(item, 0), max(0, wanted - self.pack.get(item, 0)))
        self.home[item] = self.home.get(item, 0) - taken
        self.stored[item] = self.stored.get(item, 0) - taken
        self.pack[item] = self.pack.get(item, 0) + taken
        return self.pack.get(item, 0)

    def select(self, _c, item, **_k):
        if self.pack.get(item, 0) <= 0:
            return False
        self.held = item
        return True

    def ripen(self):
        if self.level == 7:
            self.level = 8

    def compost(self, _c, cell, item):
        assert cell == composting.bin_cell(BIN_ORIGIN) and self.held == item
        if self.level == 7:
            return {"ok": False, "status": "needs_maturation", "level": 7}
        if self.level == 8:
            return {"ok": False, "status": "ready_for_extraction", "level": 8}
        self.pack[item] -= 1
        self.composted.append(item)
        if self.random.random() < self.odds:
            self.level += 1
            return {"ok": True, "status": "composted", "level": self.level}
        return {"ok": False, "status": "compost_failed_or_unobserved", "level": self.level}

    def extract(self, _c, cell):
        if self.level != 8 or self.held is not None:
            return {"ok": False, "status": "not_ready"}
        self.level = 0
        self.pack[MEAL] = self.pack.get(MEAL, 0) + 1
        return {"ok": True, "status": "composter_emptied"}


def test_surplus_seeds_become_bone_meal_and_the_keep_is_left(monkeypatch):
    events = []
    monkeypatch.setattr(composting, "emit_diagnostic", lambda event, **kw: events.append((event, kw)))
    bin_ = Bin(monkeypatch, pack={SEEDS: 64 + 21, MEAL: 2})
    state = _state(**BUILT)
    ok, detail, *_ = composting.tend(bin_.client, state, now=1000.0)
    assert ok and bin_.pack[SEEDS] == 64 and bin_.composted == [SEEDS] * 21
    assert events == [("production_yield", {"source": "composting", "items": {MEAL: 3}})]
    assert bin_.pack[MEAL] == 5 and "bone meal +3" in detail
    assert bin_.stood == composting.stand(BIN_ORIGIN)


def test_a_failed_level_still_uses_the_item(monkeypatch):
    bin_ = Bin(monkeypatch, pack={SEEDS: 64 + 30}, odds=0.3)
    composting.tend(bin_.client, _state(**BUILT), now=1000.0)
    assert bin_.pack[SEEDS] == 64 and len(bin_.composted) == 30


def test_stored_surplus_is_fetched_and_one_visit_is_bounded(monkeypatch):
    bin_ = Bin(monkeypatch, stored={CARROT: 1024 + 500}, home={CARROT: 1024 + 500})
    state = _state(**BUILT)
    composting.tend(bin_.client, state, now=1000.0)
    assert len(bin_.composted) == composting.MAX_ITEMS
    assert state.custom_data[composting.KEY]["next_check"] == 1000.0 + composting.AGAIN_SECONDS


def test_seeds_go_before_saplings_and_carrots(monkeypatch):
    bin_ = Bin(monkeypatch, pack={CARROT: 1024 + 5, OAK_SAPLING: 32 + 5, SEEDS: 64 + 5})
    composting.tend(bin_.client, _state(**BUILT), now=1000.0)
    assert bin_.composted == [SEEDS] * 5 + [OAK_SAPLING] * 5 + [CARROT] * 5


def test_a_bin_that_will_not_empty_stops_the_visit(monkeypatch):
    bin_ = Bin(monkeypatch, pack={SEEDS: 64 + 20})
    monkeypatch.setattr(utility_processing, "extract_compost", lambda *_a: {"ok": False, "status": "x"})
    state = _state(**BUILT)
    ok, detail, *_ = composting.tend(bin_.client, state, now=1000.0)
    assert "could not be emptied" in detail and len(bin_.composted) == 7
    assert state.custom_data[composting.KEY]["next_check"] == 1000.0 + composting.CHECK_SECONDS


# --- building -------------------------------------------------------------------------

def test_the_bin_is_built_with_a_composter_crafted_from_slabs(monkeypatch):
    site = Site(monkeypatch, pack={COBBLE: 10, OAK_PLANKS: 6}, home={COBBLE: 100})
    crafted = []

    def supply(_client, _state, needed):
        from collections import Counter

        pulls, plan = machine_materials._plan(Counter(site.pack), needed, {})
        assert not pulls
        for item, cells, qty in plan:
            crafted.append(item)
            for ingredient, _ in cells:
                site.pack[ingredient] -= 1
                assert site.pack[ingredient] >= 0
            site.pack[item] = site.pack.get(item, 0) + qty
        return site.pack.get(COMPOSTER) == 1

    monkeypatch.setattr(machine_materials, "supply", supply)
    state = _state()
    for _ in range(3):
        composting.run_composting(site.client, state)
        if composting.built(state):
            break
    origin = blueprint.origin_of(state, composting.KEY)
    assert composting.built(state) and crafted == [OAK_SLAB, OAK_SLAB, COMPOSTER]
    assert site.pack[OAK_SLAB] == 5
    assert site.block(composting.bin_cell(origin)) == COMPOSTER


@pytest.mark.parametrize("issue", [None, "false_success", "locked"])
def test_composter_uses_verified_birch_slab_batches(monkeypatch, crafting_home, issue):
    client = crafting_home
    planks, slab = "minecraft:birch_planks", "minecraft:birch_slab"
    client.add(planks, 6)
    client.issue = issue
    dispatch = client.dispatch

    def observe(route, params, **kwargs):
        if route == "place_recipe":
            is_slab = params["expected_output"] == slab
            assert params["expected_count"] == (6 if is_slab else 1)
            assert params["placements"] == [
                {"selector": planks if is_slab else slab, "grid_slot": i}
                for i in ([1, 2, 3] if is_slab else [1, 3, 4, 6, 7, 8, 9])
            ]
        return dispatch(route, params, **kwargs)

    monkeypatch.setattr(client, "dispatch", observe)
    monkeypatch.setattr(inventory, "count_item", lambda c, item: machine_materials._counts(c.pack)[item])
    result = composting.supply_composter(client, STATE, COMPOSTER, 1)
    assert not client.sync
    if issue:
        assert result == 0 and client.actions == [slab]
    else:
        assert result == 1 and client.actions == [slab, slab, COMPOSTER]
        assert inventory.count_item(client, slab) == 5
        assert composting.supply_composter(client, STATE, COMPOSTER, 1) == 1
        assert client.actions == [slab, slab, COMPOSTER]


# --- choosing a pass -----------------------------------------------------------------

def test_offered_once_surplus_builds_up(monkeypatch):
    monkeypatch.setattr(furnace_bank, "_stored", lambda _s, item: 60 if item == SEEDS else 0)
    assert composting.select_composting(_state(), _signals(inventory={SEEDS: 10}), True) is None
    pick = composting.select_composting(_state(), _signals(inventory={SEEDS: 30}), True)
    assert pick.kind is OpportunityKind.COMPOSTING and "build" in pick.reason
    assert "compost 26" in composting.select_composting(_state(**BUILT), _signals(inventory={SEEDS: 30}), True).reason


@pytest.mark.parametrize("ready, signals", [(False, _signals(inventory={SEEDS: 200})),
                                            (True, _signals(inventory={SEEDS: 200}, nearby_hostiles=2))])
def test_not_offered(monkeypatch, ready, signals):
    monkeypatch.setattr(furnace_bank, "_stored", lambda _s, _item: 0)
    assert composting.select_composting(_state(), signals, ready) is None


def test_home_works_includes_the_composter():
    assert OpportunityKind.COMPOSTING in home_works.KINDS


def test_a_big_carried_surplus_is_composted_a_visit_at_a_time(monkeypatch):
    bin_ = Bin(monkeypatch, pack={SEEDS: 64 + 200})
    composting.tend(bin_.client, _state(**BUILT), now=1000.0)
    assert len(bin_.composted) == composting.MAX_ITEMS
