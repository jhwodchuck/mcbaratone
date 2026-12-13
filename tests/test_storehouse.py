"""A stone storehouse beside the starter house, lined with double chests."""

import math
from types import SimpleNamespace
import time

import pytest

from baritone_client.automator import base_lighting, house_upkeep, stone_house, storehouse
from baritone_client.automator.adaptive_scheduler import GameSignals
from baritone_client.common import (
    base, build_safety, harness_ops, home_respawn, house_clearing, inventory, navigation,
    storage_catalog,
)


@pytest.fixture(autouse=True)
def _wall_finished(monkeypatch):
    """These cases cover work offered once the base wall is finished."""
    monkeypatch.setattr("baritone_client.automator.base_wall.wall_due", lambda *_a, **_k: False)


HOUSE = (100, 64, 100)  # placeholder starter house origin
ANCHOR = (103, 65, 103)  # placeholder base_location inside the house
GROUND_Y = 64
GRASS, AIR, CHEST = "minecraft:grass_block", "minecraft:air", "minecraft:chest"
ANDESITE, COBBLE, PLANK = "minecraft:andesite", "minecraft:cobblestone", "minecraft:oak_planks"
POLISHED = "minecraft:polished_andesite"  # what the build lays, refined from the andesite
#: The site the flat test world yields: west of the house, clear of its door approach.
WEST_SITE = (90, 64, 99)
EAST_SITE = (110, 64, 99)


def _state(**custom):
    house = {"origin": list(HOUSE), "repaired": True, "structure_checked_at": time.time()}
    return SimpleNamespace(custom_data={"structures": {"starter_house": house},
                                        "base_location": list(ANCHOR), **custom},
                           checkpoint_dir="placeholder-run-dir")


def _voxels(center=(103, 65, 98), radius=24, ground=None, extra=None):
    """A flat grass world (``ground`` overrides column heights), plus ``extra`` blocks."""
    ground = ground or {}
    cx, _cy, cz = center
    voxels = []
    for x in range(cx - radius, cx + radius + 1):
        for z in range(cz - radius, cz + radius + 1):
            top = ground.get((x, z), GROUND_Y)
            voxels.append({"x": x, "y": top, "z": z, "id": GRASS})
    for (x, y, z), block in (extra or {}).items():
        voxels.append({"x": x, "y": y, "z": z, "id": block})
    return voxels


def _site_and_footing(**kwargs):
    voxels = _voxels(ground=kwargs.pop("ground", None), extra=kwargs.pop("extra", None))
    return storehouse.find_site(voxels, (103, 65, 98), anchor=kwargs.pop("anchor", ANCHOR),
                                house=HOUSE, **kwargs)


def _site(**kwargs):
    found = _site_and_footing(**kwargs)
    return found and found[0]


def _slope(x, _z):
    """A hillside falling half a block per block east: no 7x9 footprint is level within one."""
    return GROUND_Y + (103 - x) // 2


def _heights(height, center=(103, 65, 98), radius=24):
    cx, _cy, cz = center
    return {(x, z): height(x, z) for x in range(cx - radius, cx + radius + 1)
            for z in range(cz - radius, cz + radius + 1)}


def _footprint(origin):
    ox, _y, oz = origin
    return {(ox + dx, oz + dz) for dx in range(storehouse.WIDTH) for dz in range(storehouse.LENGTH)}


def test_the_shell_is_a_7x9_floor_three_wall_courses_and_a_roof_with_a_doorway():
    plan = storehouse.shell_plan(WEST_SITE)
    roles = [role for _cell, role in plan]
    counts = tuple(roles.count(role) for role in ("fill", "floor", "dig", "wall", "roof"))
    assert counts == (0, 63, 5 * 7 * 3 + 2, 82, 63)
    role_of = dict(plan)
    ox, y, oz = WEST_SITE
    assert role_of[(ox + 3, y + 1, oz)] == role_of[(ox + 3, y + 2, oz)] == "dig"  # the doorway
    assert role_of[(ox + 3, y + 3, oz)] == "wall"  # the lintel
    interior = {(ox + dx, y + dy, oz + dz) for dx in range(1, 6) for dz in range(1, 8) for dy in (1, 2, 3)}
    assert {role_of[cell] for cell in interior} == {"dig"}


FOOTING = ((90, 99, 61), (91, 99, 62), (90, 100, 60))  # three low columns of the west site


def test_low_columns_get_a_foundation_and_the_room_is_dug_top_down():
    plan = storehouse.shell_plan(WEST_SITE, FOOTING)
    fill = [cell for cell, role in plan if role == "fill"]
    assert fill == [(90, 61, 100), (90, 62, 99), (90, 62, 100), (90, 63, 99), (91, 63, 99), (90, 63, 100)]
    digs = [cell[1] for cell, role in plan if role == "dig"]
    assert digs == sorted(digs, reverse=True)
    order = [role for _cell, role in plan]
    assert order.index("floor") > order.index("fill") and order.index("dig") > order.index("floor")
    assert order.index("wall") > max(i for i, role in enumerate(order) if role == "dig")


