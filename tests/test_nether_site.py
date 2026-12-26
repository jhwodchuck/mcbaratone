"""Offline coverage for the Nether bunker site rules (placeholder coordinates)."""

import random

import pytest

from baritone_client.automator.storehouse import works_from
from baritone_client.common import nether_site, surface_egress
from baritone_client.common.nether_site import (
    FACINGS,
    choose_shelter_site,
    floor_map,
    shelter_cells,
    shell_need,
    site_at,
)

NETHERRACK = "minecraft:netherrack"
HERE = (0, 65, 0)
SPAWNER = (0, 65, 24)
#: The site the flat shelf yields: inner stand at HERE, door facing north.
COLUMN = (-1, -2)


def _shelf(y=64, extent=12):
    return {(x, y, z): NETHERRACK for x in range(-extent, extent + 1) for z in range(-extent, extent + 1)}


def _voxels(blocks):
    return [{"x": x, "y": y, "z": z, "id": block} for (x, y, z), block in blocks.items()]


@pytest.mark.parametrize("facing", FACINGS)
def test_shelter_cells_shape(facing):
    cells = shelter_cells((10, 40, -7), facing)
    groups = [cells.floor, cells.walls, cells.roof, cells.door, cells.interior]
    assert [len(group) for group in groups] == [15, 22, 15, 2, 6]
    assert len(cells.shell) == nether_site.SHELL_TOTAL == 37
    every = [cell for group in groups for cell in group]
    assert len(set(every)) == len(every)
    assert cells.inner in cells.interior
    door = cells.door[0]
    assert sum(abs(a - b) for a, b in zip(door, cells.outside)) == 1
    assert cells.outside_support == (cells.outside[0], cells.outside[1] - 1, cells.outside[2])
    assert all(works_from(cells.inner, cell) for cell in cells.door)
    out = nether_site.OUTWARD[facing]
    assert (cells.outside[0] - door[0], cells.outside[2] - door[2]) == out


def test_min_floor_matches_surface_egress():
    assert nether_site.MIN_FLOOR_Y == surface_egress.NETHER_LOWEST_FEET_Y


def test_floor_map_ignores_ceiling_overhang_lava_and_band():
    floor = 64
    blocks = {}
    for x in range(5):
        blocks[(x, floor, 0)] = NETHERRACK
        blocks[(x, floor + 5, 0)] = NETHERRACK  # ceiling
    for x in (0, 1):
        blocks[(x, floor + 3, 0)] = NETHERRACK  # overhang
    blocks[(5, floor, 0)] = "minecraft:lava"
    blocks[(6, floor - 4, 0)] = NETHERRACK
    for band in (3, 6):
        found = floor_map(blocks, floor + 1, band=band)
        assert all(found[(x, 0)] == floor for x in range(5))
        assert (5, 0) not in found
    assert (6, 0) not in floor_map(blocks, floor + 1)
    assert floor_map(blocks, floor + 1, band=4)[(6, 0)] == floor - 4


def test_flat_shelf_gives_a_site_facing_away_from_the_spawner():
    blocks = _shelf()
    site, rejects = choose_shelter_site(_voxels(blocks), HERE, SPAWNER)
    assert site is not None
    assert site.facing == "north" and site.inner == HERE and site.fills == ()
    assert site.spawner_distance == pytest.approx(24.0)
    assert shell_need(site) == {"shell": 37, "fill": 0}
    assert rejects["door_faces_spawner"] > 0
    shuffled = _voxels(blocks)
    random.Random(7).shuffle(shuffled)
    assert choose_shelter_site(shuffled, HERE, SPAWNER) == (site, rejects)
    assert site_at(blocks, HERE, SPAWNER, COLUMN, "north") == (None, site)


def _mutate(blocks, cells):
    for cell, block in cells.items():
        if block is None:
            blocks.pop(cell, None)
        else:
            blocks[cell] = block


