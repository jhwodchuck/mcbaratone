import json
from types import SimpleNamespace

import pytest

from baritone_client import observability, pearl_report
from baritone_client.common import pearl_telemetry as telemetry
from baritone_client.production_report import history


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    return tmp_path / "telemetry"


def test_hunt_history_and_report(journal, monkeypatch):
    clock = iter([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 130.0])
    monkeypatch.setattr(telemetry, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    hunt = telemetry.Hunt(object(), target=12, initial=3)
    hunt.record("encounter", mob_id=123, distance=2.75, position=(1, 2, 3), debug="excluded")
    hunt.record("confirmed_kill")
    hunt.record("shelter_use", success=False)
    hunt.record("shelter_use", success=True)
    hunt.record("navigation_stall", success=False, reason="path blocked")
    hunt.record("encounter")
    hunt.record("lost_target")
    hunt.finish(4, "timeout")
    hunt.finish(8, "duplicate")
    hunt.record("confirmed_kill")
    rows = list(history(journal, 0))
    assert len(rows) == 9
    assert {row["hunt_id"] for row in rows} == {hunt.hunt_id}
    assert rows[1]["position"] == [1, 2, 3] and rows[1]["mob_id"] == 123
    assert "debug" not in rows[1]
    assert rows[-1]["gained"] == 1 and rows[-1]["target"] == 12
    assert pearl_report.report(rows + rows) == {
        "completed": 1, "unfinished": 0, "productive": 1, "unreadable_inventory": 0,
        "elapsed_s": 120, "pearls_gained": 1, "stop_reasons": {"timeout": 1},
        "encounters": 2, "confirmed_kills": 1, "shelter_uses": 1, "navigation_stalls": 1,
        "pearls_per_measured_hour": 30.0,
    }


@pytest.mark.parametrize("initial, final", [(None, 8), (2, None), (-1, 8), (False, 8)])
def test_invalid_inventory_is_unknown_not_zero(journal, initial, final):
    telemetry.Hunt(None, 12, initial).finish(final, "unreadable")
    rows = list(history(journal, 0))
    assert rows[-1]["gained"] is None
    result = pearl_report.report(rows)
    assert result["unreadable_inventory"] == 1
    assert result["pearls_per_measured_hour"] is None


def test_rotated_history_interrupted_hunt_and_partial_tail(journal, monkeypatch, capsys):
    hunt = telemetry.Hunt(None, 12, 5)
    path = journal / "job_history.jsonl"
    path.rename(journal / "job_history.jsonl.1")
    hunt.finish(3, "retreat")
    telemetry.Hunt(None, 12, 3)
    with path.open("ab") as output:
        output.write(b'\xff\n{"partial":')
    monkeypatch.setattr("sys.argv", ["pearl_report", str(journal), str(path), "--hours", "1"])
    pearl_report.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["completed"] == summary["unfinished"] == 1
    assert not summary["productive"] and not summary["pearls_gained"]


def test_unavailable_sink_does_not_interrupt_hunt(monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr(observability, "emit_event", broken)
    hunt = telemetry.Hunt(None, 7, 3)
    hunt.record("encounter")
    hunt.finish(5, "timeout")
    assert hunt.finished
