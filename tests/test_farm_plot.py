"""The walled farm plot: a blueprint the crop job keeps harvesting."""

from dataclasses import replace
from types import SimpleNamespace
import time

from baritone_client.automator import adaptive_scheduler as adaptive, base_lighting, blueprint, farm_plot, home_works
from baritone_client.automator.adaptive_scheduler import AdaptiveScheduler
from baritone_client.automator.local_opportunity import LocalOpportunity, OpportunityKind
from baritone_client.common import farming
from baritone_client.automator import storehouse
from tests.test_furnace_bank import AIR, ANCHOR, COBBLE, GRASS, HOUSE, Site, _signals, _state, _voxels

DIRT, TORCH, WATER = "minecraft:dirt", "minecraft:torch", "minecraft:water"
FARMLAND, WHEAT = "minecraft:farmland", "minecraft:wheat"


def _cells(origin, block):
    return set(blueprint.cells_of(farm_plot.PLOT, origin, block))


# --- the blueprint ------------------------------------------------------------------

def test_a_nine_by_nine_bed_in_a_flush_cobblestone_ring_with_lit_corner_posts():
    origin = (0, 64, 0)
    soil = _cells(origin, farm_plot.SOIL)
    assert soil == {(x, 64, z) for x in range(1, 10) for z in range(1, 10)}
    ring = _cells(origin, COBBLE)
    assert {cell for cell in ring if cell[1] == 64} == {
        (x, 64, z) for x in range(11) for z in range(11) if x in (0, 10) or z in (0, 10)}
    corners = {(0, 0), (0, 10), (10, 0), (10, 10)}
    assert {(x, z) for x, y, z in ring if y == 65} == corners
    assert {(x, z) for x, y, z in _cells(origin, TORCH)} == corners and {y for _x, y, _z in _cells(origin, TORCH)} == {66}
    assert farm_plot.center(origin) == (5, 64, 5) and farm_plot.center(origin) in soil


def test_the_plot_lays_its_own_floor_and_fills_only_below_it():
    origin = (0, 64, 0)
    cells = blueprint.plan(farm_plot.PLOT, origin, low=[(3, 3, 62)], high=[(4, 4, 66)])
    roles = {}
    for cell, role, block in cells:
        roles.setdefault(cell, []).append((role, block))
    assert not [cell for cell, role, _b in cells if role == "floor"]
    assert roles[(3, 63, 3)] == [("fill", "")] and roles[(3, 64, 3)] == [("block", DIRT)]
    assert [cell for cell, role, _b in cells if role == "dig"] == [(4, 66, 4), (4, 65, 4)]


def test_grass_farmland_water_and_growing_wheat_count_as_built():
    accepts = farm_plot.PLOT.accepts
    for standing in (GRASS, FARMLAND, WATER, DIRT):
        assert blueprint.matches(standing, "block", DIRT, accepts)
    assert not blueprint.matches(COBBLE, "block", DIRT, accepts)
    assert blueprint.matches(WHEAT, "dig", "", accepts)


def test_a_gentle_slope_is_levelled_for_the_plot_where_a_small_build_would_refuse():
    center = (103, 65, 98)
    ground = {(x, z): 64 + x % 2 for x in range(103 - 24, 103 + 25) for z in range(98 - 24, 98 + 25)}  # bumpy
    voxels = _voxels(ground, center=center)
    keep_out = blueprint.keep_out_of(_state(), HOUSE, farm_plot.KEY)
    site = blueprint.find_site(farm_plot.PLOT, voxels, center, anchor=ANCHOR, keep_out=keep_out)
    assert site is not None and len(site[1]) + len(site[2]) > blueprint.MAX_EARTHWORK
    small = replace(farm_plot.PLOT, max_earthwork=blueprint.MAX_EARTHWORK)
    assert blueprint.find_site(small, voxels, center, anchor=ANCHOR, keep_out=keep_out) is None


