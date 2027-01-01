"""The blueprint builder and its first blueprint, the furnace bank."""

from types import SimpleNamespace
import time

import pytest

from baritone_client.automator import animal_pen, armor_recovery, blueprint, furnace_bank, iron_stockpile, storehouse
from baritone_client.automator.adaptive_scheduler import GameSignals
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.common import base, build_safety, home_respawn, house_clearing, inventory, navigation, resources
from tests.test_furnace_tending import COAL, GOLD, INGOT, RAW, Kitchen

HOUSE = (100, 64, 100)  # placeholder starter-house origin
ANCHOR = (103, 65, 103)
GROUND_Y = 64
GRASS, AIR, COBBLE, FURNACE = "minecraft:grass_block", "minecraft:air", "minecraft:cobblestone", "minecraft:furnace"


def _state(**custom):
    house = {"origin": list(HOUSE), "repaired": True, "structure_checked_at": time.time()}
    return SimpleNamespace(custom_data={"structures": {"starter_house": house},
                                        "base_location": list(ANCHOR), **custom})


def _voxels(ground=None, extra=None, center=(103, 65, 98), radius=24):
    ground = ground or {}
    cx, _cy, cz = center
    voxels = [{"x": x, "y": ground.get((x, z), GROUND_Y), "z": z, "id": GRASS}
              for x in range(cx - radius, cx + radius + 1) for z in range(cz - radius, cz + radius + 1)]
    voxels += [{"x": x, "y": y, "z": z, "id": block} for (x, y, z), block in (extra or {}).items()]
    return voxels


def _site(ground=None, extra=None, **kwargs):
    kwargs.setdefault("keep_out", blueprint.keep_out_of(_state(), HOUSE, furnace_bank.KEY))
    return blueprint.find_site(furnace_bank.BANK, _voxels(ground, extra), (103, 65, 98), anchor=ANCHOR, **kwargs)


def _columns(origin):
    return {(origin[0] + dx, origin[2] + dz) for dx in range(furnace_bank.BANK.width)
            for dz in range(furnace_bank.BANK.depth)}


# --- the blueprint ------------------------------------------------------------------

def test_one_stand_reaches_every_furnace():
    origin = (0, 64, 0)
    stand = furnace_bank.stand(origin)
    cells = furnace_bank.furnaces(origin)
    assert len(cells) == furnace_bank.FURNACES
    assert all(storehouse.works_from(stand, cell) for cell in cells)
    assert stand[1] == origin[1] + 1 and (stand[0] - origin[0], stand[2] - origin[2]) in {
        (dx, dz) for dx in range(furnace_bank.BANK.width) for dz in range(furnace_bank.BANK.depth)}


def test_every_blueprint_block_stands_on_its_floor():
    bank = furnace_bank.BANK
    assert all(0 <= dx < bank.width and 0 <= dz < bank.depth and 1 <= dy <= bank.height
               for dx, dy, dz, _block in bank.blocks)
    assert 0 <= bank.approach_dx < bank.width


# --- site ----------------------------------------------------------------------------

def test_a_flat_site_near_home_clear_of_the_house():
    origin, low, high = _site()
    assert (low, high) == ((), ())
    assert origin[1] == GROUND_Y
    house = {(HOUSE[0] + dx, HOUSE[2] + dz) for dx in range(-3, 10) for dz in range(-5, 10)}
    assert not _columns(origin) & house
    mid = (origin[0] + 2.5, origin[2] + 1)
    assert ((mid[0] - ANCHOR[0]) ** 2 + (mid[1] - ANCHOR[2]) ** 2) ** 0.5 <= blueprint.MAX_FROM_HOME


def test_the_site_keeps_clear_of_the_pen_and_other_blueprints():
    pen_origin = (80, 64, 80)
    state = _state(**{animal_pen.KEY: {"origin": list(pen_origin)}})
    rects = blueprint.keep_out_of(state, HOUSE, furnace_bank.KEY)
    x0, z0, x1, z1 = animal_pen.pen_bounds(state)
    assert (x0 - blueprint.PEN_CLEARANCE, z0 - blueprint.PEN_CLEARANCE,
            x1 + blueprint.PEN_CLEARANCE, z1 + blueprint.PEN_CLEARANCE) in rects
    other = blueprint.Blueprint("test_shed", "shed", 3, 3, 2, 1, (), lambda *_a: 0)
    monkey = pytest.MonkeyPatch()
    monkey.setitem(blueprint.REGISTRY, other.key, other)
    try:
        state.custom_data[furnace_bank.KEY] = {"origin": [90, 64, 120]}
        assert (90, 120, 95, 122) in blueprint.keep_out_of(state, HOUSE, other.key)
        assert (90, 120, 95, 122) not in blueprint.keep_out_of(state, HOUSE, furnace_bank.KEY)
    finally:
        monkey.undo()


