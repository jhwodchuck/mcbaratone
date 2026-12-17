"""The wall around the base: where it stands, what it places and when.

Placeholder coordinates only.
"""

from types import SimpleNamespace

import pytest

from baritone_client.automator import base_lighting, base_wall, house_upkeep

GROUND_Y = 64
AIR, STONE, GRASS = "minecraft:air", "minecraft:stone", "minecraft:grass_block"
DEEPSLATE, COBBLE = "minecraft:cobbled_deepslate", "minecraft:cobblestone"
POLISHED = "minecraft:polished_deepslate"


class World:
    """Flat grass at y=64 over stone, a carried pack, and a bridge log."""

    def __init__(self, clock=6000):
        self.blocks = {}
        self.ground = {}  # (x, z) -> ground y override
        self.carried = {DEEPSLATE: 512, "minecraft:oak_door": 2}
        self.home = {}
        self.crafted = []
        self.withdrawn = []
        self.clock = clock
        self.chat = []
        self.placed = []
        self.doors = []
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    def block(self, x, y, z):
        if (x, y, z) in self.blocks:
            return self.blocks[(x, y, z)]
        top = self.ground.get((x, z), GROUND_Y)
        return GRASS if y == top else STONE if y < top else AIR

    def dispatch(self, route, payload):
        if route == "get_block":
            x, y, z = payload["x"], payload["y"], payload["z"]
            block = self.block(x, y, z)
            props = {}
            if block.endswith("_door"):
                props = {"half": "upper" if self.block(x, y - 1, z) == block else "lower",
                         "open": "false", "facing": "north"}
            return {"id": block, "state": props}
        if route == "get_state":
            from tests.test_path_lighting import live
            return live((0, GROUND_Y + 1, 0), world_time=self.clock, food_level=20,
                        is_thundering=False, path_calculating=False, screen="none", has_gui=False, is_using_item=False)
        if route == "get_combat_snapshot":
            return dict(snapshot_version=1, tick=2, radius=12, player=self.dispatch("get_state", {}),
                        entities=[], count=0, skipped_count=0)
        if route == "close_screen":
            return {}
        if route == "chat":
            self.chat.append(payload["message"])
            return {}
        raise AssertionError(f"unexpected route {route}")