def test_a_hillside_plot_is_dug_deeper_and_set_lower_than_a_small_build_may_go():
    center = (103, 65, 103)
    # Home stands on a hillside; below it lies a field crossed by a ridge five
    # blocks high, so every 11 x 11 patch of it needs a four-block cut.
    ground = {(x, z): 64 + (104 - z) // 2 if z < 104 else (63 if x % 11 == 0 else 58)
              for x in range(103 - 24, 103 + 25) for z in range(103 - 24, 103 + 25)}
    voxels = _voxels(ground, center=center)
    keep_out = blueprint.keep_out_of(_state(), HOUSE, farm_plot.KEY)
    site = blueprint.find_site(farm_plot.PLOT, voxels, center, anchor=ANCHOR, keep_out=keep_out)
    assert site is not None
    (ox, y0, oz), low, high = site
    assert oz >= 106 and y0 == 59 and abs(y0 + 1 - ANCHOR[1]) > blueprint.MAX_RISE
    assert {g for _x, _z, g in high} == {63} and {g for _x, _z, g in low} == {58}
    for limits in ({"max_cut": blueprint.MAX_CUT}, {"max_rise": blueprint.MAX_RISE},
                   {"max_earthwork": blueprint.MAX_EARTHWORK}):
        assert blueprint.find_site(replace(farm_plot.PLOT, **limits), voxels, center, anchor=ANCHOR,
                                   keep_out=keep_out) is None, limits


def test_the_plot_reads_far_enough_round_home_to_find_room_beyond_the_other_buildings():
    center = (103, 65, 103)
    voxels = _voxels(center=center, radius=32)
    buildings = [(60, 60, 150, 113)]  # everything up to 10 m south of home is taken
    site = blueprint.find_site(farm_plot.PLOT, voxels, center, anchor=ANCHOR, keep_out=buildings)
    assert site is not None and site[0][2] == 116  # past where a 24 m view would let a plot start
    near = replace(farm_plot.PLOT, view_radius=blueprint.VIEW_RADIUS)
    assert blueprint.find_site(near, voxels, center, anchor=ANCHOR, keep_out=buildings) is None


def test_the_plot_asks_for_the_wider_view(monkeypatch):
    asked = []
    monkeypatch.setattr(storehouse, "_standing", lambda _c: (103, 65, 103))
    monkeypatch.setattr(storehouse, "_view", lambda _c, radius: asked.append(radius) or [])
    blueprint._choose_site(SimpleNamespace(), _state(), farm_plot.PLOT, HOUSE, ANCHOR)
    assert asked == [farm_plot.VIEW_RADIUS] and farm_plot.VIEW_RADIUS <= 32  # the bridge's cap


# --- building, planting and repair ------------------------------------------------------

class Farm(Site):
    def __init__(self, monkeypatch, **kwargs):
        super().__init__(monkeypatch, **kwargs)
        self.planted = []
        monkeypatch.setattr(base_lighting, "ensure_torches", self.torches)
        monkeypatch.setattr(farming, "establish_wheat_farm", self.establish)

    def torches(self, _client, _state, wanted, _anchor):
        self.pack[TORCH] = max(self.pack.get(TORCH, 0), wanted)
        return self.pack[TORCH]

    def establish(self, _client, x, y, z, size=5, state=None):
        self.planted.append(((x, y, z), size))
        self.blocks[(x, y, z)] = WATER
        return (x, y, z)


def _until_built(farm, state, passes=6):
    results = []
    for _ in range(passes):
        results.append(farm_plot.run_farm_plot(farm.client, state))
        if farm_plot.built(state):
            break
    return results