def test_the_site_stays_inside_the_base_wall_and_off_base_features():
    origin, _low, _high = _site()
    inside = (origin[0] - 3, origin[2] - 3, origin[0] + 8, origin[2] + 5)
    assert _site(inside=inside)[0] == origin
    assert _site(inside=(origin[0] - 2, origin[2] - 3, origin[0] + 8, origin[2] + 5)) != (origin, (), ())
    moved, _l, _h = _site(keep_clear=[(origin[0] + 2, GROUND_Y + 1, origin[2] + 1)])
    assert moved != origin


def test_a_hillside_is_levelled_by_cut_and_fill():
    ground = {(x, z): GROUND_Y - 1 + x % 3 for x in range(60, 150) for z in range(60, 140)}
    origin, low, high = _site(ground)
    assert low and high
    assert all(y < origin[1] for _x, _z, y in low) and all(y > origin[1] for _x, _z, y in high)


def test_trees_and_water_rule_a_site_out():
    origin, _l, _h = _site()
    trunk = {(origin[0] + 2, GROUND_Y + 1, origin[2] + 1): "minecraft:oak_log"}
    assert _site(extra=trunk)[0] != origin
    water = {(origin[0] + 1, GROUND_Y + 1, origin[2]): "minecraft:water"}
    assert _site(extra=water)[0] != origin


def test_the_plan_digs_top_down_fills_bottom_up_then_floor_then_furnaces():
    cells = blueprint.plan(furnace_bank.BANK, (0, 64, 0), low=[(1, 0, 62)], high=[(2, 0, 66)])
    roles = [role for _cell, role, _block in cells]
    assert roles == sorted(roles, key=["dig", "fill", "floor", "block"].index)
    assert [cell for cell, role, _b in cells if role == "dig"] == [(2, 66, 0), (2, 65, 0)]
    assert [cell for cell, role, _b in cells if role == "fill"] == [(1, 63, 0), (1, 64, 0)]
    assert (1, 64, 0) not in [cell for cell, role, _b in cells if role == "floor"]
    assert [block for _c, role, block in cells if role == "block"] == [FURNACE] * furnace_bank.FURNACES


# --- building ---------------------------------------------------------------------------

class Site:
    """A grass world that takes placements and digs, with a crafting table at home."""

    def __init__(self, monkeypatch, pack=None, home=None, crafts=True):
        self.blocks = {}
        self.pack = {COBBLE: 64, **(pack or {})}
        self.home = dict(home or {})
        self.stood = (103, 65, 98)
        self.crafted = []
        self.placed = []
        self.crafts = crafts
        mp = monkeypatch
        mp.setattr(storehouse, "_get_in_reach", lambda *_a, **_k: True)
        mp.setattr(home_respawn, "withdraw_from_home_containers", self.withdraw)
        mp.setattr(build_safety, "has_build_survival_margin", lambda *_a, **_k: True)
        mp.setattr(base, "robust_place", self.place)
        mp.setattr(house_clearing, "break_house_block", lambda _c, x, y, z, _b: self.blocks.__setitem__((x, y, z), AIR))
        mp.setattr(inventory, "get_inventory", lambda _c: {k: v for k, v in self.pack.items() if v > 0})
        mp.setattr(inventory, "count_item", lambda _c, item: self.pack.get(item, 0))
        mp.setattr(resources, "_craft_with_table", self.craft)
        mp.setattr(navigation, "goto", lambda _c, x, y, z, **_k: self._walk((x, y, z)))
        self.client = SimpleNamespace(transport=SimpleNamespace(dispatch=self.dispatch))

    def _walk(self, cell):
        self.stood = cell
        return True

    def withdraw(self, _client, _state, item, wanted, **_k):
        taken = min(self.home.get(item, 0), max(0, wanted - self.pack.get(item, 0)))
        self.home[item] = self.home.get(item, 0) - taken
        self.pack[item] = self.pack.get(item, 0) + taken

    def block(self, cell):
        return self.blocks.get(cell, GRASS if cell[1] <= GROUND_Y else AIR)

    def dispatch(self, route, payload=None):
        payload = payload or {}
        if route == "get_block":
            return {"id": self.block((payload["x"], payload["y"], payload["z"]))}
        if route == "get_state":
            x, y, z = self.stood
            return {"dimension": "minecraft:overworld", "block_position": {"x": x, "y": y, "z": z}}
        if route == "get_view":
            r = int(payload.get("radius", 5))
            cx, _cy, cz = self.stood
            return {"voxels": [{"x": x, "y": GROUND_Y, "z": z, "id": GRASS}
                               for x in range(cx - r, cx + r + 1) for z in range(cz - r, cz + r + 1)]}
        return {}

    def place(self, _client, x, y, z, item):
        if self.pack.get(item, 0) < 1 or self.block((x, y, z)) != AIR:
            return False
        self.pack[item] -= 1
        self.blocks[(x, y, z)] = item
        self.placed.append(((x, y, z), item))
        return True

    def craft(self, _client, item, qty, **_k):
        self.crafted.append((item, qty, self.stood))
        while self.crafts and item == FURNACE and self.pack.get(FURNACE, 0) < qty and self.pack.get(COBBLE, 0) >= 8:
            self.pack[COBBLE] -= 8
            self.pack[FURNACE] = self.pack.get(FURNACE, 0) + 1
        return self.pack.get(item, 0) >= qty