@pytest.fixture
def world(monkeypatch):
    w = World()

    def place(_client, x, y, z, block, allow_break=True):
        assert not allow_break, "the wall never breaks what is already there"
        if w.carried.get(block, 0) < 1:
            return False
        w.carried[block] -= 1
        w.blocks[(x, y, z)] = block
        w.placed.append((x, y, z))
        return True

    def door(_client, x, y, z, item):
        w.carried[item] -= 1
        w.blocks[(x, y, z)] = w.blocks[(x, y + 1, z)] = item
        w.doors.append((x, y, z))
        return True

    def withdraw(_client, _state, item, target, **_kwargs):
        moved = max(0, min(w.home.get(item, 0), target - w.carried.get(item, 0)))
        if moved:
            w.home[item] -= moved
            w.carried[item] = w.carried.get(item, 0) + moved
            w.withdrawn.append(item)

    def craft_grid(_client, result, placements, crafts=1, output_per_recipe=1):
        raw = placements[0][0]
        assert len(placements) == 4 and {slot for _item, slot in placements} == {1, 2, 4, 5}
        made = min(crafts, w.carried.get(raw, 0) // 4)
        w.carried[raw] = w.carried.get(raw, 0) - 4 * made
        w.carried[result] = w.carried.get(result, 0) + output_per_recipe * made
        w.crafted.append((result, made))
        return made > 0

    monkeypatch.setattr("baritone_client.common.harness_ops.place_block_exact", place)
    monkeypatch.setattr("baritone_client.common.base._place_north_wall_door", door)
    monkeypatch.setattr("baritone_client.common.base._house_door_aligned",
                        lambda _c, x, y, z: w.block(x, y, z).endswith("_door"))
    monkeypatch.setattr("baritone_client.common.inventory.count_item",
                        lambda _c, item: w.carried.get(item, 0))
    monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers", withdraw)
    monkeypatch.setattr("baritone_client.automator.refined_stone.home_counts", lambda _s: dict(w.home))
    monkeypatch.setattr("baritone_client.common.inventory.craft", lambda *_a, **_k: False)
    monkeypatch.setattr("baritone_client.common.inventory.get_inventory", lambda _c: dict(w.carried))
    monkeypatch.setattr("baritone_client.common.harness_ops.ensure_crafting_table_open", lambda *_a, **_k: True)
    monkeypatch.setattr("baritone_client.common.harness_ops.craft_recipe_manual", craft_grid)
    return w


def _state(**extra):
    custom = {
        "base_location": [0, GROUND_Y, 0],
        "structures": {"starter_house": {"origin": [-3, GROUND_Y, -3], "door": [0, GROUND_Y + 1, -3]}},
        "iron_stockpile": {"entrance": [6, GROUND_Y, 10]},
    }
    custom.update(extra)
    return SimpleNamespace(custom_data=custom)


def _finish(world, state, passes=40):
    details = []
    for _ in range(passes):
        _placed, _open, detail = base_wall.build_wall(world, state, now=1000.0)
        details.append(detail)
        if state.custom_data[base_wall.KEY].get("finished"):
            break
    return details


# -- where it stands ----------------------------------------------------------
def test_the_ring_encloses_the_house_the_mine_entrance_and_the_storehouse():
    state = _state(storehouse={"origin": [8, GROUND_Y, -14]})
    x0, z0, x1, z1, _y = base_wall.wall_bounds(state)

    for point in base_lighting.base_points(state):
        assert x0 < point[0] < x1 and z0 < point[2] < z1
    assert (6, GROUND_Y, 10) in base_lighting.base_points(state)
    assert (14, GROUND_Y, -6) in base_lighting.base_points(state), "storehouse far corner"


def test_the_ring_visits_each_border_column_once():
    bounds = (0, 0, 9, 6, GROUND_Y)
    ring = base_wall.ring_columns(bounds)

    assert len(ring) == len(set(ring)) == 2 * 10 + 2 * 5
    assert all(x in (0, 9) or z in (0, 6) for x, z in ring)


def test_no_wall_when_it_would_cut_through_a_spread_out_base():
    # Both features are real (within the outlier radius) but further apart
    # than the widest zone, so a ring would cut through one of them.
    reach = base_lighting.OUTLIER_RADIUS - 2
    state = _state(homestead_anchor=[-reach, GROUND_Y, 0])
    state.custom_data["iron_stockpile"]["entrance"] = [reach, GROUND_Y, 0]
    assert 2 * reach > base_lighting.MAX_SPAN

    assert base_wall.wall_bounds(state) is None


def test_gates_face_north_and_south_in_line_with_the_house_door():
    state = _state()
    x0, z0, x1, z1, _y = bounds = base_wall.wall_bounds(state)

    assert base_wall.gate_columns(state, bounds) == [(0, z0), (0, z1)]


# -- what a pass places --------------------------------------------------------
def test_a_pass_is_bounded_and_the_next_one_carries_on(world):
    state = _state()

    placed, still_open, detail = base_wall.build_wall(world, state, now=1000.0)

    assert placed == base_wall.BATCH and still_open == 0
    assert state.custom_data[base_wall.KEY]["cursor"] > 0
    assert len(set(world.placed)) == base_wall.BATCH
    base_wall.build_wall(world, state, now=1001.0)
    assert len(set(world.placed)) == 2 * base_wall.BATCH, "a second pass never repeats the first"


def test_passes_finish_a_two_high_wall_with_a_door_in_each_gate(world):
    state = _state()
    x0, z0, x1, z1, _y = bounds = base_wall.wall_bounds(state)
    ring = base_wall.ring_columns(bounds)
    gates = base_wall.gate_columns(state, bounds)

    details = _finish(world, state)

    record = state.custom_data[base_wall.KEY]
    assert record["finished"] and "ring finished" in details[-1]
    for x, z in ring:
        if (x, z) in gates:
            assert world.block(x, GROUND_Y + 1, z).endswith("_door")
        else:
            assert world.block(x, GROUND_Y + 1, z) == world.block(x, GROUND_Y + 2, z) == POLISHED
    assert len(world.doors) == 2
    assert record["next_check"] == 1000.0 + base_wall.RECHECK_DONE
    assert not world.block(1, GROUND_Y + 1, 1).startswith("minecraft:cobbled"), "nothing inside the ring"


def test_the_wall_follows_a_hillside(world):
    state = _state()
    x0, z0, _x1, _z1, _y = base_wall.wall_bounds(state)
    world.ground[(x0, z0)] = GROUND_Y + 3
    world.ground[(x0 + 1, z0)] = GROUND_Y - 2

    _finish(world, state)

    assert world.block(x0, GROUND_Y + 4, z0) == world.block(x0, GROUND_Y + 5, z0) == POLISHED
    assert world.block(x0 + 1, GROUND_Y - 1, z0) == world.block(x0 + 1, GROUND_Y, z0) == POLISHED
    assert world.block(x0 + 1, GROUND_Y + 2, z0) == POLISHED


def test_material_delay_to_night_stops_placement(world, monkeypatch):
    def delayed(*args):
        world.clock = 15000
        return POLISHED

    world.carried[POLISHED] = 30
    monkeypatch.setattr(base_wall, "_material", delayed)
    placed, pending, _ = base_wall.build_wall(world, _state())
    assert not placed and pending and not world.placed


def test_trees_and_rock_count_as_wall_and_water_or_the_unknown_is_a_gap(world):
    state = _state()
    x0, z0, _x1, _z1, _y = base_wall.wall_bounds(state)
    trunk, rock, pond, unloaded = (x0 + 2, z0), (x0 + 3, z0), (x0 + 4, z0), (x0 + 5, z0)
    for dy in (1, 2, 3):
        world.blocks[(trunk[0], GROUND_Y + dy, trunk[1])] = "minecraft:oak_log"
    world.blocks[(rock[0], GROUND_Y + 1, rock[1])] = STONE
    world.ground[pond] = GROUND_Y - 1
    world.blocks[(pond[0], GROUND_Y, pond[1])] = "minecraft:water"
    world.blocks[(unloaded[0], GROUND_Y + base_wall.MAX_DROP, unloaded[1])] = "minecraft:void_air"

    _finish(world, state)

    for x, z in (trunk, pond, unloaded):
        assert not [cell for cell in world.placed if cell[0] == x and cell[2] == z]
    assert (rock[0], GROUND_Y + 2, rock[1]) in world.placed, "only the open cell above the rock"
    assert (rock[0], GROUND_Y + 1, rock[1]) not in world.placed


def test_gaps_are_counted_for_the_lap(world):
    state = _state()
    x0, z0, _x1, _z1, _y = base_wall.wall_bounds(state)
    world.ground[(x0 + 4, z0)] = GROUND_Y - 1
    world.blocks[(x0 + 4, GROUND_Y, z0)] = "minecraft:water"

    _finish(world, state)

    record = state.custom_data[base_wall.KEY]
    assert not record["finished"] and record["last_lap_gaps"] == 1
    assert f"{x0 + 4},{z0}" in record["issues"]
    del world.blocks[(x0 + 4, GROUND_Y, z0)]
    _finish(world, state)
    assert record["finished"] and not record["issues"]


def test_the_wall_is_polished_stone_refined_from_the_raw_stone_carried(world):
    base_wall.build_wall(world, _state(), now=1000.0)

    assert world.placed and {world.block(*cell) for cell in world.placed} == {POLISHED}
    assert world.crafted and world.crafted[0][0] == POLISHED


def test_raw_stone_is_fetched_from_home_and_refined_when_the_pack_runs_short(world):
    world.carried = {"minecraft:oak_door": 2}
    world.home = {DEEPSLATE: 2000, COBBLE: 5000}

    placed, _open, _detail = base_wall.build_wall(world, _state(), now=1000.0)

    assert placed == base_wall.BATCH and world.withdrawn == [DEEPSLATE]
    assert world.home[COBBLE] == 5000, "cobblestone is never built with"


def test_banked_polished_stone_is_used_before_refining_more(world):
    world.carried = {"minecraft:oak_door": 2}
    world.home = {POLISHED: 100, DEEPSLATE: 2000}

    base_wall.build_wall(world, _state(), now=1000.0)

    assert world.withdrawn == [POLISHED] and not world.crafted


def test_without_stone_to_refine_nothing_is_placed(world):
    world.carried = {"minecraft:oak_door": 2, COBBLE: 500}

    placed, _, detail = base_wall.build_wall(world, _state(), now=1000.0)

    assert placed == 0 and "four matching" in detail and not world.placed


def test_wall_skips_mixed_scraps_until_matching_stock_arrives(world):
    state = _state(base_wall={"cursor": 4, "lap_open": 9})
    world.home = {"minecraft:andesite": 3, "minecraft:diorite": 1}
    world.carried = {}
    signals = _upkeep_signals(inventory=world.carried)
    assert house_upkeep.select_wall_opportunity(state, signals, True) is None
    assert base_wall.build_wall(world, state, now=1000)[:2] == (0, 9)
    assert state.custom_data["base_wall"]["cursor"] == 4
    assert not world.withdrawn and not world.chat
    world.carried["minecraft:andesite"] = 1
    assert house_upkeep.select_wall_opportunity(state, signals, True)
    assert base_wall.build_wall(world, state, now=1500)[0] == 4
    assert world.withdrawn == ["minecraft:andesite"]


def test_wall_does_not_reopen_stale_stone_hints(world, monkeypatch):
    world.carried = {}
    calls = []
    monkeypatch.setattr("baritone_client.automator.refined_stone.home_counts", lambda _: {DEEPSLATE: 8})
    monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers",
                        lambda _, state, item, count, **kw: calls.append((item, count)))
    assert base_wall.build_wall(world, _state(), now=1000)[0] == 0
    assert calls == [(DEEPSLATE, 8)] and not world.placed


