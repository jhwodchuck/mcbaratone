"""Contention must never authorize a stale dig or strand a healthy miner after a meal."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.common import tunnel_work
from baritone_client.common.tunnel_miner import MineAbort
from tests.test_tunnel_miner import ENTRANCE, make_miner, world  # noqa: F401


@pytest.mark.parametrize("change", ["meal", "blocked", "deadline", "moved", "using", "unsafe", "ore", "mob"])
def test_supervised_dig_waits_only_for_safe_handoff(world, change, monkeypatch):
    miner = make_miner(world)
    target = (1, 69, 0)
    world.state_extra.update(is_on_ground=True, is_using_item=False, on_fire=False, fall_distance=0,
                             eyes_in_water=False, has_gui=False, path_calculating=False)
    now = [0.0]
    events = []
    miner.deadline = 2.0 if change == "deadline" else 30.0

    def advance(seconds):
        now[0] += seconds

    @contextmanager
    def controls(client, *, blocking):
        assert not blocking
        if now[0] < 5 or change == "blocked":
            yield False
            return
        if change == "moved":
            world.pos = (2, 70, 0)
        if change == "unsafe":
            del world.state_extra["is_on_ground"]
        if change == "using":
            world.state_extra["is_using_item"] = True
        if change == "ore":
            world.blocks[target] = "minecraft:iron_ore"
        if change == "mob":
            world.entities = [{"type": "minecraft:zombie", "distance": 2}]
        yield True

    monkeypatch.setattr(tunnel_work, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=advance))
    monkeypatch.setattr(tunnel_work, "exclusive_combat_action", controls)
    monkeypatch.setattr(observability, "emit_diagnostic", lambda name, **kw: events.append((name, kw)))
    with tunnel_work.working(world):
        if change == "meal":
            miner.dig(target, origin=ENTRANCE)
            assert len(world.dug) == 1
            assert events[-1][1]["outcome"] == "acquired"
            assert 5000 <= events[-1][1]["duration_ms"] <= 5200
        else:
            with pytest.raises(MineAbort) as caught:
                miner.dig(target, origin=ENTRANCE)
            assert not world.dug
            assert events[-1][1]["outcome"] == "aborted"
            assert events[-1][1]["reason"] == caught.value.reason
            assert now[0] <= min(miner.deadline, 8.01)
    assert events[0][0] == "tunnel_dig_controls" and events[0][1]["outcome"] == "waiting"