def test_every_laid_block_has_a_neighbour_to_build_against():
    plan = storehouse.shell_plan(WEST_SITE, FOOTING)
    ox, y0, oz = WEST_SITE
    low = {(x, z): h for x, z, h in FOOTING}
    placed = {(x, low.get((x, z), y0 - 1), z)  # the ground under every column
              for x in range(ox, ox + 7) for z in range(oz, oz + 9)}
    for (x, y, z), role in plan:
        if role == "dig":
            continue
        neighbours = {(x, y - 1, z), (x - 1, y, z), (x + 1, y, z), (x, y, z - 1), (x, y, z + 1)}
        assert neighbours & placed, (x, y, z)
        placed.add((x, y, z))


def test_six_double_chests_line_the_side_walls_and_leave_the_aisle_open():
    pairs = storehouse.CHEST_PAIRS
    assert len(pairs) == 6  # 324 slots: more than ten times A1's free room at home
    halves = [half for first, second, _aisle in pairs for half in (first, second)]
    assert len(set(halves)) == 12
    for first, second, aisle in pairs:
        assert first[0] == second[0] in (1, 5) and second[2] == first[2] + 1
        # From the centre aisle, two off: never from the column beside the chest.
        assert aisle == storehouse.DOOR_DX and abs(aisle - first[0]) == 2
        assert 1 <= first[2] and second[2] <= 7
    blocked = set(storehouse.TORCHES) | {(3, 1, 1)}  # torches and the entrance cell
    assert not blocked & set(halves)


def test_the_nearest_level_clear_site_beside_the_house_is_chosen():
    site = _site()
    assert site == WEST_SITE
    hx, _hy, hz = HOUSE
    house_and_approach = {(x, z) for x in range(hx - 3, hx + 10) for z in range(hz - 5, hz + 10)}
    assert not _footprint(site) & house_and_approach


@pytest.mark.parametrize("extra", [
    {(93, 64, 103): "minecraft:water"},
    {(92, 65, 101): "minecraft:oak_log"},
    {(95, 66, 104): "minecraft:cobblestone"},
])
def test_water_trees_and_blocks_rule_a_site_out(extra):
    assert _site(extra=extra) == EAST_SITE


def test_plants_and_lighting_torches_do_not():
    assert _site(extra={(92, 65, 101): "minecraft:short_grass",
                        (94, 65, 104): "minecraft:torch",
                        (93, 65, 102): "minecraft:poppy"}) == WEST_SITE


def test_earthwork_costs_a_site_its_place():
    assert _site(ground={(92, 102): 63}) == EAST_SITE  # one block of fill loses to none
    assert _site(ground={(92, 102): 62, (112, 102): 62}) not in (WEST_SITE, EAST_SITE)


def test_a1_replay_a_hillside_with_no_level_footprint_is_cut_and_filled():
    heights = _heights(_slope)
    # The old rule (level within one block) had nothing here.
    assert all(max(heights[(x + dx, z)] for dx in range(7)) - min(heights[(x + dx, z)] for dx in range(7)) > 1
               for x in range(79, 121) for z in range(74, 75))
    origin, footing = _site_and_footing(ground=heights)
    ox, y0, oz = origin
    columns = [heights[(ox + dx, oz + dz)] for dx in range(7) for dz in range(9)]
    assert max(columns) - y0 <= storehouse.MAX_CUT and y0 - min(columns) <= storehouse.MAX_FILL
    assert max(columns) > y0  # part of the room is dug out of the slope
    assert sum(abs(h - y0) for h in columns) <= storehouse.MAX_EARTHWORK
    assert set(footing) == {(ox + dx, oz + dz, heights[(ox + dx, oz + dz)])
                            for dx in range(7) for dz in range(9) if heights[(ox + dx, oz + dz)] < y0 - 1}
    assert abs(heights[(ox + 3, oz - 1)] - y0) <= 1  # the door opens onto walkable ground
    assert abs(y0 + 1 - ANCHOR[1]) <= storehouse.MAX_RISE


@pytest.mark.parametrize("odd_column, level", [
    (66, (2, 64)),    # a mound 2 high is dug out
    (67, (64, 65)),   # 3 high: the floor rises one block so the cut stays at MAX_CUT
    (68, None),       # 4 high: the floor would leave the door's ground
    (60, (4, 64)),    # a hole 4 deep gets a foundation
    (59, (66, 63)),   # 5 deep: the floor drops one block so the fill stays at MAX_FILL
    (58, None),       # 6 deep: the floor would leave the door's ground
])
def test_one_odd_column_is_cut_or_filled_only_within_the_limits(odd_column, level):
    columns = [(x, z) for x in range(7) for z in range(9)]
    ground = {column: GROUND_Y for column in columns + [(3, -1), (3, -2)]}
    ground[(2, 4)] = odd_column
    assert storehouse._best_level(columns, [(3, -1), (3, -2)], ground, {}, (3, 65, 4)) == level


def test_too_steep_finds_nothing():
    # Nine blocks deep along a one-in-one slope: more than a 2-block cut plus a 4-block fill.
    assert _site(ground=_heights(lambda _x, z: GROUND_Y + (z - 98))) is None


def test_a_tree_above_the_floor_rules_a_level_out_but_the_hills_own_ground_does_not():
    heights = _heights(_slope)
    origin, _footing = _site_and_footing(ground=heights)
    ox, y0, oz = origin
    log = {(ox + 1, y0 + 2, oz + 1): "minecraft:oak_log"}
    assert _site(ground=heights, extra=log) != origin