def _build(site, state, passes=4):
    results = []
    for _ in range(passes):
        results.append(furnace_bank.run_furnace_bank(site.client, state))
        if furnace_bank.built(state):
            break
    return results


def test_the_bank_is_built_with_furnaces_crafted_from_home_cobblestone(monkeypatch):
    site = Site(monkeypatch, pack={COBBLE: 10}, home={COBBLE: 500})
    state = _state()
    results = _build(site, state)
    assert furnace_bank.built(state) and all(ok for ok, *_r in results)
    origin = blueprint.origin_of(state, furnace_bank.KEY)
    assert {cell for cell, item in site.placed if item == FURNACE} == set(furnace_bank.furnaces(origin))
    floor = {(origin[0] + dx, origin[1], origin[2] + dz) for dx in range(6) for dz in range(3)}
    assert all(site.block(cell) != AIR for cell in floor)
    assert site.crafted and all(stood == ANCHOR for _i, _q, stood in site.crafted)  # at the house table
    assert state.custom_data["structures"][furnace_bank.KEY]["origin"] == list(origin)


def test_a_pass_with_no_furnaces_to_place_stops_and_says_so(monkeypatch):
    site = Site(monkeypatch, pack={COBBLE: 18}, crafts=False)
    state = _state()
    ok, detail, _before, _after = furnace_bank.run_furnace_bank(site.client, state)
    assert not furnace_bank.built(state)
    assert "no furnace to place" in detail
    assert state.custom_data[furnace_bank.KEY]["next_check"] > time.time()


def test_no_site_backs_off_a_day(monkeypatch):
    site = Site(monkeypatch)
    monkeypatch.setattr(blueprint, "find_site", lambda *_a, **_k: None)
    state = _state()
    ok, detail, *_ = furnace_bank.run_furnace_bank(site.client, state)
    assert not ok and "no level 6x3 site" in detail
    assert state.custom_data[furnace_bank.KEY]["next_check"] >= time.time() + blueprint.NO_SITE_RETRY_SECONDS - 5


def test_the_pen_reuses_the_shared_fill_helpers():
    assert animal_pen.DIGGABLE_ROCK is blueprint.DIGGABLE_ROCK


# --- tending ------------------------------------------------------------------------------

BANK_ORIGIN = (90, 64, 120)


def _built_state(**extra):
    return _state(**{furnace_bank.KEY: {"origin": list(BANK_ORIGIN), "finished": True, **extra}})


