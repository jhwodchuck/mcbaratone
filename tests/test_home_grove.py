"""A grove planted around home keeps charcoal wood within the harvester's reach."""

import math
from types import SimpleNamespace

import pytest

from baritone_client.automator import home_grove as grove

HOME = (0, 64, 0)
GRASS = "minecraft:grass_block"


class Flat:
    """Grass at y=63 everywhere, air above, with per-cell overrides."""

    def __init__(self):
        self.cells = {}

    def __call__(self, cell):
        if cell in self.cells:
            return self.cells[cell]
        y = cell[1]
        return GRASS if y == 63 else ("minecraft:dirt" if y < 63 else "minecraft:air")


def test_ring_stays_clear_of_the_house_and_inside_the_harvesters_reach():
    columns = grove.ring_columns(HOME)
    distances = [math.hypot(x, z) for x, z in columns]
    assert columns and all(grove.RING_MIN <= d <= grove.RING_MAX for d in distances)
    assert distances == sorted(distances)
    assert grove.NEAR < 64  # charcoal_wood.REACH
    assert all(x % grove.SPACING == 0 and z % grove.SPACING == 0 for x, z in columns)


def test_flat_natural_ground_takes_a_sapling_at_homes_height():
    assert grove.planting_cell(Flat(), 12, 0, HOME) == (12, 64, 0)


def test_ground_a_little_lower_is_still_in_the_band():
    """The harvester takes a trunk whose base is at most two below home."""
    world = Flat()
    for y in (62, 63):
        world.cells[(12, y, 0)] = "minecraft:air"
    world.cells[(12, 61, 0)] = GRASS
    assert grove.planting_cell(world, 12, 0, HOME) == (12, 62, 0)
    world.cells[(12, 61, 0)] = "minecraft:air"
    world.cells[(12, 60, 0)] = GRASS
    assert grove.planting_cell(world, 12, 0, HOME) is None


@pytest.mark.parametrize("case", ["hillside", "hollow", "stone", "path", "torch", "farm", "water", "canopy"])
def test_unsuitable_columns_are_refused(case):
    world = Flat()
    if case == "hillside":  # the slope rises past the band: the trunk would sit too high
        for y in range(63, 70):
            world.cells[(12, y, 0)] = GRASS
    elif case == "hollow":  # the land drops below the band
        for y in range(58, 64):
            world.cells[(12, y, 0)] = "minecraft:air"
    elif case == "stone":
        world.cells[(12, 63, 0)] = "minecraft:stone"
    elif case == "path":
        world.cells[(12, 63, 0)] = "minecraft:dirt_path"
    elif case == "torch":  # a base-lighting torch stands there
        world.cells[(12, 64, 0)] = "minecraft:torch"
    elif case == "farm":
        world.cells[(13, 63, 0)] = "minecraft:farmland"
    elif case == "water":
        world.cells[(12, 63, 1)] = "minecraft:water"
    else:  # leaves overhead would stop the tree growing
        world.cells[(12, 69, 0)] = "minecraft:oak_leaves"
    assert grove.planting_cell(world, 12, 0, HOME) is None


def test_grass_or_flowers_in_the_cell_do_not_stop_planting():
    world = Flat()
    world.cells[(12, 64, 0)] = "minecraft:short_grass"
    world.cells[(12, 68, 0)] = "minecraft:poppy"
    assert grove.planting_cell(world, 12, 0, HOME) == (12, 64, 0)


def _logs(x, z, base, height=4):
    return [{"x": x, "y": base + dy, "z": z} for dy in range(height)]


def test_standing_wood_counts_trunks_and_saplings_the_harvester_could_use():
    logs = (
        _logs(20, 0, 64)              # counted
        + _logs(0, 25, 62)            # counted: base two below home
        + _logs(30, 0, 70)            # on a hill above the band
        + _logs(5, 0, 64)             # inside the house clearance
        + _logs(50, 0, 64)            # beyond the grove
        + _logs(-20, 0, 64, height=2)  # a stump, not a trunk
    )
    saplings = [{"x": 0, "y": 64, "z": -16}, {"x": 0, "y": 75, "z": 16}, {"x": "?", "y": 64, "z": 0}]
    assert grove.standing_wood(logs, saplings, HOME) == 3