def test_a_farm_plot_keeps_the_storehouse_away_but_house_fixtures_do_not():
    assert _site(keep_clear=[(93, 64, 103)]) == EAST_SITE
    assert _site(keep_clear=[HOUSE, ANCHOR, (104, 65, 107)]) == WEST_SITE


def test_the_door_approach_must_be_walkable_ground():
    # Water across both approach cells of the west site.
    assert _site(extra={(93, 64, 98): "minecraft:water"}) == EAST_SITE


def test_no_site_far_from_home_or_far_below_it():
    assert _site(anchor=(150, 65, 150)) is None
    assert _site(anchor=(103, 75, 103)) is None


class Catalog:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.registered, self.observed = [], []

    def list_containers(self):
        return list(self.rows)

    def register_container(self, position, **kwargs):
        self.registered.append((tuple(position), kwargs))

    def observe_inventory(self, position, slots, **kwargs):
        self.observed.append((tuple(position), kwargs["capacity_slots"]))
        self.rows.append({"dimension": "minecraft:overworld", "x": position[0], "y": position[1],
                          "z": position[2], "capacity_slots": kwargs["capacity_slots"],
                          "occupied_slots": sum(int(slot.get("count", 0)) > 0 for slot in slots)})


def _home_chest(dx, dy, dz, used, capacity=27):
    x, y, z = HOUSE
    return {"dimension": "minecraft:overworld", "x": x + dx, "y": y + dy, "z": z + dz,
            "capacity_slots": capacity, "occupied_slots": used}


#: A1's home chests on 2026-12-10 (relative to the house origin): seven nearly
#: full singles inside and one on the roof above the door.
A1_HOME = [_home_chest(1, 1, 2, 27), _home_chest(3, 1, 4, 25), _home_chest(4, 1, 2, 25),
           _home_chest(5, 1, 1, 27), _home_chest(5, 1, 2, 27), _home_chest(5, 1, 5, 26),
           _home_chest(1, 1, 3, 27), _home_chest(3, 5, 0, 5)]


@pytest.fixture
def catalog(monkeypatch):
    found = Catalog(A1_HOME + [
        {"dimension": "minecraft:overworld", "x": 400, "y": 65, "z": 100, "capacity_slots": 54,
         "occupied_slots": 0},  # far away
        {"dimension": "minecraft:the_nether", "x": 101, "y": 65, "z": 101, "capacity_slots": 54,
         "occupied_slots": 0},
    ])
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_a: found)
    monkeypatch.setattr(stone_house, "home_stone", lambda *_a: 790)
    monkeypatch.setattr(base_lighting, "lighting_due", lambda *_a, **_k: False)
    return found


def _signals(**overrides):
    values = dict(observed=True, entities_observed=True, dimension="minecraft:overworld",
                  health=20.0, food=20, world_time=1000, position=(103, 65, 98),
                  inventory={ANDESITE: 106, COBBLE: 145}, adult_animals={})
    values.update(overrides)
    return GameSignals(**values)


def _offer(state, signals):
    return house_upkeep.select_house_upkeep_opportunity(state, signals, cooldown_ready=True)


def test_a1_replay_home_chests_hold_27_free_slots(catalog):
    assert storehouse.home_free_slots(_state(), ANCHOR) == 27


def test_a1_replay_full_home_chests_and_spare_stone_offer_the_storehouse_first(catalog):
    offered = _offer(_state(), _signals())
    assert offered.score == storehouse.SCORE > stone_house.SCORE
    assert "storehouse" in offered.reason


def test_home_chests_with_room_leave_the_upgrade_to_the_reclad(catalog):
    catalog.rows.append(_home_chest(-6, 1, 3, 0, 54))
    assert "re-clad" in _offer(_state(), _signals()).reason


def test_not_enough_stone_waits(catalog, monkeypatch):
    monkeypatch.setattr(stone_house, "home_stone", lambda *_a: 0)
    assert not storehouse.storehouse_wanted(_state(), {ANDESITE: 106, COBBLE: 145})
    assert storehouse.storehouse_wanted(_state(), {ANDESITE: 260, COBBLE: 64})


@pytest.mark.parametrize("change", [
    {"world_time": 13000}, {"position": (300, 65, 100)}, {"dimension": "minecraft:the_nether"},
    {"nearby_hostiles": 1}, {"health": 10.0},
])
def test_no_storehouse_work_at_night_away_from_home_or_unsafe(catalog, change):
    assert _offer(_state(), _signals(**change)) is None


def test_a_started_storehouse_resumes_even_once_chests_have_room(catalog):
    catalog.rows.append(_home_chest(-6, 1, 3, 0, 54))
    assert storehouse.storehouse_wanted(_state(storehouse={"origin": list(WEST_SITE)}), {})


def test_backed_off_and_finished_storehouses_wait(catalog):
    now = time.time()
    backed_off = {"next_attempt": now + 60, "site_rule": storehouse.SITE_RULE}
    assert not storehouse.storehouse_wanted(_state(storehouse=backed_off), {}, now=now)
    done = _state(storehouse={"origin": list(WEST_SITE), "done": True, "checked_at": now})
    assert not storehouse.storehouse_wanted(done, {}, now=now + 3600)
    assert storehouse.storehouse_wanted(done, {}, now=now + storehouse.DONE_RECHECK_SECONDS)


