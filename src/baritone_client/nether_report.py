"""Daily Nether progression from retained job history, including rotated files."""

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .production_report import history


def daily_progress(records, zone=timezone.utc):
    """Count executions independently of scheduler selections and job outcomes."""
    days = {}
    for row in records:
        if not isinstance(row, dict) or type(row.get("unix_time")) not in (int, float):
            continue
        event = row.get("event")
        if event not in ("scheduler_decision", "nether_attempt", "blaze_hunt", "blaze_result"):
            continue
        try:
            date = datetime.fromtimestamp(row["unix_time"], zone).date().isoformat()
        except (ValueError, OSError, OverflowError):
            continue
        day = days.setdefault(date, dict(holds=0, selections=0, attempts=None, hunts=None, peak_rods=None))
        # Legacy records have no execution evidence, even on a phase selection.
        if "blaze_rods" in row or event != "scheduler_decision":
            if day["attempts"] is None:
                day.update(attempts=0, hunts=0)
            rods = row.get("blaze_rods")
            if type(rods) is int and rods >= 0:
                day["peak_rods"] = max(rods, day["peak_rods"] or 0)
        if event == "scheduler_decision":
            day["holds"] += row.get("held_phase") == "NETHER_AND_BLAZE"
            day["selections"] += row.get("selected") == "NETHER_AND_BLAZE"
        elif event == "nether_attempt":
            day["attempts"] += 1
        elif event == "blaze_hunt":
            day["hunts"] += 1
    return dict(sorted(days.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("telemetry", type=Path)
    parser.add_argument("--utc-offset", type=int, default=0, choices=range(-12, 15))
    args = parser.parse_args()
    days = daily_progress(history(args.telemetry, since=0), timezone(timedelta(hours=args.utc_offset)))
    if not days:
        parser.error("no valid scheduler or Nether events in the supplied directory")
    print(json.dumps(days, indent=2))


if __name__ == "__main__":
    main()
