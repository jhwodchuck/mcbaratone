"""Server-save deltas, independent of combat sampling or local blocking pose."""

import json
import os
from types import SimpleNamespace

import pytest

from baritone_client.common import shield_stats

PLAYER = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def stats(tmp_path, monkeypatch):
    now = [1700000000]
    events = []
    monkeypatch.setenv("MCBARATONE_STATS_DIR", str(tmp_path))
    monkeypatch.setattr(shield_stats, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0]))
    monkeypatch.setattr(shield_stats.observability, "emit_diagnostic", lambda name, **kw: events.append((name, kw)))
    state = {"entity_uuid": PLAYER, "world_identity": {"server_address": "test.invalid"}}
    sampler = shield_stats.ShieldStats()

    def save(total, age=1):
        path = tmp_path / (state["entity_uuid"] + ".json")
        path.write_text(json.dumps({"stats": {"minecraft:custom": {"minecraft:damage_blocked_by_shield": total}}}))
        os.utime(path, (now[0] - age,) * 2)

    def poll(seconds=30):
        now[0] += seconds
        sampler.sample(state)

    return state, events, save, poll


def test_server_delta_once_per_save_with_throttle(stats):
    state, events, save, poll = stats
    save(40)
    poll()
    assert events == [("shield_damage", dict(status="baseline", total_tenths=40, saved_at=1699999999))]
    save(65)
    poll(1)
    assert len(events) == 1
    state["world_identity"]["dimension_context"] = "minecraft:the_nether"
    poll(29)
    poll()
    assert len(events) == 2
    assert events[-1] == ("shield_damage", dict(status="measured", blocked_hp=2.5,
                                              total_tenths=65, saved_at=1700000029, from_saved_at=1699999999))
    save(65)
    poll()
    assert events[-1][1]["blocked_hp"] == 0
    assert PLAYER not in str(events) and "test.invalid" not in str(events)


@pytest.mark.parametrize("change", ["world", "player", "rollback", "older", "same_time"])
def test_reset_without_credit(stats, change):
    state, events, save, poll = stats
    save(40)
    poll()
    if change == "world":
        state["world_identity"]["server_address"] = "other.invalid"
    elif change == "player":
        state["entity_uuid"] = PLAYER[:-1] + "2"
    save(2 if change == "rollback" else 60, age={"older": 60, "same_time": 31}.get(change, 1))
    poll()
    assert events[-1][1]["status"] == "reset" and "blocked_hp" not in events[-1][1]


@pytest.mark.parametrize("bad", [None, True, 1.5, -1, "3", 2**31])
def test_invalid_stats_break_continuity(stats, bad):
    state, events, save, poll = stats
    save(20)
    poll()
    save(bad)
    poll()
    poll()
    save(70)
    poll()
    assert [e["status"] for _, e in events] == ["baseline", "unavailable", "baseline"]


def test_missing_invalid_stale_and_traversal(stats, tmp_path):
    state, events, save, poll = stats
    poll()
    assert events[-1][1]["reason"] == "stats_unreadable"
    (tmp_path / (PLAYER + ".json")).write_text("{")
    poll()
    assert events[-1][1]["reason"] == "invalid_stats"
    save(50, age=901)
    poll()
    assert events[-1][1]["reason"] == "stale_or_future_save"
    state["entity_uuid"] = "../" + PLAYER
    poll()
    assert events[-1][1]["reason"] == "invalid_identity"
    assert all(e["status"] == "unavailable" for _, e in events)


def test_disabled_by_default(stats, monkeypatch):
    state, events, save, poll = stats
    monkeypatch.delenv("MCBARATONE_STATS_DIR")
    shield_stats.ShieldStats().sample(state)
    assert not events