class Bank(Kitchen):
    def __init__(self, monkeypatch, pack=(), stored=None):
        super().__init__(monkeypatch, pack=pack, furnaces={
            pos: {0: None, 1: None, 2: None} for pos in furnace_bank.furnaces(BANK_ORIGIN)})
        self.stored = dict(stored or {})
        self.walked = []
        self.banked = []
        self.position = ANCHOR
        from baritone_client.common import container_reads

        def block(_, x, y, z):
            if (x, y, z) in self.furnaces:
                return FURNACE
            return COBBLE if y == BANK_ORIGIN[1] else AIR

        monkeypatch.setattr(container_reads, "_stand_block", block)
        monkeypatch.setattr(inventory, "count_item", lambda _c, item: self.carried(item))
        monkeypatch.setattr(navigation, "goto", self.walk)
        monkeypatch.setattr(furnace_bank, "_stored", lambda _s, item: self.stored.get(item, 0))
        monkeypatch.setattr(furnace_bank, "_withdraw", self.withdraw)
        monkeypatch.setattr(iron_stockpile, "_bank", lambda _c, _s: self.banked.append(self.carried(INGOT)) or 0)

    def walk(self, client, x, y, z, **kwargs):
        self.position = (x, y, z)
        self.walked.append(self.position)
        return True

    def dispatch(self, route, payload=None):
        if route == "get_state":
            return dict(block_position=dict(zip("xyz", self.position)), dimension="minecraft:overworld",
                        is_dead=False, health=20, food_level=20, is_on_ground=True, is_pathing=False)
        return super().dispatch(route, payload)

    def withdraw(self, _client, _state, item, wanted):
        taken = min(self.stored.get(item, 0), wanted)
        if taken:
            self.stored[item] -= taken
            self._stow([item, taken])


def test_a_visit_loads_each_carried_raw_stack_into_its_own_furnace(monkeypatch):
    bank = Bank(monkeypatch, pack=[(RAW, 30), (GOLD, 12), (COAL, 20)])
    state = _built_state()
    ok, detail, before, after = furnace_bank.tend_bank(bank.client, state, now=1000.0)
    assert ok and (before, after) == (0, 42)
    loads = {pos: furnace[0] for pos, furnace in bank.furnaces.items() if furnace[0]}
    assert sorted(loads.values()) == [[GOLD, 12], [RAW, 30]]
    # Coal for 12 and for 30, less the one each burns as it lights.
    assert sorted(f[1][1] for f in bank.furnaces.values() if f[1]) == [1, 3]
    assert bank.walked[-1] == furnace_bank.stand(BANK_ORIGIN)
    record = state.custom_data[furnace_bank.KEY]
    assert record["next_check"] == 1000.0 + 120.0  # the gold finishes first
    assert "loaded 42" in detail


def test_copper_can_be_taken_from_storage_and_smelted_after_iron(monkeypatch):
    raw, ingot = "minecraft:raw_copper", "minecraft:copper_ingot"
    bank = Bank(monkeypatch, pack=[(RAW, 8), (COAL, 16)], stored={raw: 12})
    state = _built_state()
    ok, _, _, loaded = furnace_bank.tend_bank(bank.client, state, now=1000.0)
    assert ok and loaded == 20 and bank.stored[raw] == 0
    assert [f[0] for f in bank.furnaces.values() if f[0]] == [[RAW, 8], [raw, 12]]
    bank.smelt(120)
    ok, _, _, _ = furnace_bank.tend_bank(bank.client, state, now=1120.0)
    assert ok and bank.carried(ingot) == 12 and bank.banked == [8]


def test_the_booked_visit_collects_ingots_and_banks_the_iron(monkeypatch):
    bank = Bank(monkeypatch, pack=[(RAW, 30), (COAL, 20)])
    state = _built_state()
    furnace_bank.tend_bank(bank.client, state, now=1000.0)
    bank.smelt(300)
    ok, detail, _before, after = furnace_bank.tend_bank(bank.client, state, now=1300.0)
    assert ok and after == 30 and bank.carried(INGOT) == 30
    assert bank.banked == [30]
    assert "collected 30 iron_ingot" in detail
    assert state.custom_data[furnace_bank.KEY]["next_check"] == 1300.0 + furnace_bank.IDLE_TEND_SECONDS


def test_a_furnace_still_smelting_keeps_its_item_and_is_topped_up(monkeypatch):
    bank = Bank(monkeypatch, pack=[(GOLD, 20), (COAL, 20)])
    state = _built_state()
    furnace_bank.tend_bank(bank.client, state, now=1000.0)
    bank.smelt(100)
    bank._stow([RAW, 10])
    bank._stow([GOLD, 5])
    furnace_bank.tend_bank(bank.client, state, now=1100.0)
    held = [f[0] for f in bank.furnaces.values() if f[0]]
    assert sorted(held) == [[GOLD, 15], [RAW, 10]]