def test_the_plot_is_built_on_grass_then_planted_and_adopted_as_the_home_farm(monkeypatch):
    farm = Farm(monkeypatch, pack={COBBLE: 10}, home={COBBLE: 500})
    state = _state()
    results = _until_built(farm, state)
    assert farm_plot.built(state) and all(ok for ok, *_r in results)
    origin = blueprint.origin_of(state, farm_plot.KEY)
    middle = farm_plot.center(origin)
    assert farm.planted == [(middle, farm_plot.BED)]
    assert state.custom_data["wheat_farm"] == {"origin": list(middle), "size": 9, "source": farm_plot.KEY}
    assert state.custom_data["farm_location"] == list(middle)
    assert not [cell for cell, item in farm.placed if item == DIRT]  # the grass bed was kept
    assert all(farm.block(cell) == COBBLE for cell in _cells(origin, COBBLE))
    assert all(farm.block(cell) == TORCH for cell in _cells(origin, TORCH))
    assert state.custom_data[farm_plot.KEY]["next_check"] >= time.time() + farm_plot.CHECK_SECONDS - 5


def test_the_daily_check_unpaves_the_bed_relights_it_and_replants(monkeypatch):
    farm = Farm(monkeypatch, pack={COBBLE: 10}, home={COBBLE: 500, DIRT: 64})
    state = _state()
    _until_built(farm, state)
    origin = blueprint.origin_of(state, farm_plot.KEY)
    paved = (origin[0] + 2, origin[1], origin[2] + 3)
    torch = sorted(_cells(origin, TORCH))[0]
    farm.blocks[paved] = COBBLE
    farm.blocks[torch] = AIR
    state.custom_data[farm_plot.KEY]["next_check"] = 0
    ok, detail, _before, _after = farm_plot.run_farm_plot(farm.client, state)
    assert ok and farm.block(paved) == DIRT and farm.block(torch) == TORCH
    assert len(farm.planted) == 2 and "planted" in detail


def test_the_bot_may_stand_on_the_bed_but_not_on_a_post_or_torch(monkeypatch):
    farm = Farm(monkeypatch, pack={COBBLE: 10}, home={COBBLE: 500})
    seen = []
    monkeypatch.setattr(storehouse, "_get_in_reach", lambda _c, _cell, _upcoming, keep_off: seen.append(keep_off) or True)
    state = _state()
    _until_built(farm, state)
    origin = blueprint.origin_of(state, farm_plot.KEY)
    keep_off = seen[0]
    assert keep_off == {cell for cell in _cells(origin, None) if cell[1] > origin[1]}
    assert not keep_off & _cells(origin, farm_plot.SOIL)


def test_crops_on_the_bed_are_left_alone(monkeypatch):
    farm = Farm(monkeypatch, pack={COBBLE: 10}, home={COBBLE: 500})
    state = _state()
    _until_built(farm, state)
    origin = blueprint.origin_of(state, farm_plot.KEY)
    for x, y, z in _cells(origin, farm_plot.SOIL):
        farm.blocks[(x, y, z)] = FARMLAND
        farm.blocks[(x, y + 1, z)] = WHEAT
    farm.blocks[farm_plot.center(origin)] = WATER
    placed = len(farm.placed)
    state.custom_data[farm_plot.KEY]["next_check"] = 0
    farm_plot.run_farm_plot(farm.client, state)
    assert len(farm.placed) == placed
    assert all(farm.block((x, y + 1, z)) == WHEAT for x, y, z in _cells(origin, farm_plot.SOIL)
               if (x, y, z) != farm_plot.center(origin))


def test_a_bed_that_cannot_be_watered_retries_within_the_hour(monkeypatch):
    farm = Farm(monkeypatch, pack={COBBLE: 10}, home={COBBLE: 500})
    monkeypatch.setattr(farming, "establish_wheat_farm", lambda *_a, **_k: None)
    state = _state()
    results = _until_built(farm, state)
    assert farm_plot.built(state) and "could not water or plant" in results[-1][1]
    assert "wheat_farm" not in state.custom_data
    retry = state.custom_data[farm_plot.KEY]["next_check"] - time.time()
    assert farm_plot.PLANT_RETRY_SECONDS - 5 <= retry <= farm_plot.PLANT_RETRY_SECONDS + 5


