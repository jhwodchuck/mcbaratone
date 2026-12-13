"""Displaced miners walk only verified steps before resuming local work."""

from types import SimpleNamespace

import pytest

from baritone_client.common.tunnel_return import resume_return
from tests.test_tunnel_miner import _open_spine, make_miner, world


SPINE = [(0, 70, 0), (1, 69, 0), (2, 68, 0)]


def displaced(world):
    _open_spine(world, SPINE)
    for z in range(1, 5):
        for y in (68, 69):
            world.blocks.pop((2, y, z), None)
    world.pos = (2, 68, 4)
    world.state_extra = dict(is_on_ground=True, path_calculating=False)
    return make_miner(world, spine=SPINE)


def test_rejoin_then_retrace_without_modifying_saved_route(world):
    miner = displaced(world)
    assert miner.retreat() and world.pos == SPINE[0]
    assert miner.trail == SPINE and not world.dug and world.allow_break == "true"


@pytest.mark.parametrize("case", ["floor", "moving", "too_far", "unconfirmed"])
def test_no_unverified_return(world, case, monkeypatch):
    miner = displaced(world)
    if case == "floor":
        world.blocks.pop((2, 67, 2))
    if case == "moving":
        world.pathing = True
    if case == "too_far":
        world.pos = (2, 68, 7)
    if case == "unconfirmed":
        monkeypatch.setattr(miner, "_hop", lambda *_a, **_k: None)
    assert not miner.retreat() and not world.dug and world.pos != SPINE[0]


def test_defer_local_work_until_return_or_respawn(world):
    displaced(world)
    rec = dict(return_pending=True, spine=SPINE)
    state = SimpleNamespace(custom_data={"iron_stockpile": rec})
    world.pathing = True
    assert "pending" in resume_return(world, state)
    world.pathing = False
    assert "verified" in resume_return(world, state)
    assert not rec.get("return_pending") and world.pos == SPINE[0]
    rec["return_pending"] = True
    assert resume_return(world, state) is None and not rec.get("return_pending")


def test_return_retry_is_bounded(world):
    displaced(world)
    rec = dict(return_pending=True, spine=SPINE)
    state = SimpleNamespace(custom_data={"iron_stockpile": rec})
    world.pathing = True
    assert "pending" in resume_return(world, state)
    assert "exhausted" in resume_return(world, state)
    assert resume_return(world, state) is None


@pytest.mark.parametrize("bad", [None, [], [SPINE[0]], [None], [SPINE[0], SPINE[-1]]])
def test_invalid_saved_route_cannot_starve_jobs(world, bad):
    rec = dict(return_pending=True, spine=bad)
    state = SimpleNamespace(custom_data={"iron_stockpile": rec})
    assert "invalid" in resume_return(world, state)
    assert resume_return(world, state) is None