def test_farm_bed_and_mine_mouth_are_kept_clear():
    state = SimpleNamespace(custom_data={
        "base_location": [0, 64, 0],
        "food_worker": {"farm_plots": [[16, 64, 0]]},
        "iron_stockpile": {"entrance": [0, 64, 16], "spine": [[0, 60, 20], [0, 59, 21]]},
    })
    avoid = grove.keep_clear(state)
    assert ((16, 64, 0), grove.BASE_CLEARANCE) in avoid
    assert ((0, 64, 16), grove.MINE_CLEARANCE) in avoid and ((0, 60, 20), grove.MINE_CLEARANCE) in avoid
    cells = grove.choose_cells(Flat(), HOME, avoid, {}, 50, 0.0)
    assert cells
    for x, _y, z in cells:
        assert math.hypot(x - 16, z) >= grove.BASE_CLEARANCE
        assert math.hypot(x, z - 16) >= grove.MINE_CLEARANCE


def test_choose_cells_skips_refused_columns_for_a_day_and_walks_round_the_ring():
    world = Flat()
    world.cells[(12, 63, 0)] = "minecraft:stone"
    rejected = {}
    cells = grove.choose_cells(world, HOME, [], rejected, 4, 100.0)
    assert len(cells) == 4 and (12, 64, 0) not in cells
    assert rejected == {"12,0": 100.0 + grove.REJECT_SECONDS}
    angles = [math.atan2(z, x) for x, _y, z in cells]
    assert angles == sorted(angles)
    looked = []

    def counting(cell):
        looked.append(cell)
        return world(cell)

    grove.choose_cells(counting, HOME, [], rejected, 4, 200.0)
    assert not any(cell[0] == 12 and cell[2] == 0 for cell in looked)


def test_probes_are_bounded_when_nothing_is_plantable():
    rejected = {}
    cells = grove.choose_cells(lambda _cell: "minecraft:stone", HOME, [], rejected, 8, 0.0)
    assert cells == [] and len(rejected) == grove.PROBES


@pytest.fixture
def home(monkeypatch):
    world = Flat()
    live = {"health": 20, "food_level": 20, "world_time": 1000, "is_dead": False,
            "dimension": "minecraft:overworld", "block_position": {"x": 0, "y": 64, "z": 0}}
    inventory, stored, placed, trips, finds = {}, {"minecraft:oak_sapling": 62}, [], [], []
    trees = {"logs": [], "saplings": []}

    def dispatch(route, payload):
        if route == "get_state":
            return live
        if route == "get_block":
            return {"id": world(tuple(payload[a] for a in ("x", "y", "z")))}
        if route == "find_blocks":
            finds.append(payload)
            sapling_search = any(b.endswith("_sapling") for b in payload["blocks"])
            return {"found": trees["saplings" if sapling_search else "logs"]}
        pytest.fail(f"unexpected route {route}")

    def withdraw(_client, _state, item, wanted, **_kw):
        take = min(stored.get(item, 0), max(0, wanted - inventory.get(item, 0)))
        stored[item] = stored.get(item, 0) - take
        inventory[item] = inventory.get(item, 0) + take

    def place(_client, x, y, z, item, allow_break=True):
        placed.append(((x, y, z), item, allow_break))
        world.cells[(x, y, z)] = item
        inventory[item] -= 1
        return True

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch), _protected_home_anchor=HOME)
    state = SimpleNamespace(custom_data={"base_location": list(HOME)})
    monkeypatch.setattr("baritone_client.common.inventory.count_item", lambda _c, item: inventory.get(item, 0))
    monkeypatch.setattr("baritone_client.common.combat.scan_for_threats", lambda *_a, **_kw: [])
    monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers", withdraw)
    monkeypatch.setattr("baritone_client.common.harness_ops.place_block_exact", place)
    monkeypatch.setattr(grove, "_travel", lambda _c, *xyz: trips.append(xyz) or True)
    return SimpleNamespace(client=client, state=state, world=world, live=live, inventory=inventory,
                           stored=stored, placed=placed, trips=trips, trees=trees, finds=finds)