def test_a1_replay_a_no_site_back_off_from_the_level_only_rule_is_retried_once(world, catalog):
    # Live A1 2026-12-10 14:18: the level-only rule found no site and backed off for a day.
    now = time.time()
    state = _state(storehouse={"next_attempt": now + storehouse.NO_SITE_RETRY_SECONDS - 600})
    assert storehouse.storehouse_wanted(state, {}, now=now)
    w = world()
    w.water = True
    storehouse.run_storehouse(w.client, state, HOUSE, now=now)
    record = state.custom_data["storehouse"]
    assert record["site_rule"] == storehouse.SITE_RULE
    assert not storehouse.storehouse_wanted(state, {}, now=now + 60)


def test_no_catalog_no_storehouse(monkeypatch):
    state = _state()
    state.checkpoint_dir = None
    assert storehouse.home_free_slots(state, ANCHOR) is None
    assert not storehouse.storehouse_wanted(state, {ANDESITE: 500})


def test_the_upkeep_pass_runs_the_storehouse_when_it_is_wanted(catalog, monkeypatch):
    monkeypatch.setattr(inventory, "get_inventory", lambda _c: {ANDESITE: 106, COBBLE: 145})
    monkeypatch.setattr(storehouse, "run_storehouse",
                        lambda _client, _state, house: (True, f"storehouse at {house}", 0, 24))
    monkeypatch.setattr(stone_house, "run_stone_reclad", lambda *_a: pytest.fail("re-clad ran"))
    assert house_upkeep.run_house_upkeep(SimpleNamespace(), _state()) == (True, f"storehouse at {HOUSE}", 0, 24)


#: The bridge's place_block support order: down, north, south, west, east, up.
SUPPORT_ORDER = ((0, -1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0), (0, 1, 0))