def test_raw_iron_and_coal_are_fetched_from_home_when_none_is_carried(monkeypatch):
    bank = Bank(monkeypatch, stored={RAW: 40, COAL: 30})
    state = _built_state()
    ok, *_ = furnace_bank.tend_bank(bank.client, state, now=1000.0)
    assert ok and bank.stored == {RAW: 0, COAL: 30 - furnace_bank.FETCH_FUEL}
    assert [f[0] for f in bank.furnaces.values() if f[0]] == [[RAW, 40]]


def test_a_visit_that_loads_nothing_stalls_the_carried_trigger(monkeypatch):
    bank = Bank(monkeypatch, pack=[(RAW, 30)])  # no fuel anywhere
    state = _built_state()
    ok, detail, *_ = furnace_bank.tend_bank(bank.client, state, now=1000.0)
    assert not ok and "fuel none" in detail
    record = state.custom_data[furnace_bank.KEY]
    assert record["stalled_until"] == 1000.0 + furnace_bank.STALLED_SECONDS
    carrying = _signals(inventory={RAW: 30})
    assert furnace_bank.select_furnace_bank(state, carrying, True, now=1500.0) is None
    assert furnace_bank.select_furnace_bank(state, carrying, True, now=3000.0) is not None


def test_a_trip_leaves_its_raw_iron_in_the_bank(monkeypatch):
    bank = Bank(monkeypatch, pack=[(RAW, 25), (COAL, 10)])
    state = _built_state()
    monkeypatch.setattr(resources, "_smelt_with_furnace",
                        lambda *_a: pytest.fail("a built bank means no standing at a furnace"))
    assert armor_recovery._smelt_raw_iron(bank.client, state, later=True) == 0
    assert [f[0] for f in bank.furnaces.values() if f[0]] == [[RAW, 25]]


def test_without_a_bank_a_trip_still_smelts_at_the_house(monkeypatch):
    bank = Bank(monkeypatch, pack=[(RAW, 25), (COAL, 10)])
    smelted = []
    monkeypatch.setattr(resources, "_smelt_with_furnace", lambda *a: smelted.append(a[1:3]))
    monkeypatch.setattr("baritone_client.common.livestock_food._home_furnace", lambda *_a: (1, 2, 3))
    armor_recovery._smelt_raw_iron(bank.client, _state(), later=True)
    assert smelted == [(INGOT, 25)]


# --- choosing a pass ----------------------------------------------------------------------

def _signals(**overrides):
    values = dict(observed=True, entities_observed=True, dimension="minecraft:overworld", health=20.0,
                  food=20, nearby_hostiles=0, world_time=1000)
    values.update(overrides)
    return GameSignals(**values)


def test_the_bank_is_offered_for_building_then_for_tending():
    pick = furnace_bank.select_furnace_bank(_state(), _signals(), True)
    assert pick.kind is OpportunityKind.FURNACE_BANK and "build" in pick.reason
    state = _built_state(next_check=5000.0)
    assert furnace_bank.select_furnace_bank(state, _signals(), True, now=4000.0) is None
    assert "tend" in furnace_bank.select_furnace_bank(state, _signals(), True, now=5000.0).reason
    carrying = _signals(inventory={RAW: furnace_bank.MIN_LOAD})
    assert furnace_bank.select_furnace_bank(state, carrying, True, now=4000.0) is not None


@pytest.mark.parametrize("signals, ready", [
    (_signals(nearby_hostiles=2), True),
    (_signals(), False),
    (_signals(dimension="minecraft:the_nether"), True),
])
def test_the_bank_waits(signals, ready):
    assert furnace_bank.select_furnace_bank(_state(), signals, ready) is None


def test_the_scheduler_runs_a_bank_pass(monkeypatch):
    from baritone_client.automator.adaptive_scheduler import AdaptiveScheduler
    from baritone_client.automator.local_opportunity import LocalOpportunity

    calls = []
    monkeypatch.setattr(furnace_bank, "run_furnace_bank",
                        lambda client, state: calls.append(state) or (True, "furnace bank: loaded 8", 0, 8))
    state = _state()
    scheduler = AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), state)
    pick = LocalOpportunity(OpportunityKind.FURNACE_BANK, 120, "bank", location=HOUSE)
    result = scheduler.run_local_opportunity(pick)
    assert calls == [state] and result.success and result.detail == "furnace bank: loaded 8"