@pytest.mark.parametrize("rule, changes, kwargs", [
    ("lava_near", {(3, 64, 0): "minecraft:lava"}, {}),
    ("lavafall", {(0, 72, 0): "minecraft:lava"}, {}),
    ("fortress_near", {(3, 65, 0): "minecraft:nether_bricks"}, {}),
    ("portal_near", {(4, 65, 0): "minecraft:obsidian"}, {}),
    ("bad_floor", {(0, 64, 0): "minecraft:magma_block"}, {}),
    ("bad_floor", {(0, 64, 1): "minecraft:soul_sand"}, {}),
    ("bad_floor", {(0, 64, -3): "minecraft:soul_sand"}, {}),
    ("spawner_band", {}, {"spawner": (0, 65, 12)}),
    ("spawner_band", {}, {"spawner": (0, 65, 40)}),
    ("not_clear", {(0, 65, -1): NETHERRACK}, {}),
    ("not_clear", {(0, 67, 0): NETHERRACK}, {}),
    ("not_clear", {(0, 66, -3): NETHERRACK}, {}),
    # The doorway is the threshold column's headroom, so a blocked one
    # leaves that column without the floor the site stands on.
    ("no_floor", {(0, 65, -2): NETHERRACK}, {}),
    ("no_floor", {(0, 66, -2): NETHERRACK}, {}),
    ("no_floor", {(0, 66, -2): "minecraft:void_air"}, {}),
    ("not_clear", {(0, 65, -1): "minecraft:void_air"}, {}),
    ("not_clear", {(0, 66, 1): "minecraft:blackstone_stairs"}, {}),
    ("lava_near", {(3, 63, 0): "minecraft:lava"}, {}),  # below floor level, inside the band
    ("lava_near", {(3, 65, 0): "minecraft:magma_block"}, {}),
    ("lava_near", {(3, 65, 0): "minecraft:fire"}, {}),
    ("outside_view", {}, {"view_radius": 5}),
    ("door_faces_spawner", {}, {"column": (1, 2), "facing": "south"}),
    ("no_floor", {(0, 64, 1): None}, {}),
])
def test_each_rule_rejects_its_case(rule, changes, kwargs):
    blocks = _shelf()
    _mutate(blocks, changes)
    found, site = site_at(blocks, HERE, kwargs.get("spawner", SPAWNER), kwargs.get("column", COLUMN),
                          kwargs.get("facing", "north"), view_radius=kwargs.get("view_radius", 12))
    assert (found, site) == (rule, None)


def test_too_low_floor_is_rejected():
    found, _ = site_at(_shelf(y=31), (0, 32, 0), (0, 32, 24), COLUMN, "north")
    assert found == "too_low"


def test_outside_stand_far_from_the_bot_is_rejected():
    # The outside stand of this candidate is 10 blocks from the bot.
    found, _ = site_at(_shelf(extent=20), HERE, (0, 65, 37), (-1, 11), "north", view_radius=20)
    assert found == "stand"


def test_only_a_spawner_facing_orientation_gives_no_site():
    # A 7x3 ledge running east-west. Cobblestone at its west end blocks every
    # west-facing outside stand, leaving one footprint whose door faces east.
    blocks = {(x, 64, z): NETHERRACK for x in range(-3, 4) for z in range(-1, 2)}
    blocks[(-3, 65, 0)] = blocks[(-2, 65, 0)] = "minecraft:cobblestone"
    site, rejects = choose_shelter_site(_voxels(blocks), HERE, (24, 65, 0))
    assert site is None and rejects["door_faces_spawner"] == 1
    site, _ = choose_shelter_site(_voxels(blocks), HERE, (-24, 65, 0))
    assert site.facing == "east" and site.shell_present == 1


def test_view_cube_bounds_every_candidate():
    site, rejects = choose_shelter_site(_voxels(_shelf()), HERE, SPAWNER, view_radius=5)
    assert site is None and set(rejects) == {"outside_view"}


def test_existing_cobblestone_counts_toward_the_shell():
    blocks = _shelf()
    blocks[(-1, 65, 0)] = "minecraft:cobblestone"  # a side wall cell
    blocks[(0, 67, 0)] = "minecraft:polished_deepslate"  # a roof cell
    _, site = site_at(blocks, HERE, SPAWNER, COLUMN, "north")
    assert site.shell_present == 2
    assert shell_need(site) == {"shell": 35, "fill": 0}


def test_fills_up_to_two_then_no_floor():
    blocks = _shelf()
    lowered = [(0, 1), (1, 1), (-1, 1)]
    for x, z in lowered[:1]:
        blocks.pop((x, 64, z))
        blocks[(x, 63, z)] = NETHERRACK
    _, site = site_at(blocks, HERE, SPAWNER, COLUMN, "north")
    assert site.fills == ((0, 64, 1),)
    for x, z in lowered[1:]:
        blocks.pop((x, 64, z))
        blocks[(x, 63, z)] = NETHERRACK
    assert site_at(blocks, HERE, SPAWNER, COLUMN, "north") == ("no_floor", None)


