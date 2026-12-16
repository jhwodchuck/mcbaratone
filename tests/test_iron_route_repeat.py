"""A successful walk can still repeat a fruitless route."""
from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.common import tunnel_miner as tm
from baritone_client.common.tunnel_targets import IronRouteHistory
from tests.test_tunnel_miner import make_miner, world


@pytest.mark.parametrize("alternate", [False, True])
def test_repeated_iron_leg_is_not_walked_again_for_same_target(world, monkeypatch, alternate):
    miner = make_miner(world)
    ore, other = (22, 60, 0), (0, 60, 22)
    candidates = [ore, other] if alternate else [ore]
    events, walked = [], []
    a, b, c = world.pos, (5, 70, 0), (0, 70, 5)
    monkeypatch.setattr(observability, "emit_diagnostic", lambda event, **kw: events.append((event, kw)))
    monkeypatch.setattr(miner, "pick_target", lambda here: next((x for x in candidates if x not in miner.skip), None))
    monkeypatch.setattr(tm, "coarse_waypoint", lambda here, target, *a, **kw: target)

    def plan(view, here, goals, *args, **kwargs):
        return [SimpleNamespace(to=c if other in goals else b if here == a else a)]

    def walk(batch):
        assert len(walked) < 3
        world.pos = batch[-1].to
        walked.append(world.pos)
        miner.stats.torches += 1

    monkeypatch.setattr(tm, "plan", plan)
    monkeypatch.setattr(miner, "execute", walk)
    result = miner.mine(1, lambda: int(world.pos == c))
    assert result == ("quota" if alternate else IronRouteHistory.stop)
    assert walked == ([b, a, c] if alternate else [b, a])
    assert ore in miner.skip and ore not in miner._unplanned
    assert events[-1][0] == "tunnel_route_repeat" and events[-1][1]["outcome"] == "reroute"


def test_shared_prefix_is_bounded_and_real_progress_resets_history(world):
    miner = make_miner(world)
    history = IronRouteHistory()

    def check(x, raw=0):
        return history.check(miner, world.pos, (5, 70, 0), {(x, 60, 0)}, raw)

    assert [check(x) for x in range(4)] == ["continue", "alternate", "alternate", "stop"]
    miner.stats.dug += 1
    assert check(3) == "continue"
    assert check(3, 1) == "continue"
