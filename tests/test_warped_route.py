"""Short Nether walks stay on observed, reversible footing."""

from contextlib import nullcontext

import pytest

from baritone_client.common import warped_route as route
from baritone_client.common import warped_shelter

BASE = (0, 65, 0)
SITE = (10, 65, 0)


def floor():
    return {(x, 64, z): "minecraft:warped_nylium"
            for x in range(-4, 17) for z in range(-4, 5)} | {BASE: route.PORTAL}


def test_plan_rejects_out_of_range_drops_and_obstructed_reverse(monkeypatch):
    blocks = floor()
    monkeypatch.setattr(route.pearl_shelter, "_view", lambda *a: blocks)
    assert route.choose(None, BASE, BASE, [(11, 65, 0), SITE])[-1] == SITE
    assert not route.choose(None, (1, 65, 0), BASE, [(15, 65, 0)])
    # The only opening will be closed by construction of the pillar.
    for z in range(-4, 5):
        if z != -2:
            blocks[(7, 65, z)] = "minecraft:netherrack"
    assert route.path(blocks, BASE, SITE, BASE)
    assert not route.choose(None, BASE, BASE, [SITE])


@pytest.mark.parametrize("block", ["minecraft:lava", "minecraft:fire", "minecraft:magma_block", None])
def test_no_unsupported_or_hazardous_crossing(block):
    blocks = floor()
    for z in range(-4, 5):
        blocks[(5, 65 if block else 64, z)] = block
    assert not route.path(blocks, BASE, SITE, BASE)
    assert not route.path(floor(), BASE, (10, 66, 0), BASE)


def test_step_out_requires_dry_walkable_floor(monkeypatch):
    blocks = floor()
    steps = []
    monkeypatch.setattr(route.pearl_shelter, "_view", lambda *a: blocks)
    monkeypatch.setattr(route, "walk", lambda client, path: steps.append(path) or True)
    assert route.step_out(None, BASE, BASE)
    assert len(steps[0]) == 3 and steps[0][-1] not in blocks
    blocks.clear()
    assert not route.step_out(None, BASE, BASE)
    assert len(steps) == 1


def test_require_recovery_from_all_stands(monkeypatch):
    blocks = floor()
    monkeypatch.setattr(route.pearl_shelter, "_view", lambda *a: blocks)
    blocks.pop((13, 64, 0))
    assert not route.choose(None, BASE, BASE, [SITE])


def test_only_recover_known_scaffold_stand(monkeypatch):
    monkeypatch.setattr(route.pearl_shelter, "movement_guard", lambda *a: nullcontext())
    monkeypatch.setattr(warped_shelter, "_move", lambda c, center, point: point == (8, 65, -1))
    assert route.descend(None, (7, 66, -1), SITE)
    assert not route.descend(None, (7, 66, 0), SITE)
    assert not route.descend(None, (7, 66, -1), None)


def test_walk_requires_stationary_arrival_and_no_deviation(monkeypatch):
    live = dict(dimension=route.NETHER, game_mode="survival", is_on_ground=True,
                is_dead=False, on_fire=False, eyes_in_water=False, is_pathing=False,
                path_calculating=False, has_gui=False, food_level=20, health=20,
                block_position=dict(zip("xyz", BASE)))
    monkeypatch.setattr(route, "_read", lambda *_: live)
    monkeypatch.setattr(route.pearl_combat, "_loot_guard", lambda *a: nullcontext())

    def goto(client, *goal, route_guard, **kwargs):
        assert route_guard(live)
        assert not route_guard(dict(live, on_fire=True))
        assert not route_guard(dict(live, block_position=dict(x=1, y=65, z=1)))
        assert not route_guard(dict(live, dimension="minecraft:overworld"))
        live.update(block_position=dict(zip("xyz", goal)), is_pathing=client)
        return True

    monkeypatch.setattr(route.navigation, "goto", goto)
    path = route.path(floor(), BASE, SITE, BASE)
    assert route.walk(False, path)
    live["block_position"] = dict(zip("xyz", BASE))
    assert not route.walk(True, path)
