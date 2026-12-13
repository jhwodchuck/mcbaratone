import json

from baritone_client import observability


def test_missed_waypoint_retains_fractional_evidence(monkeypatch, tmp_path):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    observability.emit_event("tunnel_waypoint", position=(-2.05, 35.0, 1.5),
                             target=(-2, 35, 1), beyond=(-3, 34, 1),
                             reason="edge", outcome="retry", returning=False, extra="omit")
    row = json.loads((tmp_path / "telemetry/job_history.jsonl").read_text())
    assert row["position"] == [-2.05, 35.0, 1.5]
    assert row["target"] == [-2, 35, 1] and row["beyond"] == [-3, 34, 1]
    assert row["outcome"] == "retry" and row["returning"] is False
    assert "extra" not in row


def test_compact_mining_gates(monkeypatch, tmp_path):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    gates = {
        "gold_trip": {"reason": "missing_pickaxe", "policy_score": 175, "extra": "omit"},
        "mining_prep": {"reason": "cooldown", "not_before": 123.5},
        "iron_refill": {"reason": "secret_token"},
        "unknown": {"reason": "omit"},
    }
    observability.emit_event("scheduler_decision", gates=gates)
    directory = tmp_path / "telemetry"
    full = json.loads((directory / "events.jsonl").read_text())
    assert full["gates"]["gold_trip"]["reason"] == "missing_pickaxe"
    history = json.loads((directory / "job_history.jsonl").read_text())
    assert history["gates"] == {
        "gold_trip": {"reason": "missing_pickaxe", "policy_score": 175},
        "mining_prep": gates["mining_prep"],
    }
    assert not observability._mining_gates({"gold_trip": {"reason": "Exception: details"}})
