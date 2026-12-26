"""The perimeter gets its turn before verified, separately counted yard repairs."""

import pytest

from baritone_client import observability
from baritone_client.automator import base_wall, house_upkeep
from baritone_client.automator import wall_debris
from baritone_client.common.tasks import PlayerDeathDetected
from tests.test_base_wall import _finish, _state, _upkeep_signals, world
from tests.test_path_lighting import live


def _yard(monkeypatch, action):
    monkeypatch.setattr("baritone_client.automator.wall_yard.maintain", action)


def test_perimeter_keeps_full_budget_and_yard_reports_its_own_progress(monkeypatch, world):
    state = _state()
    events = []
    monkeypatch.setattr(observability, "emit_diagnostic", lambda event, **data: events.append((event, data)))

    def repair(client, current):
        assert client is world and current is state
        assert len(world.placed) == base_wall.BATCH
        state.custom_data["wall_yard"] = dict(cursor=12, scanned=12, filled=2, skipped=7)
        return 3, "2 filled, 1 cleared"

    _yard(monkeypatch, repair)
    ok, detail, before, after = house_upkeep.run_wall_upkeep(world, state)
    assert ok and before == 0 and after == base_wall.BATCH + 3
    assert "2 filled" in detail
    wall = state.custom_data[base_wall.KEY]
    assert wall["built_total"] == base_wall.BATCH and wall["yard_total"] == 3
    assert events[-1] == ("base_wall_yard", dict(changed=3, total=3, detail="2 filled, 1 cleared",
                                                cursor=12, scanned=12, filled=2, skipped=7))


@pytest.mark.parametrize("changed", [0, 2])
def test_completed_wall_without_supplies_still_checks_yard(monkeypatch, world, changed):
    state = _state()
    _finish(world, state)
    wall = state.custom_data[base_wall.KEY]
    assert wall["finished"]
    wall.update(next_check=0, yard_total=4)
    world.carried.clear()
    offered = house_upkeep.select_wall_opportunity(state, _upkeep_signals(inventory={}), True)
    assert offered and offered.score == base_wall.MAINTENANCE_SCORE
    _yard(monkeypatch, lambda *_: (changed, "surveyed yard"))
    ok, detail, before, after = house_upkeep.run_wall_upkeep(world, state)
    assert "surveyed yard" in detail and ok == bool(changed)
    assert before == wall["built_total"] + 4 and after == before + changed


@pytest.mark.parametrize("arrival", ["ack_only", "safe", "night", "hostile", "unobserved", "failed"])
def test_require_verified_safe_arrival_before_either_job(monkeypatch, world, arrival):
    state = _state()
    walks = []
    checks = []

    def dispatch(route, payload):
        if route == "get_state":
            cell = (0, 65, 0) if walks and arrival != "ack_only" else (60, 65, 10)
            return live(cell, world_time=15000 if walks and arrival == "night" else 3000,
                        path_calculating=False, is_thundering=False, screen="none", has_gui=False, is_using_item=False)
        if route == "get_combat_snapshot":
            frame = world.dispatch(route, payload)
            frame["player"] = dispatch("get_state", {})
            if walks and arrival == "unobserved":
                frame["skipped_count"] = 1
            if walks and arrival == "hostile":
                frame.update(entities=[dict(id=1, type="minecraft:zombie", position=dict(x=0, y=65, z=1),
                                            is_hostile=True, distance=1)], count=1)
            return frame
        return world.dispatch(route, payload)

    def walk(client, *goal, **kwargs):
        assert not kwargs["route_guard"](live(world_time=15000, is_thundering=False))
        assert not kwargs["route_guard"](live(world_time=500, is_thundering=True))
        walks.append(goal)
        return arrival != "failed"

    world.transport.dispatch = dispatch
    monkeypatch.setattr(wall_debris, "walk", walk)
    _yard(monkeypatch, lambda *_: (checks.append(True) or 0, "clear"))
    ok, detail, *_ = house_upkeep.run_wall_upkeep(world, state)
    assert len(walks) == 1
    assert ok == bool(world.placed) == bool(checks) == (arrival == "safe")
    if not ok:
        assert "arrival" in detail


def test_daylight_expires_between_perimeter_and_yard(monkeypatch, world):
    def build(*args):
        world.clock = 16000
        return 1, 3, "wall placed"

    monkeypatch.setattr(base_wall, "build_wall", build)
    _yard(monkeypatch, lambda *_: pytest.fail("night yard work"))
    ok, detail, before, after = house_upkeep.run_wall_upkeep(world, _state())
    assert ok and after == before + 1 and "yard deferred" in detail


def test_yard_must_propagate_death(monkeypatch, world):
    def stop(*args):
        raise PlayerDeathDetected("interrupted")

    _yard(monkeypatch, stop)
    with pytest.raises(PlayerDeathDetected):
        house_upkeep.run_wall_upkeep(world, _state())


def test_real_completed_maintenance_surveys_floor_and_debris(monkeypatch, world):
    state = _state()
    _finish(world, state)
    state.custom_data["base_wall"]["next_check"] = 0
    events = []
    monkeypatch.setattr(observability, "emit_diagnostic", lambda event, **data: events.append((event, data)))

    def dispatch(route, payload):
        if route == "find_blocks":
            return dict(complete=True, center=payload["center"], dimension="minecraft:overworld",
                        found=[], count=0)
        return world.dispatch(route, payload)

    world.transport.dispatch = dispatch
    ok, detail, before, after = house_upkeep.run_wall_upkeep(world, state)
    assert not ok and before == after
    assert "no_candidate" in detail and "surveyed" in detail
    assert events[-1][0] == "base_wall_yard" and events[-1][1]["scanned"] > 0
    assert events[-1][1]["cursor"] == 1


def test_walk_back_inside_after_perimeter_without_repeating_failed_approach(monkeypatch, world):
    state = _state()
    x0, _, _, _, level = base_wall.wall_bounds(state)
    calls = []

    def dispatch(route, payload):
        if route == "get_state":
            return live((x0, level, 0), world_time=6000, path_calculating=False, is_thundering=False,
                        screen="none", has_gui=False, is_using_item=False)
        if route == "get_combat_snapshot":
            frame = world.dispatch(route, payload)
            frame["player"] = dispatch("get_state", {})
            return frame
        return world.dispatch(route, payload)

    world.transport.dispatch = dispatch
    monkeypatch.setattr(wall_debris, "walk", lambda *args, **kw: calls.append(kw) or True)
    _yard(monkeypatch, lambda *_: pytest.fail("still outside"))
    ok, detail, *_ = house_upkeep.run_wall_upkeep(world, state)
    assert ok and "yard deferred" in detail and len(calls) == 1 and calls[0]["radius"] == 4


@pytest.mark.parametrize("marker", ["_storage_survival_abort", "_last_navigation_survival_abort"])
def test_survival_stop_during_perimeter_prevents_any_yard_move(monkeypatch, world, marker):
    def build(*args):
        setattr(world, marker, True)
        return 0, 3, "stopped"

    monkeypatch.setattr(base_wall, "build_wall", build)
    _yard(monkeypatch, lambda *_: pytest.fail("interrupted"))
    monkeypatch.setattr(wall_debris, "walk", lambda *_a, **_k: pytest.fail("interrupted"))
    ok, detail, before, after = house_upkeep.run_wall_upkeep(world, _state())
    assert not ok and after == before and "yard deferred" in detail