def test_a1_replay_bare_home_plants_saplings_from_storage_and_comes_back(home):
    """A1 2026-12-10: no tree within 43 m, 62 oak saplings banked at home."""
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == grove.BATCH
    assert home.stored["minecraft:oak_sapling"] == 62 - grove.BATCH  # only what was needed
    assert home.inventory["minecraft:oak_sapling"] == 0
    for cell, item, _allow_break in home.placed:
        assert item == "minecraft:oak_sapling" and cell[1] == 64
        assert grove.RING_MIN <= math.hypot(cell[0], cell[2]) <= grove.RING_MAX
    assert home.trips[-1] == HOME
    record = home.state.custom_data[grove.KEY]
    assert record["planted"] == grove.BATCH and record["standing"] == 0
    assert all(p["radius"] == int(grove.NEAR) + 8 for p in home.finds)


def test_one_attempt_an_hour(home):
    grove.plant_home_grove(home.client, home.state, HOME, now=1000.0)
    planted = len(home.placed)
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0 + 600) == 0
    assert len(home.placed) == planted and len(home.finds) == 2
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0 + 3700) > 0


def test_a_grown_grove_is_left_alone_for_hours(home):
    home.trees["logs"] = [row for i in range(grove.TARGET) for row in _logs(12 + 2 * i, 4, 64)]
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == 0
    assert not home.placed and home.stored["minecraft:oak_sapling"] == 62 and not home.trips
    assert home.state.custom_data[grove.KEY]["next_attempt"] == 1000.0 + grove.FULL_RETRY_SECONDS


def test_only_the_shortfall_is_planted(home):
    home.trees["saplings"] = [{"x": 0, "y": 64, "z": -12 - i} for i in range(grove.TARGET - 3)]
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == 3


@pytest.mark.parametrize("case", ["night", "hurt", "hungry", "nether", "dead"])
def test_unsafe_moments_plant_nothing(home, case):
    home.live.update({
        "night": {"world_time": 14000}, "hurt": {"health": 12}, "hungry": {"food_level": 8},
        "nether": {"dimension": "minecraft:the_nether"}, "dead": {"is_dead": True},
    }[case])
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == 0
    assert not home.placed and not home.trips and not home.finds


def test_nothing_to_plant_says_so(home, capsys):
    home.stored.clear()
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == 0
    assert "no saplings" in capsys.readouterr().out
    assert home.trips[-1] == HOME  # the storage visit still ends at home


def test_a_rejected_placement_is_not_counted(home, monkeypatch):
    monkeypatch.setattr("baritone_client.common.harness_ops.place_block_exact", lambda *_a, **_k: False)
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == 0
    assert home.state.custom_data[grove.KEY]["planted"] == 0
    assert home.trips[-1] == HOME


def test_grass_in_the_cell_is_cleared_but_nothing_else_is(home):
    home.world.cells[(12, 64, 0)] = "minecraft:short_grass"
    grove.plant_home_grove(home.client, home.state, HOME, now=1000.0)
    allow = {cell: allow_break for cell, _item, allow_break in home.placed}
    assert allow[(12, 64, 0)] is True
    assert not any(flag for cell, flag in allow.items() if cell != (12, 64, 0))


def test_any_sapling_kind_in_storage_is_used(home):
    home.stored.clear()
    home.stored.update({"minecraft:birch_sapling": 3, "minecraft:spruce_sapling": 9})
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == grove.BATCH
    kinds = [item for _cell, item, _flag in home.placed]
    assert kinds.count("minecraft:birch_sapling") == 3 and kinds.count("minecraft:spruce_sapling") == 5


def test_no_home_anchor_means_no_grove(home):
    home.client._protected_home_anchor = None
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == 0
    assert not home.finds


def test_each_spot_is_reached_on_supervised_travel_first(home):
    grove.plant_home_grove(home.client, home.state, HOME, now=1000.0)
    assert home.trips[:-1] == [cell for cell, _item, _flag in home.placed]


def test_an_unreachable_spot_is_skipped(home, monkeypatch):
    monkeypatch.setattr(grove, "_travel", lambda _c, *xyz: home.trips.append(xyz) or xyz == HOME)
    assert grove.plant_home_grove(home.client, home.state, HOME, now=1000.0) == 0
    assert not home.placed and home.trips[-1] == HOME
