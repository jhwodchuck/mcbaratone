"""An exhausted ascent may walk a verified side passage only with ascent context."""

import pytest

from baritone_client.common import tunnel_return, tunnel_spur, tunnel_work
from tests.test_pearl_mine_exit import HOME, ROUTE, recovery, world  # noqa: F401


def spur(recovery, length):
    recovery.record.update(return_pending=False, return_attempts=5, return_best_index=len(ROUTE))
    for z in range(1, length + 1):
        recovery.client.blocks[8, 61, z] = "minecraft:stone"
        for y in (62, 63):
            recovery.client.blocks.pop((8, y, z), None)
    recovery.client.pos = (8, 62, length)


@pytest.mark.parametrize("length", [6, 11, 24])
def test_ascend_from_level_side_passage(recovery, length, monkeypatch):
    spur(recovery, length)
    assert tunnel_return.resume_return(recovery.client, recovery.run) is None
    assert tunnel_return.legacy_return_due(recovery.run)
    original = recovery.client.goto

    def walk(*args, **kwargs):
        assert tunnel_work.active(recovery.client)
        return original(*args, **kwargs)

    monkeypatch.setattr(recovery.client, "goto", walk)
    assert recovery.go()
    assert recovery.moves == [(8, 62, z) for z in reversed(range(length))] + list(reversed(ROUTE[:8]))
    assert recovery.client.pos == HOME and not recovery.client.dug
    assert not tunnel_work.active(recovery.client)


@pytest.mark.parametrize("case", ["too_far", "wet", "blocked", "gap", "different_level", "older"])
def test_no_passage_falls_through_without_movement(recovery, case):
    spur(recovery, 25 if case == "too_far" else 12)
    if case == "wet":
        recovery.client.blocks[8, 62, 5] = "minecraft:water"
    if case == "blocked":
        recovery.client.blocks[8, 63, 5] = "minecraft:stone"
    if case == "gap":
        recovery.client.blocks.pop((8, 61, 5))
    if case == "different_level":
        recovery.client.pos = (8, 63, 12)
    if case == "older":
        recovery.record.pop("return_pending")
        recovery.record["return_attempts"] = 2
    assert tunnel_return.resume_return(recovery.client, recovery.run, ready=lambda _: True) is None
    assert not recovery.moves and not recovery.client.dug


@pytest.mark.parametrize("change", ["wet", "gap", "unloaded"])
def test_recheck_after_snapshot_and_stop_without_second_goal(recovery, monkeypatch, change):
    spur(recovery, 11)
    original = recovery.client.transport.dispatch

    def dispatch(route, payload):
        result = original(route, payload)
        if route == "get_view":
            if change == "wet":
                recovery.client.blocks[8, 62, 9] = "minecraft:water"
            if change == "gap":
                recovery.client.blocks.pop((8, 61, 9))
        if route == "get_block" and payload["z"] == 9 and change == "unloaded":
            result["loaded"] = False
        return result

    monkeypatch.setattr(recovery.client.transport, "dispatch", dispatch)
    assert not recovery.go()
    assert recovery.moves == [(8, 62, 10)]
    assert not recovery.client.dug and not recovery.client.placed
    assert not tunnel_return.legacy_return_due(recovery.run)
    assert not tunnel_work.active(recovery.client)


def test_expired_deadline_never_walks(recovery):
    spur(recovery, 11)
    assert not tunnel_spur.plan(recovery.client, recovery.client.pos, ROUTE, 0)
    assert not recovery.moves


@pytest.mark.parametrize("voxel", [{"x": 8, "y": 61, "z": 4, "id": []}, None])
def test_malformed_view_never_grants_a_step(recovery, monkeypatch, voxel):
    spur(recovery, 9)
    monkeypatch.setattr(tunnel_spur, "_read", lambda *a, **kw: {"voxels": [voxel]})
    assert tunnel_return.resume_return(recovery.client, recovery.run, ready=lambda _: True) is None
    assert not recovery.moves


