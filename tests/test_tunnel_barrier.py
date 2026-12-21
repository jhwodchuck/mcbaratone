"""A side wall is optional and must leave the whole saved route open."""
from types import SimpleNamespace
from contextlib import nullcontext

import pytest

from baritone_client.common import tunnel_barrier as wall, tunnel_work
from tests.test_tunnel_miner import make_miner, world  # noqa: F401

HERE = (0, 25, 0)
ROCK = "minecraft:stone"
AIR = "minecraft:air"


@pytest.fixture
def cave(monkeypatch):
    blocks = {(0, 24, 0): ROCK, (1, 23, 0): ROCK}
    placements = []
    miner = SimpleNamespace(client=object(), surface_y=70, deadline=float("inf"), saved_route=[HERE],
                            _route_steps={HERE}, _count=lambda _: 38)

    def read(client, route, **params):
        if route == "get_view":
            return dict(voxels=[dict(x=x, y=y, z=z, id=b) for (x,y,z),b in blocks.items()])
        assert route == "place_block" and params["support_face"] == "up"
        assert params["block"] == params["expected_item"] == wall.COBBLE
        pos = tuple(params[k] for k in "xyz")
        assert blocks.get(pos, AIR) == AIR
        placements.append(pos)
        blocks[pos] = wall.COBBLE
        return {}

    monkeypatch.setattr(wall, "_read", read)
    monkeypatch.setattr(wall.pearl_shelter, "_block", lambda c, pos: blocks.get(pos, AIR))
    monkeypatch.setattr(wall.pearl_shelter, "_safe", lambda *args: True)
    monkeypatch.setattr(wall.home_surface, "_read_break_setting", lambda c: "false")
    monkeypatch.setattr(wall.inventory, "select_item", lambda *args, **kwargs: True)
    monkeypatch.setattr(wall, "exclusive_combat_action", lambda *a, **k: nullcontext(True))
    return miner, blocks, placements


def test_guard_drop_and_finish_wall(cave):
    miner, blocks, placements = cave
    wall.fortify(miner, HERE)
    assert placements == [(1, y, 0) for y in (24, 25, 26)]
    assert HERE not in blocks


@pytest.mark.parametrize("reason", ["route", "upper", "water", "deep", "busy", "torch", "chest", "low",
                                    "deadline", "combat", "changed", "limit", "shallow"])
def test_leave_unsafe_openings_alone(cave, reason, monkeypatch):
    miner, blocks, placements = cave
    if reason in ("route", "upper"):
        miner._route_steps.add((1, 24 if reason == "route" else 27, 0))
    elif reason in ("water", "chest", "torch"):
        blocks[1, 24, 0] = "minecraft:" + reason
    elif reason == "deep":
        blocks.pop((1, 23, 0))
    elif reason == "busy":
        monkeypatch.setattr(wall, "exclusive_combat_action", lambda *a, **k: nullcontext(False))
    elif reason == "combat":
        monkeypatch.setattr(wall.pearl_shelter, "_safe", lambda *a: False)
    elif reason == "low":
        miner._count = lambda _: 32
    elif reason == "deadline":
        miner.deadline = 0
    elif reason == "changed":
        def select(*a, **kw):
            blocks[1, 25, 0] = "minecraft:water"
            return True
        monkeypatch.setattr(wall.inventory, "select_item", select)
    elif reason == "limit":
        miner._wall_attempts = wall.LIMIT
    elif reason == "shallow":
        miner.surface_y = 28
    wall.fortify(miner, HERE)
    assert not placements


def test_descent_marks_ambient_defense_and_preserves_skipped_steps(world, monkeypatch):
    miner = make_miner(world)
    world.pos = HERE
    miner.protect_floors([(1, 25, 0)])
    seen = []

    def hop(cells):
        assert tunnel_work.active(world) and miner._descending
        assert (1, 25, 0) in miner._route_steps
        seen.extend(cells)

    monkeypatch.setattr(miner, "_hop", hop)
    miner.descend([HERE, (0, 25, 1)])
    assert seen == [(0, 25, 1)]
    assert not tunnel_work.active(world) and not miner._descending
