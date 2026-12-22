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
