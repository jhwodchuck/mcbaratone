import json

from baritone_client import observability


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
