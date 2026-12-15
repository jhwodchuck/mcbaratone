"""The composter: surplus seeds and saplings become bone meal."""

import random
from types import SimpleNamespace

import pytest

from baritone_client.automator import blueprint, composting, furnace_bank, home_works
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.common import inventory, navigation, resources, utility_processing, utility_production
from tests.test_furnace_bank import COBBLE, Site, _signals, _state

SEEDS, CARROT, OAK_SAPLING = "minecraft:wheat_seeds", "minecraft:carrot", "minecraft:oak_sapling"
MEAL, COMPOSTER = composting.BONE_MEAL, composting.COMPOSTER
OAK_PLANKS, OAK_SLAB = "minecraft:oak_planks", "minecraft:oak_slab"
BIRCH_PLANKS, BIRCH_SLAB = "minecraft:birch_planks", "minecraft:birch_slab"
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
    bin_ = Bin(monkeypatch, pack={SEEDS: 64 + 21})
    state = _state(**BUILT)
    ok, detail, *_ = composting.tend(bin_.client, state, now=1000.0)
    assert ok and bin_.pack[SEEDS] == 64 and bin_.composted == [SEEDS] * 21
    assert bin_.pack[MEAL] == 3 and "bone meal +3" in detail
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

def _mock_slab_crafting(monkeypatch, site, crafted):
    slabs = {OAK_SLAB: OAK_PLANKS, BIRCH_SLAB: BIRCH_PLANKS}

    def craft(_c, item, qty, **_k):
        crafted.append((item, qty))
        while site.pack.get(item, 0) < qty:
            if item in slabs:
                plank = slabs[item]
                assert site.pack.get(plank, 0) >= 3
                site.pack[plank] -= 3
                site.pack[item] = site.pack.get(item, 0) + 6
            else:
                assert item == COMPOSTER
                missing = 7
                for slab in slabs:
                    taken = min(missing, site.pack.get(slab, 0))
                    site.pack[slab] = site.pack.get(slab, 0) - taken
                    missing -= taken
                assert not missing
                site.pack[item] = site.pack.get(item, 0) + 1
        return site.pack.get(item, 0) >= qty

    monkeypatch.setattr(resources, "_craft_with_table", craft)

    def gather(*_args):
        pytest.fail("the carried slabs and plank batches already suffice")

    monkeypatch.setattr(inventory, "_ensure_raw_planks", gather)


def test_the_bin_is_built_with_a_composter_crafted_from_slabs(monkeypatch):
    site = Site(monkeypatch, pack={COBBLE: 10, OAK_PLANKS: 6}, home={COBBLE: 100})
    crafted = []
    _mock_slab_crafting(monkeypatch, site, crafted)
    state = _state()
    for _ in range(3):
        composting.run_composting(site.client, state)
        if composting.built(state):
            break
    origin = blueprint.origin_of(state, composting.KEY)
    assert composting.built(state) and crafted == [(OAK_SLAB, 12), (COMPOSTER, 1)]
    assert site.block(composting.bin_cell(origin)) == COMPOSTER


@pytest.mark.parametrize("pack,wanted,expected", [
    ({OAK_SLAB: 4, BIRCH_SLAB: 3}, 1, [(COMPOSTER, 1)]),
    ({OAK_SLAB: 1, BIRCH_PLANKS: 3}, 1, [(BIRCH_SLAB, 6), (COMPOSTER, 1)]),
    ({OAK_PLANKS: 3, BIRCH_PLANKS: 3}, 1, [(BIRCH_SLAB, 6), (OAK_SLAB, 6), (COMPOSTER, 1)]),
    ({COMPOSTER: 1, OAK_SLAB: 2, OAK_PLANKS: 6}, 3, [(OAK_SLAB, 14), (COMPOSTER, 3)]),
])
def test_composter_materials_use_existing_and_mixed_wood(monkeypatch, pack, wanted, expected):
    site = Site(monkeypatch, pack=pack)
    crafted = []
    _mock_slab_crafting(monkeypatch, site, crafted)
    assert composting.supply_composter(site.client, _state(), COMPOSTER, wanted) == wanted
    assert sorted(crafted) == sorted(expected)


def test_composter_prepares_more_planks_if_mixed_stock_cannot_make_a_slab_batch(monkeypatch):
    site = Site(monkeypatch, pack={OAK_PLANKS: 2, BIRCH_PLANKS: 2})
    crafted = []
    _mock_slab_crafting(monkeypatch, site, crafted)
    plank_targets = []

    def prepare(_client, target):
        plank_targets.append(target)
        site.pack[OAK_PLANKS] += 4
        return True

    monkeypatch.setattr(inventory, "_ensure_raw_planks", prepare)
    assert composting.supply_composter(site.client, _state(), COMPOSTER, 1) == 1
    assert plank_targets == [5]
    assert crafted == [(OAK_SLAB, 12), (COMPOSTER, 1)]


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