def test_load_later_reports_only_verified_output_once(monkeypatch):
    from baritone_client import observability

    bank = Bank(monkeypatch, pack=[(RAW, 8), (COAL, 20)])
    events = []
    monkeypatch.setattr(observability, "emit_diagnostic", lambda name, **kw: events.append((name, kw)))
    state = _built_state()
    furnace_bank.load_later(bank.client, state)
    bank.smelt(80)
    furnace_bank.load_later(bank.client, state)
    furnace_bank.load_later(bank.client, state)
    assert [kw for name, kw in events if name == "production_yield"] == [
        {"source": "furnace_bank", "items": {INGOT: 8}}]


def _damaged_bank(monkeypatch):
    from baritone_client.common import combat, container_reads

    bank = Bank(monkeypatch, pack=[(FURNACE, 2), ("minecraft:porkchop", 3), (COAL, 6)])
    cells = furnace_bank.furnaces(BANK_ORIGIN)
    blocks = dict(zip(cells, [FURNACE, "minecraft:torch", AIR, AIR]))
    x, y, z = furnace_bank.stand(BANK_ORIGIN)
    blocks.update({(x, y-1, z): COBBLE, (x, y, z): AIR, (x, y+1, z): AIR})
    blocks.update({(x, y-1, z): "minecraft:stone" for x, y, z in cells})
    monkeypatch.setattr(container_reads, "_stand_block", lambda _, *p: blocks.get(p, ""))
    monkeypatch.setattr(inventory, "select_item", lambda *a, **kw: True)
    monkeypatch.setattr(combat, "scan_for_threats", lambda *a, **kw: [])
    placed = []

    def dispatch(route, payload):
        if route == "get_state":
            return dict(block_position=dict(zip("xyz", furnace_bank.stand(BANK_ORIGIN))),
                        dimension="minecraft:overworld", health=20, food_level=20,
                        is_on_ground=True, is_pathing=False, is_dead=False)
        if route == "place_block":
            pos = tuple(payload[a] for a in "xyz")
            assert payload["expected_item"] == FURNACE and payload["support_face"] == "up"
            assert blocks[pos] == AIR
            placed.append(pos)
            blocks[pos] = FURNACE
            return {}
        return bank.dispatch(route, payload)

    bank.client.transport.dispatch = dispatch
    return bank, cells, blocks, placed


def test_finished_bank_repairs_only_empty_cells_and_collects_small_food_batch(monkeypatch):
    from baritone_client import observability

    bank, cells, blocks, placed = _damaged_bank(monkeypatch)
    events = []
    monkeypatch.setattr(observability, "emit_diagnostic", lambda name, **kw: events.append((name, kw)))
    stale = ",".join(map(str, cells[1]))
    state = _built_state(furnaces={stale: {"item": RAW, "count": 48, "ready_at": 900}})
    ok, detail, _, loaded = furnace_bank.tend_bank(bank.client, state, now=1000)
    assert ok and loaded == 3 and placed == cells[2:][::-1]
    assert stale not in state.custom_data[furnace_bank.KEY]["furnaces"]
    assert blocks[cells[1]] == "minecraft:torch" and "torch" in detail
    assert state.custom_data[furnace_bank.KEY]["next_check"] == 1060
    assert sum(n == "furnace_station" and e["status"] == "repaired" for n, e in events) == 2
    assert not any(n == "production_yield" for n, _ in events)
    bank.smelt(60)
    assert furnace_bank.tend_bank(bank.client, state, now=1060)[0]
    assert bank.carried("minecraft:cooked_porkchop") == 3
    assert [e["items"] for n, e in events if n == "production_yield"] == [{"minecraft:cooked_porkchop": 3}]


def test_unknown_or_unsupported_cells_are_never_repaired(monkeypatch):
    bank, cells, blocks, placed = _damaged_bank(monkeypatch)
    blocks[cells[2]] = ""
    x, y, z = cells[3]
    blocks[x, y-1, z] = AIR
    ok, detail, _, _ = furnace_bank.tend_bank(bank.client, _built_state())
    assert ok and not placed and "unreadable" in detail and "minecraft:air" in detail


