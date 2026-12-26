"""A failed attempt remains explainable after a restart and high-volume traffic."""
import json
from types import SimpleNamespace

import pytest

from baritone_client import observability as obs
from baritone_client.automator import adaptive_scheduler as scheduler
from baritone_client.automator.objective import ObjectivePlanner


@pytest.fixture
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(obs, "_OUTPUT_DIR", tmp_path)
    return tmp_path / "telemetry"


def records(directory, name="job_history.jsonl"):
    return [json.loads(line) for line in (directory / name).read_text().splitlines()]


@pytest.mark.parametrize("success", [True, False])
def test_real_scheduler_correlates_storage_progress_trip_and_result(directory, monkeypatch, success):
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    bot = scheduler.AdaptiveScheduler(None, None, SimpleNamespace(custom_data={}))
    job = scheduler.LocalOpportunity(scheduler.OpportunityKind.GOLD_TRIP, 175, "stock")
    monkeypatch.setattr(bot, "observe", lambda: scheduler.GameSignals())
    monkeypatch.setattr(bot, "select_local_opportunity", lambda *a, **kw: job)

    def run(offer):
        obs.emit_event("storage_access", chest=(2, 3, 4), outcome="opened")
        obs.emit_event("storage_transfer", direction="deposit", items={"rock": 4}, outcome="confirmed")
        obs.emit_event("mining_trip", kind="gold", returned=True, moves=12)
        obs.emit_event("productive_attempt", kind="gold_trip", progressed=success, delta={"raw": 2})
        return scheduler.OpportunityResult(offer, success, "done", 3, 5)

    monkeypatch.setattr(bot, "run_local_opportunity", run)
    bot.next_step(ObjectivePlanner())
    obs.emit_event("state_sample")
    history = records(directory)
    assert [e["event"] for e in history] == [
        "scheduler_decision", "storage_access", "storage_transfer", "mining_trip",
        "productive_attempt", "job_outcome",
    ]
    assert len({e["attempt_id"] for e in history}) == 1
    assert history[0]["selected"] == history[-1]["kind"] == "gold_trip"
    assert history[-1]["outcome"] == ("verified" if success else "deferred")
    assert (history[-1]["before"], history[-1]["after"]) == (3, 5)
    assert history[-1]["duration_ms"] >= 0
    assert history[2]["items"] == {"rock": 4}
    assert history[4]["delta"] == {"raw": 2}
    full = records(directory, "events.jsonl")
    assert full[0]["attempt_id"] == history[0]["attempt_id"]
    assert "attempt_id" not in full[-1]


def test_nested_hold_interruption_and_cleanup(directory):
    @obs.job_attempt
    def nested():
        return scheduler.SchedulingDecision(reasons=("missing food",))

    @obs.job_attempt
    def stop():
        obs.emit_event("scheduler_decision", selected="test")
        nested()
        raise KeyboardInterrupt("private message")

    with pytest.raises(KeyboardInterrupt):
        stop()
    obs.emit_event("storage_access", outcome="unverified")
    start, hold, end, outside = records(directory)
    assert start["attempt_id"] == end["attempt_id"] != hold["attempt_id"]
    assert end["detail"] == "KeyboardInterrupt"
    assert hold["outcome"] == "hold" and end["outcome"] == "interrupted"
    assert "attempt_id" not in outside
    assert "private message" not in str(records(directory))


def test_restart_preserves_only_bounded_job_evidence(directory, monkeypatch):
    monkeypatch.setattr(obs, "_EVENT_MAX_BYTES", 420)
    obs.emit_event("session_start", source_revision="abc", run_dir="private")
    obs.emit_event("storage_transfer", item_id="raw_observation")
    obs.emit_event("productive_attempt", detail="KeyError: private", inventory={"private": 1})
    for _ in range(12):
        obs.emit_event("state_sample", position=[1, 2, 3])
    monkeypatch.setattr(obs, "_SESSION_ID", "second")
    obs.emit_event("session_start", source_revision="def")
    obs.emit_event("scheduler_decision", candidates=["private"], hold_reason="token=private")
    obs.emit_event("mining_trip", stop_reason="x" * 500)
    first, progress, second, decision, trip = records(directory)
    assert first["source_revision"] == "abc"
    assert first["session_id"] != second["session_id"] == "second"
    assert progress["detail"] == "KeyError"
    assert decision["hold_reason"] == "<redacted>"
    assert "private" not in str(records(directory))
    assert len(trip["stop_reason"]) == 200
    assert (directory / "events.jsonl.1").is_file()


def test_history_rotates_independently_and_sink_failure_is_nonfatal(directory, monkeypatch):
    monkeypatch.setattr(obs, "_HISTORY_BYTES", 300)
    for moves in range(20):
        obs.emit_event("mining_trip", moves=moves, stop_reason="x" * 100)
    paths = sorted(directory.glob("job_history.jsonl*"))
    assert len(paths) == 4 and all(path.stat().st_size <= 300 for path in paths)
    assert [records(directory, p.name)[-1]["moves"] for p in paths] == [19, 18, 17, 16]
    monkeypatch.setattr(obs, "_append_history", lambda *args: 1 / 0)
    obs.emit_event("mining_trip", moves=20)
    assert records(directory, "events.jsonl")[-1]["moves"] == 20


def test_phase_selection_does_not_claim_completion(directory, monkeypatch):
    result = scheduler.SchedulingDecision(objective=SimpleNamespace(phase=SimpleNamespace(name="TEST")))
    choose = obs.job_attempt(lambda: result)
    assert choose() is result
    assert records(directory)[0]["outcome"] == "phase"
    monkeypatch.setattr(obs, "emit_event", lambda *args, **kw: 1 / 0)
    assert choose() is result


def test_history_preserves_both_mining_and_return_failures(directory):
    obs.emit_diagnostic("tunnel_dig_controls", outcome="busy", duration_ms=5000, attempts=10)
    obs.emit_event("mining_trip", mining_stop_reason="controls busy", stop_reason="off route", returned=False)
    obs.emit_diagnostic("tunnel_rejoin", position=(1, 2, 3), target=(2, 2, 3), steps=1)
    obs.emit_diagnostic("pearl_egress", reason="tunnel_verified", detail="verified return")
    wait, trip, rejoin, recovery = records(directory)
    assert wait["duration_ms"] == 5000 and wait["attempts"] == 10
    assert (trip["mining_stop_reason"], trip["stop_reason"]) == ("controls busy", "off route")
    assert rejoin["steps"] == 1 and rejoin["target"] == [2, 2, 3]
    assert recovery["detail"] == "verified return"