class World:
    """Grass ground (flat unless ``height`` says otherwise), the pack,
    Minecraft's rule for joining two chests, and the bridge's reach rule:
    a block is placed only from 4.5 or less between the eyes and the centre
    of the face it goes against, and never where the player stands."""

    def __init__(self, pack, height=lambda _x, _z: GROUND_Y):
        self.pack = dict(pack)
        self.height = height
        self.blocks = {}
        self.chests = {}
        self.stood = (103, 65, 98)
        self.opened = None
        self.water = False
        self.dug = 0
        self.walks = []
        self.stands = []
        self.refused = []

    def block(self, cell):
        return self.blocks.get(cell, GRASS if cell[1] <= self.height(cell[0], cell[2]) else AIR)

    def refine(self, _client, _state, wanted):
        """The pack's raw stone, refined four for four as the build needs it."""
        from baritone_client.automator.refined_stone import RECIPES, refined_counts

        for polished, raw in RECIPES:
            short = wanted - sum(refined_counts(self.pack).values())
            made = min(self.pack.get(raw, 0) // 4, -(-short // 4)) * 4 if short > 0 else 0
            self.pack[raw] = self.pack.get(raw, 0) - made
            self.pack[polished] = self.pack.get(polished, 0) + made

    def dispatch(self, route, payload=None):
        payload = payload or {}
        if route == "get_block":
            position = (payload["x"], payload["y"], payload["z"])
            chest = self.chests.get(position)
            if chest and chest["partner"]:
                dx, _ = chest["facing"]
                return {"id": CHEST, "state": {"facing": "east" if dx > 0 else "west",
                        "type": "left" if chest["partner"][2] - position[2] == dx else "right"}}
            return {"id": self.block(position)}
        if route == "get_state":
            x, y, z = self.stood
            return {"dimension": "minecraft:overworld", "block_position": {"x": x, "y": y, "z": z}}
        if route == "get_view":  # a cube of non-air blocks around the player
            r = int(payload.get("radius", 5))
            cx, cy, cz = self.stood
            voxels = []
            for x in range(cx - r, cx + r + 1):
                for z in range(cz - r, cz + r + 1):
                    for y in range(cy - r, cy + r + 1):
                        block = self.block((x, y, z))
                        if self.water and y == GROUND_Y and (x, y, z) not in self.blocks:
                            block = "minecraft:water"
                        if block != AIR:
                            voxels.append({"x": x, "y": y, "z": z, "id": block})
            return {"voxels": voxels}
        if route == "get_screen":
            joined = self.chests[self.opened]["partner"] is not None
            slots = 36 + (54 if joined else 27)
            return {"total_slots": slots, "slots": [{"slot": n, "id": AIR, "count": 0} for n in range(slots)]}
        return {}

    def take(self, item, count=1):
        if self.pack.get(item, 0) < count:
            return False
        self.pack[item] -= count
        return True

    def solid(self, cell):
        block = self.block(cell)
        return block != AIR and not any(t in block for t in ("water", "torch", "door"))

    def goto(self, _client, x, y, z, tolerance=3.0, **_kwargs):
        if tolerance < 1:  # an exact stand: a player must fit there
            assert not self.solid((x, y, z)) and not self.solid((x, y + 1, z)), (x, y, z)
            assert self.solid((x, y - 1, z)), (x, y, z)
            self.stands.append((x, y, z))
        self.stood = (x, y, z)
        self.walks.append((x, y, z))
        return True

    def reachable(self, cell):
        sx, sy, sz = self.stood
        if max(abs(sx - cell[0]), abs(sz - cell[2])) <= 1 and cell[1] in (sy, sy + 1):
            # The player is in the way: a body 0.6 wide, not always centred,
            # reaches into the columns beside its own (Minecraft: "Fail").
            return False
        for d in SUPPORT_ORDER:
            if self.solid(tuple(c + o for c, o in zip(cell, d))):
                break
        else:
            return False
        face = tuple(c + 0.5 + 0.5 * o for c, o in zip(cell, d))
        return math.dist((sx + 0.5, sy + 1.62, sz + 0.5), face) <= 4.5

    def place(self, _client, x, y, z, item):
        if not self.reachable((x, y, z)):
            self.refused.append((x, y, z))
            return False
        if not self.take(item):
            return False
        self.blocks[(x, y, z)] = item
        return True

    def place_chest(self, _client, x, y, z, item, allow_break=True):
        if not self.take(item):
            return False
        # The chest faces the player; it joins a single chest facing the same
        # way on its clockwise side, else on its counter-clockwise side.
        sx, _sy, sz = self.stood
        facing = ((sx > x) - (sx < x), (sz > z) - (sz < z))
        self.blocks[(x, y, z)] = CHEST
        self.chests[(x, y, z)] = {"facing": facing, "partner": None}
        fx, fz = facing
        for side in ((-fz, fx), (fz, -fx)):
            other = self.chests.get((x + side[0], y, z + side[1]))
            if other and other["partner"] is None and other["facing"] == facing:
                other["partner"] = (x, y, z)
                self.chests[(x, y, z)]["partner"] = (x + side[0], y, z + side[1])
                break
        return True

    def break_block(self, _client, x, y, z, current=None):
        if self.block((x, y, z)) != AIR:
            self.dug += 1
        self.blocks[(x, y, z)] = AIR
        return True

    def craft(self, _client, item, count=1):
        cost = {CHEST: 8, "minecraft:oak_door": 6}[item]
        planks = sum(n for i, n in self.pack.items() if i.endswith("_planks"))
        if planks < cost * count:
            return False
        self.pack[PLANK] -= cost * count
        self.pack[item] = self.pack.get(item, 0) + (3 if "door" in item else count)
        return True

    def hang_door(self, _client, x, y, z, item):
        self.take(item)
        self.blocks[(x, y, z)] = self.blocks[(x, y + 1, z)] = item
        return True

    def open(self, _client, position, **_kwargs):
        self.opened = tuple(position)
        return True


@pytest.fixture
def world(monkeypatch, catalog):
    def build(pack=None, height=lambda _x, _z: GROUND_Y):
        w = World(pack or {ANDESITE: 300, COBBLE: 100, PLANK: 120, "minecraft:torch": 2}, height)
        w.client = SimpleNamespace(transport=SimpleNamespace(dispatch=w.dispatch))
        monkeypatch.setattr(navigation, "goto", w.goto)
        monkeypatch.setattr(base, "robust_place", w.place)
        monkeypatch.setattr(base, "place_torch",
                            lambda c, x, y, z: w.place(c, x, y, z, "minecraft:torch"))
        monkeypatch.setattr(base, "first_available_item",
                            lambda _c, items: next((i for i in items if w.pack.get(i, 0) > 0), None))
        monkeypatch.setattr(base, "_house_door_aligned", lambda _c, x, y, z: "door" in w.block((x, y, z)))
        monkeypatch.setattr(base, "_place_north_wall_door", w.hang_door)
        monkeypatch.setattr(house_clearing, "break_house_block", w.break_block)
        monkeypatch.setattr(inventory, "get_inventory", lambda _c: dict(w.pack))
        monkeypatch.setattr(inventory, "count_item", lambda _c, item: w.pack.get(item, 0))
        monkeypatch.setattr(inventory, "craft", w.craft)
        monkeypatch.setattr(build_safety, "has_build_survival_margin", lambda _c: True)
        monkeypatch.setattr(stone_house, "fetch_stone", w.refine)
        monkeypatch.setattr(home_respawn, "withdraw_from_home_containers", lambda *_a, **_k: None)
        monkeypatch.setattr(harness_ops, "place_block_exact", w.place_chest)
        monkeypatch.setattr(harness_ops, "open_container", w.open)
        monkeypatch.setattr(harness_ops, "close_container", lambda _c: None)
        return w
    return build


def _build(w, state, passes=20):
    results = []
    for _ in range(passes):
        results.append(storehouse.run_storehouse(w.client, state, HOUSE))
        if state.custom_data["storehouse"].get("done"):
            break
    return results


def test_a1_replay_the_storehouse_goes_up_in_bounded_passes(world, catalog):
    w, state = world(), _state()
    results = _build(w, state)
    record = state.custom_data["storehouse"]
    assert record["origin"] == list(WEST_SITE) and record["done"]
    assert all(ok for ok, *_rest in results)
    # 145 stone blocks over the grass floor, 24 a pass, then door, light, three chest passes.
    assert len(results) == 7 + 1 + 1 + 3
    assert all(after > before for _ok, _detail, before, after in results)
    expected = {"floor": GRASS, "dig": AIR, "wall": POLISHED, "roof": POLISHED}
    for cell, role in storehouse.shell_plan(WEST_SITE):
        furnished = role == "dig" and any(t in w.block(cell) for t in ("door", "torch", "chest"))
        assert w.block(cell) == expected[role] or furnished, (cell, role, w.block(cell))
    ox, y, oz = WEST_SITE
    assert "door" in w.block((ox + 3, y + 1, oz))
    assert all(w.block(storehouse._at(WEST_SITE, t)) == "minecraft:torch" for t in storehouse.TORCHES)


def test_every_pair_joins_into_one_54_slot_chest_in_the_catalog(world, catalog):
    w, state = world(), _state()
    _build(w, state)
    halves = [storehouse._at(WEST_SITE, half) for first, second, _a in storehouse.CHEST_PAIRS
              for half in (first, second)]
    assert all(w.chests[half]["partner"] is not None for half in halves)
    for first, second, _aisle in storehouse.CHEST_PAIRS:
        assert w.chests[storehouse._at(WEST_SITE, first)]["partner"] == storehouse._at(WEST_SITE, second)
    assert [capacity for _pos, capacity in catalog.observed] == [54] * 6
    assert len(catalog.registered) == 6  # one row per double chest: its room counts once
    # The new room is home storage for every banking job.
    assert storehouse.home_free_slots(state, ANCHOR) == 27 + 324


def test_planks_are_crafted_into_chests_eight_apiece(world, catalog):
    w, state = world({ANDESITE: 300, COBBLE: 100, PLANK: 200, "minecraft:torch": 2}), _state()
    _build(w, state)
    assert w.pack[PLANK] == 200 - 6 - 12 * 8  # one door recipe and twelve chests


def test_no_planks_stops_at_the_chests_and_backs_off(world, catalog):
    w, state = world({ANDESITE: 300, COBBLE: 100, PLANK: 2, "minecraft:oak_door": 1,
                      "minecraft:torch": 2}), _state()
    results = _build(w, state, passes=11)
    ok, detail, before, after = results[-1]
    assert not ok and "planks" in detail and before == after
    record = state.custom_data["storehouse"]
    assert not record.get("done") and record["next_attempt"] > time.time()


def test_no_stone_places_nothing_and_level_ground_is_not_progress(world, catalog):
    w, state = world({COBBLE: 64}), _state()  # only the cobblestone reserve
    ok, detail, before, after = storehouse.run_storehouse(w.client, state, HOUSE)
    found = len(storehouse.shell_plan(WEST_SITE)) - 145  # grass floor and open interior
    assert not ok and "out of spare stone" in detail and before == after == found
    assert state.custom_data["storehouse"]["next_attempt"] > time.time()


def test_no_site_in_view_backs_off_a_day(world, catalog):
    w, state = world(), _state()
    w.water = True
    now = time.time()
    ok, detail, _before, _after = storehouse.run_storehouse(w.client, state, HOUSE, now=now)
    assert not ok and "no dry" in detail
    record = state.custom_data["storehouse"]
    assert record["next_attempt"] == now + storehouse.NO_SITE_RETRY_SECONDS and "origin" not in record


@pytest.mark.parametrize("half", [0, 1])
def test_a_finished_storehouse_rechecks_and_replaces_a_broken_chest(world, catalog, half):
    w, state = world({ANDESITE: 300, COBBLE: 100, PLANK: 200, "minecraft:torch": 2}), _state()
    _build(w, state)
    ok, detail, before, after = storehouse.run_storehouse(w.client, state, HOUSE)
    assert not ok and "complete" in detail and before == after
    lost = storehouse._at(WEST_SITE, storehouse.CHEST_PAIRS[0][half])
    w.blocks[lost] = AIR
    del w.chests[lost]
    w.chests[storehouse._at(WEST_SITE, storehouse.CHEST_PAIRS[0][1 - half])]["partner"] = None
    ok, detail, _before, _after = storehouse.run_storehouse(w.client, state, HOUSE)
    assert ok and "6/6" in detail and w.chests[lost]["partner"] is not None


def test_a_furnishing_in_a_shell_cell_is_kept_as_part_of_the_wall(world, catalog):
    w, state = world(), _state(storehouse={"origin": list(WEST_SITE)})
    ox, y, oz = WEST_SITE
    w.blocks[(ox, y + 1, oz + 4)] = "minecraft:furnace"
    _build(w, state)
    assert w.block((ox, y + 1, oz + 4)) == "minecraft:furnace"
    assert state.custom_data["storehouse"]["done"]


def test_a1_replay_the_storehouse_is_cut_and_filled_into_a_hillside(world, catalog):
    w = world({ANDESITE: 400, COBBLE: 100, PLANK: 120, "minecraft:torch": 2}, _slope)
    state = _state()
    _build(w, state, passes=30)
    record = state.custom_data["storehouse"]
    assert record["done"]
    origin, footing = tuple(record["origin"]), record["footing"]
    assert w.dug > 0  # the slope was dug out of the room
    for cell, role in storehouse.shell_plan(origin, footing):
        block = w.block(cell)
        if role == "dig":
            assert block == AIR or "torch" in block or "door" in block or block == CHEST, (cell, block)
        elif role in ("wall", "roof", "fill"):
            assert block == POLISHED, (cell, role, block)
        else:
            assert block in (GRASS, POLISHED), (cell, block)
    halves = [storehouse._at(origin, half) for first, second, _a in storehouse.CHEST_PAIRS
              for half in (first, second)]
    assert all(w.chests[half]["partner"] is not None for half in halves)


def test_a_block_that_will_not_dig_out_stops_the_pass(world, catalog, monkeypatch):
    w = world({ANDESITE: 400, COBBLE: 100, PLANK: 120, "minecraft:torch": 2}, _slope)
    monkeypatch.setattr(house_clearing, "break_house_block", lambda *_a, **_k: False)  # nothing gives
    state = _state()
    results = _build(w, state, passes=12)
    assert any("could not dig out" in detail for _ok, detail, _b, _a in results)
    assert not state.custom_data["storehouse"].get("done")


# --- standing within reach -----------------------------------------------------------

def test_never_from_the_cells_own_column_and_never_beyond_reach():
    cell = (100, 64, 100)
    assert not storehouse.works_from(cell, cell)  # standing in the hole it must fill
    assert not storehouse.works_from((100, 66, 100), cell)  # or above it
    assert storehouse.works_from((101, 65, 100), cell)  # on the floor beside it
    # Eyes within reach, but feet over 4 blocks off: the placement helper would walk away.
    assert storehouse._eye_reach((101, 60, 100), cell) <= storehouse.REACH
    assert not storehouse.works_from((101, 60, 100), cell)
    # Live A1 2026-12-10: walked off to (-390,73,-17) for (-394,74,-19).
    assert not storehouse.works_from((-390, 73, -17), (-394, 74, -19))
    # Live A1 2026-12-10 19:12: "Placement rejected by Minecraft: Fail" for
    # (-389,74,-20) from (-389,74,-19): the player's body reached into it.
    assert not storehouse.works_from((-389, 74, -19), (-389, 74, -20))
    assert storehouse.works_from((-389, 74, -18), (-389, 74, -20))  # two off is fine
    for stand in [(100 + dx, 64 + dy, 100 + dz) for dx in range(-5, 6) for dy in range(-3, 4)
                  for dz in range(-5, 6)]:
        if storehouse.works_from(stand, cell):
            eye = (stand[0] + 0.5, stand[1] + 1.62, stand[2] + 0.5)
            faces = [(100.5 + 0.5 * a, 64.5 + 0.5 * b, 100.5 + 0.5 * c) for a, b, c in SUPPORT_ORDER]
            assert max(math.dist(eye, face) for face in faces) <= 4.5  # every face the bridge may use


def test_stands_have_room_and_solid_support_and_lie_inside_the_view():
    cell = (100, 64, 100)  # a floor hole: grass below it at 63
    blocks = {(x, 63, z): GRASS for x in range(94, 107) for z in range(94, 107)}
    blocks[(102, 64, 100)] = COBBLE  # a block where a player's feet would go
    blocks[(99, 63, 101)] = "minecraft:water"
    blocks[(101, 63, 101)] = "minecraft:oak_leaves"
    spots = storehouse.stand_spots(blocks, ((100, 64, 100), 6), cell)
    assert spots and all(storehouse.works_from(spot, cell) for spot in spots)
    assert all(blocks.get((x, y - 1, z)) in (GRASS, COBBLE) for x, y, z in spots)
    assert (102, 65, 100) in spots  # standing on the cobblestone is fine
    assert (102, 64, 100) not in spots and (99, 64, 101) not in spots and (101, 64, 101) not in spots
    assert not storehouse.stand_spots(blocks, ((150, 64, 150), 6), cell)  # nothing seen there


def test_a1_replay_standing_in_the_floor_hole_it_must_fill(world, catalog):
    # Live A1 2026-12-10 15:01: the bot stood in (-394,74,-19), a floor cell over
    # lower ground, and the placement there was refused as out of reach.
    w = world(height=lambda x, z: GROUND_Y - 1 if (x, z) == (92, 102) else GROUND_Y)
    hole = (92, GROUND_Y, 102)
    w.stood = hole
    placed, reason = storehouse._build_shell(w.client, _state(), [(hole, "floor")])
    assert (placed, reason) == (1, "") and w.block(hole) == POLISHED
    assert w.stood != hole and storehouse.works_from(w.stood, hole)


def test_a1_replay_the_hillside_build_is_never_refused_for_reach(world, catalog):
    w = world({ANDESITE: 400, COBBLE: 100, PLANK: 120, "minecraft:torch": 2}, _slope)
    state = _state()
    _build(w, state, passes=30)
    assert state.custom_data["storehouse"]["done"] and not w.refused
    tops = storehouse.shell_tops(tuple(state.custom_data["storehouse"]["origin"]))
    assert not [stand for stand in w.stands if (stand[0], stand[1] - 1, stand[2]) in tops]  # never on its own roof
    # One stand serves a run of cells: walls go round the ring, stands reach ahead.
    assert len(w.walks) < len(storehouse.shell_plan(tuple(state.custom_data["storehouse"]["origin"]))) / 3


def test_no_stand_in_reach_stops_the_pass_with_the_reason(world, catalog, monkeypatch):
    w = world()
    monkeypatch.setattr(storehouse, "stand_spots", lambda *_a: [])
    w.stood = (92, GROUND_Y + 1, 120)  # 18 blocks off: the approach does not help either
    monkeypatch.setattr(navigation, "goto", lambda *_a, **_k: False)
    placed, reason = storehouse._build_shell(w.client, _state(), [((92, GROUND_Y + 1, 102), "wall")])
    assert placed == 0 and reason == "no stand within reach of (92, 65, 102)"


@pytest.mark.parametrize("dx, dz", [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)])
@pytest.mark.parametrize("dy, ok", [(0, False), (-1, False), (1, True), (-2, True)])
def test_never_beside_the_cell_at_body_height(dx, dz, dy, ok):
    """Feet or head level beside the cell (diagonals too) puts the body in it."""
    cell = (100, 64, 100)
    stand = (100 + dx, 64 + dy, 100 + dz)  # dy=1: standing on the cell's level; -2: two below
    assert storehouse.works_from(stand, cell) is ok