def test_baritone_is_told_to_route_through_the_doors(world):
    base_wall.build_wall(world, _state(), now=1000.0)

    setting = [message for message in world.chat if "blocksToAvoidBreaking" in message]
    assert setting, "Baritone must not tunnel through the wall"
    listed = setting[0].split(" ", 2)[2].split(",")
    assert {POLISHED, "minecraft:polished_andesite", "minecraft:chest", "minecraft:furnace",
            "minecraft:crafting_table"} <= set(listed)
    assert not {COBBLE, DEEPSLATE, "minecraft:stone"} & set(listed), \
        "natural stone stays free for Baritone to break"


def test_without_a_door_the_gate_stays_open_and_is_retried_soon(world, monkeypatch):
    world.carried = {DEEPSLATE: 512}
    monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers",
                        lambda *_a, **_k: None)  # no door banked at home either
    state = _state()

    while "finished" not in state.custom_data.get(base_wall.KEY, {}):  # one lap
        base_wall.build_wall(world, state, now=1000.0)

    record = state.custom_data[base_wall.KEY]
    assert not record.get("finished") and "open" in record["gates"].values()
    assert record["next_check"] == 1000.0 + base_wall.RECHECK_PENDING


def test_a_lap_that_places_nothing_backs_off_so_other_upkeep_gets_a_turn(world, monkeypatch):
    world.carried = {DEEPSLATE: 512}
    monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers",
                        lambda *_a, **_k: None)
    state = _state()
    _finish(world, state)  # the stone is laid; both gates still lack a door
    ring = len(base_wall.ring_columns(base_wall.wall_bounds(state)))

    for _ in range(ring // base_wall.SEGMENT + 2):
        _placed, _open, detail = base_wall.build_wall(world, state, now=1000.0)
        if state.custom_data[base_wall.KEY].get("stalled"):
            break

    record = state.custom_data[base_wall.KEY]
    assert record["stalled"] and not record["finished"] and "backing off" in detail
    assert not [cell for cell in world.placed if cell[1] > GROUND_Y + base_wall.HEIGHT], \
        "later laps must not stack the wall on itself"
    assert record["next_check"] == 1000.0 + base_wall.RECHECK_DONE


# -- when it runs -------------------------------------------------------------
@pytest.mark.parametrize("clock,due", [(6000, True), (10999, True), (11000, False), (18000, False),
                                       (24000 * 2 + 3000, True), (None, False), ("13000", False)])
def test_the_wall_is_built_only_by_day(clock, due):
    assert base_wall.wall_due(_state(), SimpleNamespace(world_time=clock), now=1000.0) is due


def test_a_finished_wall_waits_for_its_recheck():
    state = _state(base_wall={"next_check": 5000.0})
    signals = SimpleNamespace(world_time=6000)

    assert not base_wall.wall_due(state, signals, now=1000.0)
    assert base_wall.wall_due(state, signals, now=6000.0)


def _upkeep_signals(**overrides):
    values = dict(health=20.0, food=20, nearby_hostiles=0, world_time=6000, observed=True,
                  entities_observed=True, safe_for_local_work=True)
    values.update(overrides)
    return SimpleNamespace(**values)


def _repaired_state(**extra):
    import time

    state = _state(**extra)
    house = state.custom_data["structures"]["starter_house"]
    house.update(repaired=True, structure_checked_at=time.time())
    state.custom_data["base_lighting"] = {"next_check": 4102444800.0}
    return state


def test_wall_is_independent_of_lighting_and_house_repairs():
    offered = house_upkeep.select_wall_opportunity(_state(), _upkeep_signals(), True)

    assert offered is not None and offered.score == base_wall.SCORE and "wall" in offered.reason
    assert offered.kind.value == "base_wall"
    assert house_upkeep.select_wall_opportunity(_state(), _upkeep_signals(), False) is None
    assert house_upkeep.select_wall_opportunity(_state(), _upkeep_signals(nearby_hostiles=1), True) is None


def test_house_upkeep_runs_the_wall_by_day_and_skips_it_at_night(world, monkeypatch):
    monkeypatch.setattr("baritone_client.automator.wall_yard.maintain", lambda *_: (0, "clear"))
    monkeypatch.setattr("baritone_client.automator.storehouse.storehouse_wanted", lambda *_a: False)
    monkeypatch.setattr("baritone_client.automator.stone_house.reclad_wanted", lambda *_a: False)
    monkeypatch.setattr("baritone_client.automator.base_lighting.light_base", lambda *_a: (0, 0, "lit"))

    ok, detail, before, after = house_upkeep.run_wall_upkeep(world, _state())
    assert ok and "base wall placed" in detail and after - before == base_wall.BATCH

    world.clock = 15000
    world.placed.clear()
    ok, detail, *_ = house_upkeep.run_wall_upkeep(world, _state())
    assert not ok and world.placed == [] and "daylight" in detail


def test_prioritize_mine_and_read_back_every_placement(world, monkeypatch):
    state = _state()
    state.custom_data["storehouse"] = {"origin": [8, GROUND_Y, -14]}
    _x0, _z0, _x1, z1, _ = base_wall.wall_bounds(state)
    monkeypatch.setattr("baritone_client.common.harness_ops.place_block_exact", lambda *_a, **_k: True)
    placed, still_open, detail = base_wall.build_wall(world, state)
    assert placed == 0 and still_open == base_wall.BATCH
    assert f"6,{z1}" in state.custom_data["base_wall"]["issues"]
    assert "unresolved" in detail


@pytest.mark.parametrize("existing", [True, False])
def test_rising_exterior_cannot_bypass_a_verified_gate(world, existing):
    state = _state()
    bounds = base_wall.wall_bounds(state)
    x, z = base_wall.gate_columns(state, bounds)[1]
    if existing:
        _finish(world, state)
        assert state.custom_data[base_wall.KEY]["finished"]
    world.ground[(x, z + 1)] = GROUND_Y + 1
    _finish(world, state)
    record = state.custom_data[base_wall.KEY]
    assert not record["finished"]
    assert record["issues"][f"{x},{z}"] == "gate_exterior_unsafe"
    assert ((x, GROUND_Y + 1, z) in world.doors) is existing
    del world.ground[(x, z + 1)]
    _finish(world, state)
    assert record["finished"] and not record["issues"]


def test_unverified_gate_never_completes_the_ring(world, monkeypatch):
    state = _state()
    monkeypatch.setattr("baritone_client.common.base._place_north_wall_door", lambda *_: True)
    _finish(world, state)
    assert not state.custom_data["base_wall"]["finished"]
    assert "open" in state.custom_data["base_wall"]["gates"].values()


def test_lighting_turn_does_not_run_another_house_repair(world, monkeypatch):
    state = _state(house_repair_attempt=10, base_lighting={"last_run": 5})
    offered = house_upkeep.select_house_upkeep_opportunity(state, _upkeep_signals(), True)
    assert offered.target_item == "minecraft:torch"
    monkeypatch.setattr(base_lighting, "light_base", lambda *_: (1, 0, "lit"))
    assert house_upkeep.run_house_upkeep(world, state, lighting=True) == (True, "lit", 0, 1)


def test_lighting_searches_for_torches_past_the_corners_of_the_widest_zone():
    half_diagonal = base_lighting.MAX_SPAN / 2 * 2 ** 0.5

    assert base_lighting.TORCH_SEARCH > half_diagonal
