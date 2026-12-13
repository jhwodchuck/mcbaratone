"""A defense action and a tunnel dig must not issue competing controls."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from baritone_client.common import tunnel_work
from baritone_client.common.combat_action import exclusive_combat_action
from baritone_client.common.tunnel_miner import MineAbort
from tests.test_tunnel_miner import ENTRANCE, make_miner, world


def test_foreground_work_visible_to_safety_only_on_shared_transport(world):
    miner = make_miner(world)
    facade = SimpleNamespace(transport=world.transport)
    other = SimpleNamespace(transport=SimpleNamespace())

    with ThreadPoolExecutor(1) as pool:
        def count():
            assert pool.submit(tunnel_work.active, facade).result()
            assert not tunnel_work.active(other)
            return 1

        assert miner.mine(1, count) == "quota"
        assert not tunnel_work.active(facade)
        with tunnel_work.working(facade):
            with pytest.raises(MineAbort, match="another tunnel miner"):
                miner.mine(1, count)
            assert tunnel_work.active(facade)

    world.health = 2
    with pytest.raises(MineAbort, match="health low"):
        miner.mine(1, count)
    assert not tunnel_work.active(facade)


def test_active_defense_keeps_controls_and_tool(world, monkeypatch):
    miner = make_miner(world)
    monkeypatch.setattr(miner, "equip", lambda *_: pytest.fail("changed held item"))
    with ThreadPoolExecutor(1) as pool, exclusive_combat_action(world):
        with pytest.raises(MineAbort, match="controls busy"):
            pool.submit(miner.dig, (1, 69, 0)).result(timeout=2)
    assert not world.dug


@pytest.mark.parametrize("change", ["move", "path", "calculating", "dead", "low_health"])
def test_dig_interrupted_before_retry_and_safety_can_act_during_poll(world, change):
    miner = make_miner(world)
    original = world.transport.dispatch
    attempts = []

    def try_controls():
        with exclusive_combat_action(world, blocking=False) as held:
            return held

    def dispatch(route, payload):
        if route == "dig_block":
            assert not pool.submit(try_controls).result()
            attempts.append(payload)
            return {"started": True}
        if route == "get_state" and attempts:
            assert pool.submit(try_controls).result()
            if change == "move":
                world.pos = (2, 70, 0)
            elif change == "path":
                world.pathing = True
            elif change == "calculating":
                world.state_extra["path_calculating"] = True
            else:
                world.health = 0 if change == "dead" else 4
        return original(route, payload)

    world.transport.dispatch = dispatch
    with ThreadPoolExecutor(1) as pool, pytest.raises(MineAbort, match="movement|died|health low"):
        miner.dig((1, 69, 0), origin=ENTRANCE)
    assert len(attempts) == 1


def test_displacement_during_equip_prevents_first_dispatch(world, monkeypatch):
    miner = make_miner(world)
    monkeypatch.setattr(miner, "equip", lambda *_: setattr(world, "pos", (1, 70, 0)))
    with pytest.raises(MineAbort, match="movement"):
        miner.dig((1, 69, 0), origin=ENTRANCE)
    assert not world.dug


def test_short_background_scan_can_finish_without_abandoning_dig(world, monkeypatch):
    from contextlib import contextmanager

    attempts = []

    @contextmanager
    def scan(client, *, blocking):
        assert not blocking
        attempts.append(client)
        yield len(attempts) == 2

    monkeypatch.setattr(tunnel_work, "exclusive_combat_action", scan)
    make_miner(world).dig((1, 69, 0), origin=ENTRANCE)
    assert len(attempts) == 2 and len(world.dug) == 1
