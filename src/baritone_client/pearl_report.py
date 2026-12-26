"""Summarize Enderman hunts from a telemetry directory or job_history.jsonl files."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import time

from .common.pearl_telemetry import COUNTERS
from .production_report import history


def report(records):
    """Count each completed hunt once, even when input files overlap."""
    starts = set()
    ends = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        key = row.get("hunt_id")
        if not isinstance(key, str) or not key:
            continue
        if row.get("event") == "pearl_hunt_start":
            starts.add(key)
        elif row.get("event") == "pearl_hunt_end":
            ends[key] = row

    totals = Counter(dict.fromkeys(COUNTERS.values(), 0))
    reasons = Counter()
    elapsed = gained = measured = measured_seconds = timed_gain = productive = 0
    for row in ends.values():
        for field in COUNTERS.values():
            value = row.get(field)
            if type(value) is int and value >= 0:
                totals[field] += value
        reason = row.get("reason")
        reasons[reason if isinstance(reason, str) and reason else "unknown"] += 1
        duration = row.get("elapsed_s")
        timed = type(duration) in (int, float) and math.isfinite(duration) and duration > 0
        if timed:
            elapsed += duration
        before, after = row.get("initial"), row.get("final")
        if not all(type(value) is int and value >= 0 for value in (before, after)):
            continue
        measured += 1
        productive += after > before
        gained += max(0, after - before)
        if timed:
            measured_seconds += duration
            timed_gain += max(0, after - before)
    return dict(completed=len(ends), unfinished=len(starts - ends.keys()), productive=productive,
                unreadable_inventory=len(ends) - measured, elapsed_s=round(elapsed, 3),
                pearls_gained=gained, stop_reasons=dict(reasons), **totals,
                pearls_per_measured_hour=round(timed_gain * 3600 / measured_seconds, 2) if measured_seconds else None)


def _read(paths, since):
    for path in paths:
        if path.is_dir():
            yield from history(path, since)
            continue
        with path.open("rb") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                stamp = row.get("unix_time") if isinstance(row, dict) else None
                if type(stamp) in (float, int) and math.isfinite(stamp) and stamp >= since:
                    yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--hours", type=float, help="restrict to the last N hours")
    args = parser.parse_args()
    if args.hours is not None and not (0 < args.hours < math.inf):
        parser.error("--hours must be finite and positive")
    since = time.time() - 3600 * args.hours if args.hours else 0
    try:
        summary = report(_read(args.paths, since))
    except OSError as exc:
        parser.error(str(exc))
    print(json.dumps(summary, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
