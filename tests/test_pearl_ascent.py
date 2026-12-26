"""Bounded rock ascent and direct, local-only crafting in a synthetic pocket."""

import pytest

from baritone_client.common import pearl_ascent as a
from baritone_client.common.tasks import PlayerDeathDetected

START = (1, 30, -50)
HOME = (0, 74, 0)
WALL = (-30, -30, 30, 30, 74)
TABLE = (2, 30, -50)
GOAL = (1, 35, -50)


class World:
    def __init__(self):
        self.transport = self
        self.pos = START
        self.precise = (1.5, 30., -49.5)
        self.blocks = {START: "minecraft:cave_air", TABLE: "minecraft:air",
                       (1, 31, -50): "minecraft:air", (2, 31, -50): "minecraft:air"}
        self.pack = [dict(slot=i, id="minecraft:air", count=0) for i in range(36)]
        for i, (item, count) in enumerate(((a.STONE, 1), (a.TABLE, 1), (a.STICK, 3), (a.COBBLE, 60))):
            self.pack[i].update(id=item, count=count)
        self.pack[0]["damage"] = 105
        self.placed = []
        self.selected = []
        self.crafted = 0
        self.safe = True
        self.wet = False

    def dispatch(self, cmd, params):
        if cmd == "get_inventory":
            return dict(snapshot_valid=True, inventory=self.pack)
        if cmd == "get_state":
            return dict(position=dict(zip("xyz", self.precise)), block_position=dict(zip("xyz", self.pos)), dimension="minecraft:overworld",
                        is_on_ground=True, game_mode="survival", is_dead=False, is_pathing=False,
                        path_calculating=False, on_fire=False, eyes_in_water=False, health=20,
                        food_level=19, has_gui=False, is_using_item=False)
        if cmd == "find_blocks":
            assert params["blocks"] == ["minecraft:lava"]
            rows = [dict(x=x, y=y, z=z, block=b) for (x, y, z), b in self.blocks.items()
                    if b == "minecraft:lava"]
            return dict(found=rows, count=len(rows), complete=True,
                        center=params["center"], dimension="minecraft:overworld")
        if cmd == "get_view":
            r = params["radius"]
            return dict(voxels=[dict(x=x, y=y, z=z, id=b) for (x, y, z), b in self.blocks.items()
                                if abs(y-30) <= r and b not in a.pearl_recovery.AIR]
                        + [dict(x=1, y=29, z=-50, id="minecraft:stone")])
        if cmd == "get_block":
            cell = tuple(params[k] for k in "xyz")
            return dict(id=self.blocks.get(cell, "minecraft:stone"), loaded=True,
                        state=dict(waterlogged=self.wet))
        if cmd == "close_screen":
            return {}
        pytest.fail(cmd)

    def place(self, client, cell):
        assert self.pack[1]["count"] == 1
        self.placed.append(cell)
        self.blocks[cell] = a.TABLE
        self.pack[1].update(id="minecraft:air", count=0)
        return True

    def craft(self, client, item):
        self.crafted += 1
        self.pack[4].update(id=item, count=1, damage=0)
        self.pack[2]["count"] -= 2
        self.pack[3]["count"] -= 3
        return True

    def leg(self):
        return a.next_leg(self, START, HOME, WALL)


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(a, "emit_diagnostic", lambda *a, **k: None)
    monkeypatch.setattr(a.pearl_shelter, "_safe", lambda c, p: w.safe and w.pos == p)
    monkeypatch.setattr(a.workstation_ledger, "place_temporary", w.place)
    monkeypatch.setattr(a.crafting_workstation, "_interact_with_table", lambda c, p: p == TABLE)
    monkeypatch.setattr(a.crafting_grid, "craft_catalog_recipe", w.craft)
    monkeypatch.setattr(a.inventory, "select_item", lambda c, item, *, slot, allow_swap:
                        w.selected.append(slot) or True)
    return w


def test_crafts_once_selects_fresh_twin_and_chooses_vertical_leg(world):
    assert world.leg() == GOAL
    assert world.leg() == GOAL
    assert world.placed == [TABLE] and world.crafted == 1
    assert world.selected == [4, 4]


def test_existing_table_prevents_duplicate(world):
    world.blocks[TABLE] = a.TABLE
    assert world.leg() == GOAL
    assert not world.placed and world.crafted == 1


def test_prior_stall_rotates_to_neighbor_without_losing_height(world):
    world._pearl_egress_last = GOAL
    goal = world.leg()
    assert goal != GOAL and goal[1] == GOAL[1]
    assert goal[::2] != TABLE[::2]