def test_fewer_fills_win_over_spawner_distance():
    blocks = _shelf()
    blocks.pop((0, 64, 1))
    blocks[(0, 63, 1)] = NETHERRACK
    site, _ = choose_shelter_site(_voxels(blocks), HERE, SPAWNER)
    assert site.fills == ()


def test_floor_map_needs_two_clear_cells_above_and_breaks_ties_low():
    # Solid at y and y+1: y is no floor, y+1 is.
    assert floor_map({(0, 64, 0): NETHERRACK, (0, 65, 0): NETHERRACK}, 65) == {(0, 0): 65}
    # Solid at y and y+2: y is no floor, y+2 is.
    assert floor_map({(0, 64, 0): NETHERRACK, (0, 66, 0): NETHERRACK}, 65) == {(0, 0): 66}
    # Two floors equally far from the feet: the lower one.
    assert floor_map({(0, 62, 0): NETHERRACK, (0, 66, 0): NETHERRACK}, 65) == {(0, 0): 62}
    # Unknown cells are never a floor.
    assert floor_map({(0, 64, 0): "minecraft:void_air"}, 65) == {}


@pytest.mark.parametrize("plant", ["minecraft:crimson_roots", "minecraft:warped_roots",
                                   "minecraft:nether_sprouts", "minecraft:crimson_fungus",
                                   "minecraft:warped_fungus", "minecraft:twisting_vines"])
def test_nether_plants_are_room_not_floor(plant):
    blocks = {cell: "minecraft:crimson_nylium" for cell in _shelf()}
    _, site = site_at(blocks, HERE, SPAWNER, COLUMN, "north")
    assert site is not None
    blocks[(0, 65, -1)] = plant  # interior
    blocks[(0, 65, -2)] = plant  # threshold column, above the floor
    assert site_at(blocks, HERE, SPAWNER, COLUMN, "north") == (None, site)
    assert floor_map(blocks, 65)[(0, -2)] == 64
    for solid in ("minecraft:crimson_stem", "minecraft:nether_wart_block", "minecraft:mangrove_roots"):
        assert not nether_site.clear(solid)


def test_the_lowest_legal_floor_is_accepted():
    _, site = site_at(_shelf(y=nether_site.MIN_FLOOR_Y), (0, 33, 0), (0, 33, 24), COLUMN, "north")
    assert site is not None and site.origin[1] == nether_site.MIN_FLOOR_Y


def test_a_door_facing_across_the_spawner_is_accepted():
    # The spawner lies square to the door's outward direction: the dot product is zero.
    found, site = site_at(_shelf(), HERE, (24, 65, 0), COLUMN, "north")
    assert found is None and site.facing == "north"


@pytest.mark.parametrize("floor_y, rule", [(62, None), (61, "stand")])
def test_outside_stand_rise_limit(floor_y, rule):
    found, site = site_at(_shelf(y=floor_y), HERE, (0, floor_y + 1, 24), COLUMN, "north")
    assert found == rule and (site is None) is (rule is not None)


def test_a_site_five_blocks_off_is_still_a_candidate():
    # Ground only from x = 4 east: every inner stand is at least 5 from the bot.
    blocks = {(x, 64, z): NETHERRACK for x in range(4, 13) for z in range(-12, 13)}
    site, _ = choose_shelter_site(_voxels(blocks), HERE, (6, 65, 24))
    assert site is not None
    assert 4 <= ((site.inner[0] - HERE[0]) ** 2 + (site.inner[2] - HERE[2]) ** 2) ** 0.5 <= nether_site.CENTRE_REACH


@pytest.mark.parametrize("radius, rule", [(6, "outside_view"), (7, "stand")])
def test_rows_above_a_small_view_are_outside_it(radius, rule):
    # The columns fit a radius-6 cube; the floor three above the feet puts
    # the roof's lavafall rows past its top.
    found, _ = site_at(_shelf(y=67), HERE, (0, 68, 24), COLUMN, "north", view_radius=radius)
    assert found == rule