def test_other_blueprints_keep_out_of_the_plot():
    state = _state(**{farm_plot.KEY: {"origin": [80, 64, 80], "finished": True}})
    assert (80, 80, 90, 90) in blueprint.keep_out_of(state, HOUSE, "furnace_bank")


# --- choosing a pass --------------------------------------------------------------------------

def test_the_plot_is_offered_for_building_then_daily():
    pick = farm_plot.select_farm_plot(_state(), _signals(), True)
    assert pick.kind is OpportunityKind.FARM_PLOT and "build" in pick.reason
    state = _state(**{farm_plot.KEY: {"origin": [80, 64, 80], "finished": True, "next_check": 5000.0}})
    assert farm_plot.select_farm_plot(state, _signals(), True, now=4000.0) is None
    assert "replant" in farm_plot.select_farm_plot(state, _signals(), True, now=5000.0).reason
    assert farm_plot.select_farm_plot(_state(), _signals(nearby_hostiles=2), True) is None
    assert farm_plot.select_farm_plot(_state(), _signals(), False) is None


def test_home_works_offers_each_work_with_its_own_cooldown():
    asked = []

    def ready(kind, _now):
        asked.append(kind)
        return kind is OpportunityKind.FARM_PLOT

    picks = home_works.select(_state(), _signals(), ready, now=1000.0)
    assert set(asked) == set(home_works.WORKS)
    assert [pick.kind for pick in picks] == [OpportunityKind.FARM_PLOT]


def test_the_scheduler_runs_a_farm_plot_pass(monkeypatch):
    calls = []
    monkeypatch.setattr(farm_plot, "run_farm_plot",
                        lambda client, state: calls.append(state) or (True, "farm plot: 40/129 cells", 0, 40))
    state = _state()
    scheduler = AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), state)
    result = scheduler.run_local_opportunity(LocalOpportunity(OpportunityKind.FARM_PLOT, 115, "plot", location=HOUSE))
    assert calls == [state] and result.success and result.detail == "farm plot: 40/129 cells"


# --- the crop job on the walled plot --------------------------------------------------------

def _crop_run(monkeypatch, state, location, **farming_fakes):
    client = SimpleNamespace(transport=SimpleNamespace(
        dispatch=lambda route, _p: {"inventory": [], "armor": [], "offhand": []} if route == "get_inventory" else {}))
    monkeypatch.setattr(adaptive, "get_inventory", lambda _client: {})
    monkeypatch.setattr(adaptive, "goto", lambda *_a, **_k: True)
    monkeypatch.setattr(adaptive.time, "sleep", lambda _seconds: None)
    for name in ("establish_wheat_farm", "reestablish_wheat_farm", "relocate_wheat_farm"):
        monkeypatch.setattr(farming, name, farming_fakes.get(name, lambda *_a, **_k: None))
    scheduler = AdaptiveScheduler(client, SimpleNamespace(), state)
    return scheduler.run_local_opportunity(
        LocalOpportunity(OpportunityKind.CROP_FARM, 80, "crops", location=location), crop_timeout=0.1)


def test_the_crop_job_replants_the_whole_walled_bed(monkeypatch):
    state = _state(**{farm_plot.KEY: {"origin": [0, 64, 0], "finished": True}})
    sizes = []
    result = _crop_run(monkeypatch, state, (5, 64, 5), establish_wheat_farm=lambda *a, size=5, **_k: sizes.append(size) or a[1:4])
    assert result.success and sizes == [farm_plot.BED]


def test_the_crop_job_never_moves_the_walled_plot(monkeypatch):
    state = _state(**{farm_plot.KEY: {"origin": [0, 64, 0], "finished": True}})
    moved = []
    result = _crop_run(monkeypatch, state, (5, 64, 5), relocate_wheat_farm=lambda *a, **_k: moved.append(a) or (20, 64, 20))
    assert not result.success and not moved
    assert result.detail == "the walled farm plot could not be replanted"


