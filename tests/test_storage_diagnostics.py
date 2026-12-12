"""Offline evidence checks for home visits and local work."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import spent_gear, work_progress
from baritone_client.common import container_reads, storage_diagnostics


@pytest.fixture
def events(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    return lambda: [json.loads(line) for line in observability._event_path().read_text().splitlines()]


def screen(chest=1, carried=4, sync=2):
    slots = [{"slot": i, "id": "minecraft:air", "count": 0} for i in range(63)]
    for index, amount in ((0, chest), (27, carried)):
        if amount:
            slots[index].update(id="minecraft:carrot", count=amount)
    return {"data": {"sync_id": sync, "slots": slots}}


@pytest.mark.parametrize("after,outcome", [
    (screen(0, 5), "confirmed"), (screen(), "unchanged"),
    (screen(0, 4), "inconsistent_delta"), (screen(0, 5, sync=3), "unverified"),
    ({"slots": []}, "unverified"), (None, "unverified"),
])
def test_withdraw_reports_evidence_separately_from_clicks(events, after, outcome):
    storage_diagnostics.report_transfer("withdraw", (1, 2, 3), screen(), after, 1)
    record, = events()
    assert record["reported_stacks"] == 1
    assert record["outcome"] == outcome
    assert record.get("items", {}) == ({"minecraft:carrot": 1} if outcome == "confirmed" else {})


def test_deposit_counts_partial_stacks_in_both_views(events):
    storage_diagnostics.report_transfer("deposit", (1, 2, 3), screen(), screen(4, 1), 1)
    record, = events()
    assert record["items"] == {"minecraft:carrot": 3}
    assert record["free_before"] == record["free_after"] == 26


def test_access_rejection_is_attributed_without_opening(events, monkeypatch):
    monkeypatch.setattr(container_reads, "approach_container", lambda *a, **kw: False)
    assert container_reads.open_verified_container(None, (3, 4, 5), attempts=4,
                                                   allow_recovery_access=False) is None
    record, = events()
    assert record["chest"] == [3, 4, 5]
    assert record["outcome"] == "approach_refused"


def test_plan_distinguishes_unscanned_from_full_and_excluded(events, monkeypatch):
    rows = [((1, 64, 2), {}, 0), ((2, 64, 2), {}, None),
            ((3, 64, 2), {"metadata_json": {"player_owned": True}}, 9)]
    monkeypatch.setattr(spent_gear, "_home_rows", lambda *a: rows)
    monkeypatch.setattr("baritone_client.common.chest_pairs.chest_partner", lambda *a: None)
    spent_gear.home_deposit_targets(None, None, (0, 64, 2), {"minecraft:stone"})
    plan, = events()
    assert [r["catalog_free"] for r in plan["ranked_targets"]] == [None, 0]
    assert plan["skipped"]["player_owned"] == 1


def test_unproductive_attempt_records_streak(events):
    work_progress.record_productive_attempt(SimpleNamespace(), "crop_farm", {}, {}, detail="no crops")
    event, = events()
    assert event["event"] == "productive_attempt" and not event["progressed"]
    assert event["kind_streak"] == 1 and event["delta"] == {}


@pytest.mark.parametrize("output", ["b" * 40, "private path", None])
def test_startup_records_only_valid_commit_or_unknown(events, monkeypatch, tmp_path, output):
    monkeypatch.setattr(observability, "__file__", str(tmp_path / "src/baritone_client/observability.py"))
    (tmp_path / ".git").mkdir()

    def git(*args, **kwargs):
        assert kwargs["timeout"] <= 2
        if output is None:
            raise subprocess.TimeoutExpired("git", 2)
        return output

    monkeypatch.setattr(observability.platform, "platform", lambda: "test")
    monkeypatch.setattr(subprocess, "check_output", git)
    observability.configure_event_journal(tmp_path)
    record, = events()
    assert record["source_revision"] == (output if output == "b" * 40 else None)


def test_failed_journal_preserves_open_screen_and_work(monkeypatch):
    from baritone_client.common import harness_ops

    def unavailable(*args, **kwargs):
        raise OSError("journal unavailable")

    monkeypatch.setattr(observability, "emit_event", unavailable)
    monkeypatch.setattr(harness_ops, "available", lambda: True)
    monkeypatch.setattr(harness_ops, "open_container", lambda *a, **kw: True)
    monkeypatch.setattr(container_reads, "approach_container", lambda *a, **kw: True)
    opened = screen()
    client = SimpleNamespace(transport=SimpleNamespace(
        dispatch=lambda route, _: {"id": "minecraft:chest"} if route == "get_block" else opened
    ))
    assert container_reads.open_verified_container(client, (1, 2, 3), attempts=1,
                                                   allow_recovery_access=False) is opened
    storage_diagnostics.report_transfer("withdraw", (1, 2, 3), opened, screen(0, 5), 1)
    catalog = SimpleNamespace(list_containers=lambda: [])
    assert spent_gear.home_deposit_targets(client, catalog, (1, 2, 3), set()) == []
    assert work_progress.record_productive_attempt(SimpleNamespace(), "mine", {}, {"ore": 1}).progressed