def _edge(recovery, monkeypatch):
    client = recovery.client
    recovery.record.update(return_pending=False, return_attempts=6, return_transient_closed=True,
                           return_best_index=len(ROUTE))
    client.pos = (9, 62, 0)
    client.state_extra.update(position=dict(x=9.17, y=62., z=.7),
                              velocity=dict(x=0., y=-.078, z=0.), fall_distance=0)
    original = client.transport.dispatch
    place = {"allowPlace": "true"}

    def dispatch(name, params):
        if name == "settings":
            key = params.get("get") or params.get("set")
            if key == "allowPlace":
                if "set" in params:
                    place[key] = params["value"]
                return dict(key=key, value=place[key])
            return dict(original(name, params), key=key)
        return original(name, params)

    monkeypatch.setattr(client.transport, "dispatch", dispatch)
    goto = client.goto

    def walk(player, x, y, z, **opts):
        assert tunnel_work.active(client) and client.allow_break == "false"
        if (x, y, z) == ROUTE[8]:
            assert place["allowPlace"] == "false"
        client.state_extra.update(position=dict(x=x + .5, y=y, z=z + .5))
        return goto(player, x, y, z, **opts)

    monkeypatch.setattr(client, "goto", walk)


def test_closed_ascent_resumes_once_from_verified_overlap(recovery, monkeypatch):
    _edge(recovery, monkeypatch)
    assert tunnel_return.resume_return(recovery.client, recovery.run) is None
    assert recovery.go()
    assert recovery.moves == list(reversed(ROUTE[:9]))
    assert recovery.client.pos == HOME and not recovery.client.dug


@pytest.mark.parametrize("fault", ["no_overlap", "moving", "falling", "missing_upper",
                                   "missing_lower", "wet", "headroom", "stale"])
def test_unverified_edges_never_authorize_movement(recovery, monkeypatch, fault):
    _edge(recovery, monkeypatch)
    client = recovery.client
    if fault == "no_overlap":
        client.state_extra["position"]["x"] = 9.31
    if fault == "moving":
        client.state_extra["velocity"]["x"] = .5
    if fault == "falling":
        client.state_extra["is_on_ground"] = False
    if fault == "missing_upper":
        client.blocks.pop((8, 61, 0))
    if fault == "missing_lower":
        client.blocks.pop((9, 60, 0))
    if fault == "wet":
        client.blocks[9, 61, 0] = "minecraft:water"
    if fault == "headroom":
        client.blocks[9, 63, 0] = "minecraft:stone"
    if fault == "stale":
        recovery.record["return_edge_checked"] = True
        assert not tunnel_return.legacy_return_due(recovery.run)
        return
    assert not recovery.go()
    assert not recovery.moves


@pytest.mark.parametrize("pending", [False, True])
def test_failed_recenter_never_targets_lower_step(recovery, monkeypatch, pending):
    _edge(recovery, monkeypatch)
    if pending:
        recovery.record.update(return_pending=True, return_best_index=8, return_attempts=0)
    monkeypatch.setattr(recovery.client, "goto", lambda *a, **kw: True)
    assert not recovery.go()
    assert recovery.moves == [ROUTE[8]]
    assert not recovery.record.get("return_pending")
    assert not tunnel_return.legacy_return_due(recovery.run)


def test_defense_advance_credits_supported_edge_only_once(recovery, monkeypatch):
    _edge(recovery, monkeypatch)
    recovery.record.update(return_pending=True, return_attempts=1)
    recovery.client.pos = ROUTE[15]

    def displaced(miner):
        recovery.client.pos = (9, 62, 0)
        miner.stats.retreat_reason = "defence"
        return False

    monkeypatch.setattr(tunnel_spur.TunnelMiner, "retreat", displaced)
    assert not recovery.go()
    assert recovery.record["return_best_index"] == 8
    assert recovery.record["return_attempts"] == 0
    recovery.client.pos = ROUTE[15]
    assert not recovery.go()
    assert recovery.record["return_attempts"] == 1



@pytest.mark.parametrize("on_route", [False, True])
def test_closed_return_can_also_resume_with_normal_support(recovery, on_route):
    spur(recovery, 1)
    if on_route:
        recovery.client.pos = ROUTE[8]
    recovery.record.update(return_attempts=6, return_transient_closed=True)
    assert recovery.go()
    assert recovery.client.pos == HOME and not recovery.client.dug