def test_other_patches_keep_the_old_size_and_may_still_move(monkeypatch):
    state = _state(**{farm_plot.KEY: {"origin": [0, 64, 0], "finished": True}})
    result = _crop_run(monkeypatch, state, (40, 64, 40), relocate_wheat_farm=lambda *_a, **_k: (20, 64, 20))
    assert result.success and result.detail == "unusable crop patch was relocated and replanted"


def test_compact_bed_fits_one_scan_and_keeps_its_size_for_repairs(monkeypatch):
    from baritone_client import observability

    farm = Farm(monkeypatch)
    state = _state(farm_plot={"next_check": 99999})
    scans, events = [], []
    assert farm_plot.select_farm_plot(state, _signals(), True, now=100)
    ground = [v for v in _voxels() if 112 <= v["x"] <= 118 and 91 <= v["z"] <= 99]
    monkeypatch.setattr(storehouse, "_view", lambda *_: scans.append(True) or ground)
    monkeypatch.setattr(observability, "emit_diagnostic", lambda event, **kw: events.append((event, kw)))
    _until_built(farm, state)
    assert farm_plot.built(state)
    assert len(scans) == 1
    searches = [data for event, data in events if event == "blueprint_site_search"]
    assert [r["width"] for r in searches] == [11, 9, 7]
    assert searches[0]["rejected"]["wet_or_unread"] > 0 and searches[-1]["selected"]
    middle = (115, 64, 96)
    assert farm.planted == [(middle, 5)]
    assert state.custom_data["wheat_farm"]["size"] == 5
    assert (112, 93, 118, 99) in blueprint.keep_out_of(state, HOUSE, "other")
    farm.blocks[112, 64, 93] = AIR
    farm_plot.run_farm_plot(farm.client, state)
    assert farm.block((112, 64, 93)) == COBBLE
    assert farm.planted[-1] == (middle, 5) and len(scans) == 1


def test_unusable_ground_does_not_trigger_unbounded_retries(monkeypatch):
    farm = Farm(monkeypatch)
    state = _state()
    monkeypatch.setattr(storehouse, "_view", lambda *_: [])
    ok, detail, *_ = farm_plot.run_farm_plot(farm.client, state, now=100)
    assert not ok and "11x11/9x9/7x7" in detail and not farm.placed
    assert not farm_plot.select_farm_plot(state, _signals(), True, now=101)
    assert farm_plot.select_farm_plot(state, _signals(), True, now=3700)


def test_crop_job_replants_compact_bed_without_widening(monkeypatch):
    state = _state(farm_plot={"origin": [0, 64, 0], "footprint": [9, 9], "finished": True})
    sizes = []
    result = _crop_run(monkeypatch, state, (4, 64, 4),
                       reestablish_wheat_farm=lambda *a, size=5, **_k: sizes.append(size) or a[1:4])
    assert result.success and sizes == [7]


def test_adopted_walled_farm_precedes_legacy_sites_but_respects_cooldown():
    from baritone_client.automator.food_recovery_state import checkpointed_wheat_farm_origin

    state = _state(wheat_farm={"source": "farm_plot", "origin": [8, 64, 4]},
                   food_worker={"farm_plots": [{"origin": [20, 64, 20]}]})
    assert checkpointed_wheat_farm_origin(state) == (8, 64, 4)
    state.custom_data["crop_site_cooldowns"] = {"8,64,4": time.time() + 600}
    assert checkpointed_wheat_farm_origin(state) == (20, 64, 20)


def test_repair_keeps_completed_posts_in_old_cut_columns(monkeypatch):
    plot = farm_plot.SMALL_PLOTS[-1]
    cells = blueprint.plan(plot, (0, 64, 0), low=[], high=[(0, 0, 66)])
    world = {cell: block for cell, role, block in cells if role == "block"}
    monkeypatch.setattr(storehouse, "_block", lambda _, cell: world[cell])
    missing, _, error = blueprint.survey(None, cells, plot.accepts)
    assert not error and not missing
