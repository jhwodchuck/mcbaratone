"""A raised plot must retain its crops and all traffic along the log edge."""

import pytest

from baritone_client.automator import trading_hall as hall
from baritone_client.automator.trading_hall_geometry import FarmAwning, FACES
from tests.test_trading_hall import check_rays, vector, world  # noqa: F401


def plot(bay):
    blocks = {bay.at(2, 1): "minecraft:composter"}
    for i in range(-1, 4):
        blocks[bay.rim(i, -1)] = "minecraft:oak_log"
        blocks[bay.rim(i, -2, outside=True)] = "minecraft:grass_block"
        blocks[bay.at(2, i+1, -1)] = "minecraft:farmland"
        if i:
            blocks[bay.at(2, i+1)] = "minecraft:beetroots"
    return blocks


@pytest.fixture
def farm(world):
    w = world
    w.bay = FarmAwning((0, 5, 1), (0, -1))
    w.blocks = plot(w.bay)
    w.here = w.bay.rim(1)
    w.visitor.update(profession="farmer", position=vector(w.bay.aisle))
    w.book["merchants"]["vendor"]["profession"] = "farmer"
    w.counts[hall.COBBLE] = hall.COBBLE_KEEP + 10
    return w


@pytest.mark.parametrize("front", FACES)
def test_all_visible_faces_and_stands(front):
    bay = FarmAwning((0, 3, 0), front)
    check_rays(bay, set(plot(bay)), bay.aisle)


def test_awning_is_anchored_outside_farm_and_preserves_access(farm):
    w = farm
    before = w.blocks.copy()
    assert w.tend() and w.aisle() == w.bay.aisle
    assert len(w.actions) == 11 and w.counts == hall.KEEP
    assert before.items() <= w.blocks.items()
    assert all(w.bay.rim(i, h) not in w.blocks for i in range(-1, 4) for h in (0, 1))
    assert all(p[2] == 2 or p[2] == 1 and p[1] == 7 for p in w.actions)
    assert not w.tend() and len(w.actions) == 11


def test_repair_same_awning_after_lost_confirmation(farm):
    w = farm
    w.interrupt = 5
    with pytest.raises(ValueError, match="placement_unverified"):
        w.tend()
    w.counts[hall.COBBLE] += 1
    assert w.tend()
    assert len(set(w.actions)) == 11 and w.aisle() == w.bay.aisle


@pytest.mark.parametrize("pos,item", [
    ((1, 4, 1), "minecraft:water"),
    ((3, 3, 2), "minecraft:farmland"),
    ((2, 4, 2), "minecraft:short_grass"),
    ((2, 4, 3), "minecraft:oak_door"),
    ((0, 7, 1), "minecraft:oak_slab"),
    ((1, 4, 2), "minecraft:chest"),
])
def test_skip_changed_plot(farm, pos, item):
    farm.blocks[pos] = item
    assert not farm.tend() and not farm.actions
