"""The gold planner branches safely instead of retrying one blocked waypoint."""

import pytest

from baritone_client.common import gold_route, tunnel_planner as tp


HERE = (0, 2, 0)
SURFACE = 70
FLOOR = (0, 1, 0)
OWN = {HERE, (0, 3, 0)}


def terrain():
    return tp.View({(x, y, z): "minecraft:deepslate"
                    for x in range(-8, 9) for y in range(-6, 11) for z in range(-8, 9)
                    if (x, y, z) not in OWN}, HERE, 8)


def route(view, targets, *, own=OWN, protected=(FLOOR,), min_y=-16):
    return gold_route.gold_path(view, HERE, targets, own, SURFACE, set(protected), min_y)


def test_detour_around_blocked_gold_waypoints_preserves_stairs():
    view = terrain()
    target = (18, -12, 0)
    cave = {(x, y, 0) for x in range(2, 7) for y in range(-4, 4)}
    for cell in cave:
        del view.voxels[cell]
    assert all(tp.coarse_waypoint(HERE, target, n) in cave for n in (3, 5))
    path = route(view, [target])
    assert path and len(path) <= 5 and path[-1].to[1] < 0
    assert not tp.cells_of_path(path) & cave
    assert tp.path_is_consistent(path, protected_floors={FLOOR})


def test_one_search_for_many_targets_including_an_alternate_vein(monkeypatch):
    calls = []
    view = terrain()
    for x in range(-8, 9):
        for y in range(-6, 11):
            for z in range(-8, 9):
                if x != 0 or z < 0:
                    view.voxels[x, y, z] = "minecraft:bedrock"

    def counted(*args, **kwargs):
        calls.append(1)
        return tp.plan(*args, **kwargs)

    monkeypatch.setattr(gold_route, "plan", counted)
    path = route(view, [(10 + n, 2, 0) for n in range(11)] + [(0, 2, 24)])
    assert calls == [1]
    assert path and path[-1].to[2] >= 3


def test_prefers_nearby_vein_over_cheaper_horizontal_motion_away_from_it():
    path = route(terrain(), [(12, -8, 0), (-38, 2, 0)])
    assert path and path[-1].to[0] > 0 and path[-1].to[1] < 0


@pytest.mark.parametrize("block", ["lava", "water", "gravel", "bedrock", "chest"])
def test_sealed_route_is_not_relaxed_for_gold(block):
    view = terrain()
    for x, z in tp.DIRS:
        view.voxels[x, 3, z] = "minecraft:" + block
    assert route(view, [(20, -10, 0)]) is None


def test_walking_back_along_existing_tunnel_is_not_progress():
    view = terrain()
    own = OWN | {(x, y, 0) for x in range(1, 7) for y in (2, 3)}
    for cell in view.voxels.keys() - own:
        if cell[1] > 1:
            view.voxels[cell] = "minecraft:bedrock"
    for cell in own:
        view.voxels.pop(cell, None)
    floors = {(x, 1, 0) for x in range(7)}
    assert route(view, [(20, 2, 0)], own=own, protected=floors) is None


def test_filter_disallowed_targets_and_protect_floor():
    target = (10, 2, 0)
    assert route(terrain(), [(10, -17, 0), (10, 68, 0)]) is None
    assert route(terrain(), [target], protected=(FLOOR, target)) is None
    path = route(terrain(), [target], min_y=2)
    assert path and all(move.to[1] >= 2 for move in path)
    assert FLOOR not in tp.cells_of_path(path)


@pytest.mark.parametrize("target", [(15, -16, 0), (0, -16, 0), (-20, -16, 2), (20, 2, 0)])
def test_successive_batches_reach_view_of_vein_without_cutting_return_stairs(target):
    here = HERE
    own, floors = set(OWN), {FLOOR}
    for _ in range(10):
        view = tp.View({(x, y, z): "minecraft:deepslate"
                        for x in range(here[0] - 8, here[0] + 9)
                        for y in range(here[1] - 8, here[1] + 9)
                        for z in range(here[2] - 8, here[2] + 9)
                        if (x, y, z) not in own}, here, 8)
        if view.inside(target):
            return
        path = gold_route.gold_path(view, here, [target], own, SURFACE, floors, -16)
        assert path and len(path) <= 5 and path[-1].to not in own
        assert tp.path_is_consistent(path, protected_floors=floors)
        assert gold_route._distance(path[-1].to, target) < gold_route._distance(here, target)
        for move in path:
            floors.add((move.to[0], move.to[1] - 1, move.to[2]))
            own.update(move.required)
        here = path[-1].to
    pytest.fail("did not approach the gold vein")


def test_cheap_existing_gallery_cannot_win_over_reachable_deep_vein():
    from types import SimpleNamespace
    from baritone_client.common.tunnel_targets import gold_batch

    view = terrain()
    own = set(OWN)
    for x in range(-4, 0):
        for y in (2, 3):
            own.add((x, y, 0))
            del view.voxels[x, y, 0]
    targets = [(11, -6, 0), (-30, 2, 0)]
    miner = SimpleNamespace(own=own, surface_y=SURFACE, min_y=-16,
                            _targets_by_cost=lambda here: targets, _count=lambda item: 10)
    floors = {(x, 1, 0) for x in range(-4, 1)}
    path, stop = gold_batch(miner, view, HERE, floors, 0)
    assert not stop and path and path[-1].to[0] > 0 and path[-1].to[1] < 0