def _roof_job(world, monkeypatch, gaps, outcome="stalled"):
    w, state = world(), _state(storehouse={"origin": list(WEST_SITE)})
    for cell, role in storehouse.shell_plan(WEST_SITE):
        if role in ("wall", "roof") and cell not in gaps:
            w.blocks[cell] = COBBLE
    attempts = []
    original = storehouse._get_in_reach

    def reach(client, cell, *args, **kwargs):
        if cell in gaps:
            attempts.append(cell)
            client._last_navigation_outcome = outcome
            return False
        return original(client, cell, *args, **kwargs)

    monkeypatch.setattr(storehouse, "_get_in_reach", reach)
    return w, state, attempts


def test_stalled_outer_roof_allows_enclosed_lit_storage_then_retries_caps(world, catalog, monkeypatch):
    gaps = [(90, 68, z) for z in range(100, 105)]
    w, state, attempts = _roof_job(world, monkeypatch, gaps)
    record = state.custom_data["storehouse"]
    ok, detail, before, after = storehouse.run_storehouse(w.client, state, HOUSE)
    assert not ok and "no stand" in detail and before == after
    assert attempts == gaps[:storehouse.MAX_STAND_MISSES]
    _build(w, state, passes=2)
    assert record["door"] and record["lit"] == 2 and not catalog.observed
    _build(w, state, passes=1)
    assert len(catalog.observed) == storehouse.PAIRS_PER_PASS
    _build(w, state, passes=2)
    assert len(record["pairs"]) == 6 and not record["done"]
    _build(w, state, passes=1)
    assert attempts[storehouse.MAX_STAND_MISSES] == gaps[1]
    w.blocks.update(dict.fromkeys(gaps, COBBLE))
    _build(w, state, passes=1)
    assert record["done"] and len(w.chests) == 12 and not w.dug