def test_threat_stops_placement_and_menu_actions(monkeypatch):
    from baritone_client.common import combat

    bank, cells, blocks, placed = _damaged_bank(monkeypatch)
    monkeypatch.setattr(combat, "scan_for_threats", lambda *a, **kw: [{"type": "zombie"}])
    assert not furnace_bank.tend_bank(bank.client, _built_state())[0]
    assert not placed and not bank.calls


@pytest.mark.parametrize("fault", ["switch", "rejected", "timeout", "fuel_switch"])
def test_unknown_slots_keep_prior_evidence_and_verified_yield_without_stale_fuel(monkeypatch, fault):
    from baritone_client import observability
    from baritone_client.core.exceptions import TransportError

    bank = Bank(monkeypatch, pack=[(RAW, 3), (COAL, 6)])
    cell = furnace_bank.furnaces(BANK_ORIGIN)[0]
    key = ",".join(map(str, cell))
    prior = {"item": RAW, "count": 2, "ready_at": 995}
    state = _built_state(furnaces={key: prior.copy()})
    bank.furnaces[cell] = {0: [RAW, 2], 1: None, 2: [INGOT, 4]}
    events = []
    monkeypatch.setattr(observability, "emit_diagnostic", lambda name, **kw: events.append((name, kw)))
    change = bank._change

    def interrupted(route, payload):
        result = change(route, payload)
        if route == "smelt_items":
            if fault == "switch":
                bank.sync += 1
            elif fault == "timeout":
                raise TransportError("timeout")
            elif fault == "rejected":
                return {"moved": False}
        if fault == "fuel_switch" and payload.get("type") == "PICKUP" and not bank.cursor:
            bank.sync += 1
        return result

    bank._change = interrupted
    ok, detail, _, _ = furnace_bank.tend_bank(bank.client, state, now=1000)
    assert ok and "collected 4 iron_ingot" in detail
    record = state.custom_data[furnace_bank.KEY]
    assert record["furnaces"][key] == {"unverified": True, "last_known": prior, "ready_at": 1060}
    assert record["next_check"] == 1060
    event = next(e for n, e in events if n == "furnace_station" and e["station"] == cell)
    assert event["status"] == "unverified" and event["collected"] == 4 and event["fuelled"] == 0
    if fault != "fuel_switch":
        assert bank.carried(COAL) == 6 and event["loaded"] == 0
    bank._change = change
    furnace_bank.tend_bank(bank.client, state, now=1060)
    assert record["furnaces"][key]["count"] == 5
    assert [e["items"] for n, e in events if n == "production_yield"] == [{INGOT: 4}]


def test_armor_haul_precedes_repeat_descent_but_respects_failed_load():
    state = _built_state(next_check=2000, stalled_until=2000, last_carried_iron=0)
    state.custom_data["pearl_gear_resupply"] = True
    signals = _signals(inventory={RAW: 8}, inventory_observed=True, position=ANCHOR)
    choose = furnace_bank.select_furnace_bank
    assert choose(state, signals, True, now=1000).score > iron_stockpile.IRON_REFILL_SCORE
    assert choose(state, signals, False, now=1000) is None
    state.custom_data[furnace_bank.KEY]["last_carried_iron"] = 8
    assert choose(state, signals, True, now=1000) is None
    assert choose(state, signals, True, now=2100).score > iron_stockpile.IRON_REFILL_SCORE
    state.custom_data["pearl_gear_resupply"] = False
    assert choose(state, signals, True, now=2100).score == furnace_bank.SCORE


def test_due_armor_batch_is_collected_before_refill():
    key = ",".join(map(str, list(furnace_bank.furnaces(BANK_ORIGIN))[0]))
    slots = {key: dict(item=RAW, count=8, ready_at=1080)}
    state = _built_state(next_check=1080, last_tended=1000, furnaces=slots)
    state.custom_data["pearl_gear_resupply"] = True
    signals = _signals(inventory={}, inventory_observed=True, position=ANCHOR)
    choose = furnace_bank.select_furnace_bank
    assert choose(state, signals, True, now=1050) is None
    assert choose(state, signals, True, now=1081).score > iron_stockpile.IRON_REFILL_SCORE
    assert choose(state, signals, True, now=3000).score == furnace_bank.SCORE