@pytest.mark.parametrize("block", ["minecraft:lava", "minecraft:water", "minecraft:sand",
                                   "minecraft:chest", "minecraft:gravel", "minecraft:oak_planks"])
def test_refuse_unsafe_cap(world, block):
    world.blocks[1, 37, -50] = block
    leg = world.leg()
    # No vertical leg under the cap; a dry sideways bore leads away from it.
    assert leg[1] == START[1] and 2 <= abs(leg[0] - 1) + abs(leg[2] + 50) <= 4
    for h in range(32, 38):
        assert world.blocks.get((leg[0], h, leg[2]), "minecraft:stone") != block


def _lake(world, radius, floor=34):
    for dx in range(-radius, radius + 1):
        for dz in range(-radius, radius + 1):
            for h in range(floor, floor + 4):
                world.blocks[1 + dx, h, -50 + dz] = "minecraft:water"


def test_lake_over_every_nearby_column_waits(world):
    _lake(world, 6)
    assert world.leg() is None


def test_lake_above_tunnels_sideways_to_a_dry_shaft(world):
    """Live A1 2026-12-18: water four blocks above the climb and its neighbours."""
    _lake(world, 2)
    world.blocks[2, 34, -50] = "minecraft:stone"  # a single dry pillar is not enough
    leg = world.leg()
    assert leg[1] == START[1] and abs(leg[0] - 1) + abs(leg[2] + 50) == 4
    assert world._pearl_side_from == START


def test_wet_bore_is_never_tunnelled(world):
    _lake(world, 2)
    for i, j in a.pearl_recovery.SIDES:
        world.blocks[1 + i, 30, -50 + j] = "minecraft:water"
    assert world.leg() is None


def test_side_leg_does_not_walk_back(world):
    _lake(world, 2)
    world._pearl_side_from = (5, 30, -50)
    leg = world.leg()
    assert leg and leg[0] <= 1


def test_no_mutation_inside_wall_or_close_to_landing(world):
    assert a.next_leg(world, (0, 30, 0), HOME, WALL) is None
    assert a.next_leg(world, START, HOME, WALL, (1, 34, -50)) is None
    assert not world.placed and not world.selected


def test_no_table_replacement_needed_if_wear_reserve_suffices(world):
    world.pack[2]["count"] = 1
    assert world.leg() == GOAL
    world.pack[0]["damage"] = 129
    assert world.leg() is None
    assert not world.placed and world.selected == [0]


def test_uncertain_craft_stops(world, monkeypatch):
    monkeypatch.setattr(a.crafting_grid, "craft_catalog_recipe", lambda *_: True)
    assert world.leg() is None
    assert not world.selected


def test_unsafe_workshop_stops(world):
    world.safe = False
    assert world.leg() is None
    assert not world.placed


def test_survival_interrupt_propagates(world, monkeypatch):
    def death(*a):
        raise PlayerDeathDetected("dead")

    monkeypatch.setattr(a.crafting_grid, "craft_catalog_recipe", death)
    with pytest.raises(PlayerDeathDetected):
        world.leg()


def test_edge_stance_uses_supported_table_across_open_gap(world, monkeypatch):
    world.precise = (1.965, 30., -49.5)
    for h in (29, 30, 31):
        world.blocks[(0, h, -50)] = "minecraft:air"
    target = (-1, 30, -50)
    world.blocks[target] = world.blocks[(-1, 31, -50)] = "minecraft:air"
    monkeypatch.setattr(a.crafting_workstation, "_interact_with_table", lambda c, p: p == target)
    assert world.leg() == GOAL
    assert world.placed == [target] and world.crafted == 1


def test_edge_stance_never_places_through_a_wall(world):
    world.precise = (1.965, 30., -49.5)
    world.blocks[(-1, 30, -50)] = world.blocks[(-1, 31, -50)] = "minecraft:air"
    assert a._table(world, START, 1) is None
    assert not world.placed


class Stocked(World):
    """Live A1 2026-12-18: full hotbar, cobblestone behind it in slot 9."""

    def __init__(self, hotbar):
        super().__init__()
        self.pack[0].update(id=a.STONE, count=1, damage=49)
        for i, item in enumerate(hotbar, start=1):
            self.pack[i].update(id=item, count=1)
            self.pack[i].pop("damage", None)
        self.pack[9].update(id=a.COBBLE, count=37)
        self.clicks = []

    def dispatch(self, cmd, params):
        if cmd == "get_inventory":
            return dict(snapshot_valid=True, inventory=self.pack, selected_slot=0)
        if cmd == "inventory_click":
            self.clicks.append(params)
            src, dst = params["slot"], params["button"]
            moved = {k: v for k, v in self.pack[src].items() if k != "slot"}
            self.pack[src] = dict(self.pack[dst], slot=src)
            self.pack[dst] = dict(moved, slot=dst)
            return {}
        return super().dispatch(cmd, params)