def test_roof_retries_another_cell_but_stops_on_defense(world, monkeypatch):
    gap, next_cell = (90, 68, 100), (90, 68, 101)
    w, state, _ = _roof_job(world, monkeypatch, [gap])
    w.blocks[next_cell] = AIR
    ok, _, before, after = storehouse.run_storehouse(w.client, state, HOUSE)
    assert ok and after == before + 1 and w.block(next_cell) == POLISHED
    w, state, attempts = _roof_job(world, monkeypatch, [gap, next_cell], "defense_abort")
    assert not storehouse.run_storehouse(w.client, state, HOUSE)[0] and attempts == [gap]


@pytest.mark.parametrize("damage", [AIR, "minecraft:void_air", "minecraft:water", ""])
def test_stalled_trim_never_bypasses_damaged_or_unverified_ceiling(world, monkeypatch, damage):
    w, state, _ = _roof_job(world, monkeypatch, [(90, 68, 100), (92, 68, 102)])
    state.custom_data["storehouse"]["furnish_first"] = True
    w.blocks[(92, 68, 102)] = damage
    _build(w, state, passes=2)
    assert not state.custom_data["storehouse"].get("door") and not w.chests


def test_single_open_chest_is_catalogued_without_credit_for_a_whole_pair(world, catalog, monkeypatch):
    w, state = world(), _state()
    _build(w, state, passes=9)
    def unjoined(client, pos, **kwargs):
        w.chests[pos]["partner"] = None
        return w.open(client, pos)
    monkeypatch.setattr(harness_ops, "open_container", unjoined)
    ok, _, before, after = storehouse.run_storehouse(w.client, state, HOUSE)
    assert not ok and before == after and not state.custom_data["storehouse"]["pairs"]
    assert catalog.observed[0][1] == 27 and "paired_coordinates" not in catalog.registered[0][1]["metadata"]
    assert len(catalog.observed) == 2
    monkeypatch.setattr(harness_ops, "open_container", w.open)
    assert storehouse.run_storehouse(w.client, state, HOUSE)[0]
    assert len(state.custom_data["storehouse"]["pairs"]) == storehouse.PAIRS_PER_PASS


def test_occupied_doorway_is_kept(world, monkeypatch):
    w, state, _ = _roof_job(world, monkeypatch, [])
    cell = storehouse._at(WEST_SITE, (storehouse.DOOR_DX, 2, 0))
    w.blocks[cell] = CHEST
    assert not storehouse.run_storehouse(w.client, state, HOUSE)[0] and w.block(cell) == CHEST
