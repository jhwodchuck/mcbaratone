"""Verify the compact history produces the same evidence as the raw journal."""

import json
from types import SimpleNamespace

from baritone_client import observability
from baritone_client.automator.systems import SafetySystem
from baritone_client.common.combat_report import report


def test_offhand_history_report(tmp_path):
    rows = [
        dict(event="shield_damage", status="baseline", total_tenths=141, saved_at=100, unix_time=105),
        dict(event="shield_damage", status="measured", blocked_hp=4.5, from_saved_at=100,
             saved_at=200, total_tenths=186, unix_time=204),
        dict(event="offhand_action", context="food", item="minecraft:bread", outcome="verified",
             previous="minecraft:shield", restored=True, unix_time=205),
        dict(event="offhand_action", context="torch", outcome="failed", restored=False, unix_time=206),
    ]
    for row in rows:
        observability._append_history(tmp_path, row)
    history = [json.loads(line) for line in (tmp_path / "job_history.jsonl").read_text().splitlines()]
    assert history == rows
    result = report(history + rows)
    assert result["shield_blocked_damage_points"] == 4.5
    assert result["offhand_unverified_restores"] == 1
    assert result["offhand_outcomes"] == {"food": {"verified": 1}, "torch": {"failed": 1}}
    assert not result["encounters"]
    partial = report(history, since=150)
    assert partial["shield_blocked_damage_points"] is None
    assert partial["shield_save_status"] == {"partial_window": 1}


def test_unknown_is_distinct_from_no_damage():
    row = dict(event="shield_damage", status="measured", from_saved_at=100, saved_at=200, unix_time=204)
    assert report([row])["shield_blocked_damage_points"] is None
    assert report([dict(row, blocked_hp=0)])["shield_blocked_damage_points"] == 0
    assert report([dict(row, blocked_hp=-2)])["shield_save_status"] == {"invalid": 1}


def test_safety_reuses_existing_poll_after_defense(monkeypatch):
    state = {"health": 20}
    log = []
    transport = SimpleNamespace(dispatch=lambda *args, **kw: state)
    safety = SafetySystem(SimpleNamespace(transport=transport), None)
    monkeypatch.setattr(safety, "_clear_entanglements", lambda s: None)
    monkeypatch.setattr(safety, "try_defend", lambda: log.append("defense"))
    monkeypatch.setattr(safety._shield_stats, "sample", log.append)
    safety.tick()
    assert log == ["defense", state]


def test_full_and_compact_journals_deduplicate(tmp_path, monkeypatch):
    path = tmp_path / "events.jsonl"
    monkeypatch.setattr(observability, "_event_path", lambda: path)
    observability.emit_event("shield_damage", status="measured", blocked_hp=3.5,
                             from_saved_at=50, saved_at=90, total_tenths=65)
    observability.emit_event("offhand_action", context="torch", outcome="verified", restored=True)
    result = report(json.loads(line) for file in tmp_path.glob("*.jsonl")
                    for line in file.read_text().splitlines())
    assert result["duplicate_records"] == 2
    assert result["shield_blocked_damage_points"] == 3.5
    assert result["offhand_outcomes"] == {"torch": {"verified": 1}}
