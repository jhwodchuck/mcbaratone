"""Progressive lighting across long, previously traversed mine routes."""

import json
from types import SimpleNamespace

import pytest

from baritone_client.common import path_lighting as light, path_traffic, tunnel_light
from baritone_client.common.tunnel_miner import TunnelMiner
from tests.test_path_lighting import STONE, live, world, xyz  # noqa: F401


def passage(world, route, now, *, returning=False, expired=False):
    miner = TunnelMiner(world, surface_y=70, deadline=0 if expired else float("inf"))
    miner.saved_route = route
    world.walk(route[0])
    for point in route[1:]:
        now[0] += 6
        world.current = world.frame["player"] = live(point)
        tunnel_light.record_passage(miner, world.current, returning)
    return miner.stats


def test_lit_entrance_does_not_consume_whole_budget_and_round_survives_reload(world, monkeypatch):
    route = tuple((i, 20, 0) for i in range(101))
    now = [1_000_000.0]
    monkeypatch.setattr(light, "time", SimpleNamespace(time=lambda: now[0]))
    original = world.dispatch
    dark = route[-2]
    checked = []

    def dispatch(command, params):
        if command == "get_view":
            world.calls.append(command)
            x = world.current["block_position"]["x"]
            return {"voxels": [dict(xyz((x - 1, 19, 0)), id=STONE)]}
        if command == "get_block":
            pos = tuple(params[k] for k in "xyz")
            if pos[1] == 19:
                return {"id": STONE}
            checked.append(pos)
            return dict(original(command, params), block_light=0 if pos == dark and pos not in world.blocks else 8)
        if command == "place_block":
            pos = tuple(params[k] for k in "xyz")
            assert pos == dark
            world.blocks[pos] = light.TORCH
            return {"success": True, "placed": True}
        return original(command, params)

    world.dispatch = dispatch
    first = passage(world, route, now)
    assert first.path_light_checks == {"covered": 7, "placed": 1}
    assert first.torches == 1 and world.blocks[dark] == light.TORCH
    assert world.calls.count("get_view") == 8
    earlier = set(checked)
    checked.clear()
    now[0] += path_traffic.RECHECK_SECONDS + 1
    world.state.custom_data = json.loads(json.dumps(world.state.custom_data))
    world._path_traffic = path_traffic.PathTraffic(world.state)
    second = passage(world, route, now)
    assert second.path_light_checks == {"covered": 8}
    assert world.calls.count("get_view") == 16
    assert len(checked) == 8 and not earlier.intersection(checked)


@pytest.mark.parametrize("steps", [1, 7, 8, 9, 15, 80, 275, 399])
def test_each_arrival_gets_a_turn_without_increasing_budget(steps):
    seen = set()
    for phase in range((steps + 7) // 8):
        windows = list(tunnel_light._sections(steps, phase))
        assert len(windows) == min(steps, 8)
        seen.update(index for index, _ in windows)
    assert seen == set(range(1, steps + 1))


@pytest.mark.parametrize("case", ["return", "deadline"])
def test_return_and_expiry_count_passages_without_extra_calls(world, case):
    route = tuple((i, 20, 0) for i in range(20))
    stats = passage(world, route, [0], returning=case == "return", expired=case == "deadline")
    assert not stats.path_light_checks and not world.calls
    assert world._path_traffic.last == route[-1]
    assert tunnel_light.ROUND_KEY not in world.state.custom_data


def test_cooldown_falls_forward_only_within_the_current_section(world, monkeypatch):
    route = tuple((i, 20, 0) for i in range(81))
    attempts = []

    def check(client, arrival, *, previous):
        attempts.append(previous)
        return None if previous == route[0] else "covered"

    monkeypatch.setattr(light, "check_path_light", check)
    stats = passage(world, route, [0])
    assert attempts[:3] == [route[0], route[1], route[10]]
    assert stats.path_light_checks == {"covered": 8}