A1_HOTBAR = ("minecraft:bow", "minecraft:iron_boots", "minecraft:polished_andesite_stairs",
             "minecraft:iron_boots", "minecraft:iron_chestplate", "minecraft:bucket",
             "minecraft:stone_bricks", "minecraft:stone_sword")


def test_throwaway_moves_into_hotbar_over_spare_armor(world):
    w = Stocked(A1_HOTBAR)
    assert a._stock_hotbar(w)
    assert w.clicks == [dict(slot=9, type="SWAP", button=2)]
    assert w.pack[2]["id"] == a.COBBLE and w.pack[9]["id"] == "minecraft:iron_boots"
    assert w.pack[0]["id"] == a.STONE  # the selected pick never moves
    assert a._stock_hotbar(w) and len(w.clicks) == 1


def test_empty_hotbar_slot_preferred_and_weapons_kept(world):
    w = Stocked(("minecraft:bow", "minecraft:iron_sword", "minecraft:shield", "minecraft:air"))
    w.pack[4].update(count=0)
    assert a._stock_hotbar(w)
    assert w.clicks[0]["button"] == 4


def test_hotbar_of_keepers_is_left_alone(world):
    w = Stocked(("minecraft:bow", "minecraft:iron_sword", "minecraft:shield", "minecraft:iron_pickaxe",
                 "minecraft:water_bucket", "minecraft:ender_pearl", "minecraft:crossbow",
                 "minecraft:diamond_axe"))
    assert a._stock_hotbar(w) and not w.clicks


def test_unverified_swap_blocks_the_leg(world, monkeypatch):
    w = Stocked(A1_HOTBAR)
    w.dispatch = lambda cmd, params: ({} if cmd == "inventory_click"
                                      else Stocked.dispatch(w, cmd, params))
    w.transport = w
    assert not a._stock_hotbar(w)


def test_leg_after_stocking_the_hotbar(world, monkeypatch):
    w = Stocked(A1_HOTBAR)
    assert w.leg() == GOAL
    assert w.clicks and w.pack[2]["id"] == a.COBBLE



@pytest.mark.parametrize("plain,confirmed,expected", [
    (True, True, True), (False, True, False), (True, False, False),
])
def test_missing_pick_crafts_verified_sticks_from_carried_planks(
        world, monkeypatch, plain, confirmed, expected):
    from types import SimpleNamespace

    world.pack[0].update(id="minecraft:oak_planks", count=4)
    world.pack[2].update(id="minecraft:air", count=0)
    world.pack[3]["count"] = 7
    world.blocks[TABLE] = a.TABLE
    monkeypatch.setattr(a.crafting_grid, "open_player_grid", lambda client: True)
    menu = SimpleNamespace(grid_size=4, ingredients={9} if plain else set(),
                           slots={slot: ("minecraft:air", 0) for slot in range(9, 45)})
    menu.slots[9] = ("minecraft:oak_planks", 4)
    monkeypatch.setattr(a.crafting_grid, "read_menu", lambda *a, **kw: menu)

    def craft(client, item, placements, *, output_per_recipe, player):
        assert item == a.STICK and player and output_per_recipe == 4
        assert placements == [("minecraft:oak_planks", 1), ("minecraft:oak_planks", 3)]
        assert plain
        if confirmed:
            world.pack[0]["count"] -= 2
            world.pack[2].update(id=a.STICK, count=4)
        return True

    monkeypatch.setattr(a.crafting_grid, "craft_recipe", craft)
    assert a.prepare_pick(world) is expected
    assert world.crafted == int(expected)
    assert world.pack[3]["count"] == (4 if expected else 7)
    assert world.selected == ([4] if expected else [])
    assert not world.placed


def test_lava_above_next_leg_turns_early_on_supported_floor(world):
    world.blocks[1, 42, -50] = "minecraft:lava"
    world.blocks[1, 41, -49] = "minecraft:lava"
    leg = world.leg()
    assert leg[1] == START[1] and leg[::2] != (1, -48)
    for i, j in a.pearl_recovery.SIDES:
        world.blocks[1 + i, 29, -50 + j] = "minecraft:air"
    assert world.leg() is None


def test_unknown_lava_scan_denies_climb(world, monkeypatch):
    dispatch = world.dispatch
    monkeypatch.setattr(world, "dispatch", lambda cmd, params: (
        {"complete": False} if cmd == "find_blocks" else dispatch(cmd, params)
    ))
    assert world.leg() is None
