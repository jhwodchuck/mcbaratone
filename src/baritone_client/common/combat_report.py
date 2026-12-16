"""Summarize combat journal and death blackbox JSONL without a live client."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _timestamp(record: dict[str, Any]) -> float | None:
    timestamp = _number(record.get("unix_time"))
    if timestamp is not None:
        return timestamp
    value = record.get("timestamp")
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _label(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def report(
    records: Iterable[dict[str, Any]],
    *,
    since: float | None = None,
    until: float | None = None,
) -> dict[str, Any]:
    """Aggregate records in a Unix timestamp window, with an exclusive end.

    Action counts count telemetry records. A single route can emit an
    attempted record and a subsequent verified or failed record.
    Strategy outcomes count explicit strategy records. Other combat evidence
    remains at encounter scope. Switches compare observed selections only.
    Work lifecycles require a session ID and interruption ID, and may be
    partial when a capture or time window omits a transition.
    Death association is inferred from one recently observed open encounter
    in the same session, since death records carry no encounter ID.
    """
    if any(bound is not None and not math.isfinite(bound) for bound in (since, until)):
        raise ValueError("window bounds must be finite")
    if since is not None and until is not None and since >= until:
        raise ValueError("since must precede until")
    encounters: dict[tuple[str | None, str], dict[str, Any]] = {}
    previous_strategies: dict[tuple[str | None, str], str] = {}
    work_transitions: dict[str, Counter] = {}
    work_lifecycles: dict[tuple[str, str], set[str]] = {}
    uncorrelated_work_records = 0
    ordered: list[tuple[float, dict[str, Any]]] = []
    seen: set[str] = set()
    duplicate_records = 0
    for record in records:
        event = _label(record.get("event"))
        if not event or not (event.startswith("combat_") or event == "death_state"):
            continue
        timestamp = _timestamp(record)
        if since is not None and (timestamp is None or timestamp < since):
            continue
        if until is not None and (timestamp is None or timestamp >= until):
            continue
        if timestamp is not None or record.get("monotonic_ns") is not None:
            fingerprint = json.dumps(record, sort_keys=True, separators=(",", ":"))
            if fingerprint in seen:
                duplicate_records += 1
                continue
            seen.add(fingerprint)
        ordered.append((timestamp if timestamp is not None else math.inf, record))

    deaths = 0
    unassigned_deaths = 0
    first_seen: dict[tuple[str | None, str], float] = {}
    last_seen: dict[tuple[str | None, str], float] = {}
    for timestamp, record in sorted(ordered, key=lambda item: item[0]):
        event = record["event"]
        session = _label(record.get("session_id"))
        if event == "combat_work_interruption":
            route = _label(record.get("route")) or "unknown"
            outcome = _label(record.get("outcome")) or "unknown"
            work_transitions.setdefault(route, Counter())[outcome] += 1
            interruption_id = _label(record.get("interruption_id"))
            if session and interruption_id:
                work_lifecycles.setdefault((session, interruption_id), set()).add(outcome)
            else:
                uncorrelated_work_records += 1
            continue
        if event == "death_state":
            deaths += 1
            candidates = [
                row for key, row in encounters.items()
                if session is not None and key[0] == session
                and not row["ended"] and not row["death_observed"]
                and key in last_seen and timestamp - last_seen[key] <= 60
            ]
            if len(candidates) == 1:
                candidates[0]["death_observed"] = True
            else:
                unassigned_deaths += 1
            continue

        encounter_id = _label(record.get("encounter_id"))
        if encounter_id is None:
            continue
        key = (session, encounter_id)
        if math.isfinite(timestamp):
            first_seen.setdefault(key, timestamp)
            last_seen[key] = timestamp
        if key not in encounters:
            encounters[key] = {
                "session_id": session,
                "encounter_id": encounter_id,
                "purpose": None,
                "started": False,
                "ended": False,
                "outcome": None,
                "end_reason": None,
                "duration_s": None,
                "death_observed": False,
                "observed_player_health_loss": 0.0,
                "observed_target_health_loss": 0.0,
                "minimum_sampled_player_health": None,
                "target_types": set(),
                "observed_threat_types": set(),
                "decisions": Counter(),
                "decision_reasons": Counter(),
                "action_outcomes": {},
                "tactical_strategy_outcomes": {},
                "observed_tactical_strategy_switches": 0,
            }
        row = encounters[key]
        row["purpose"] = row["purpose"] or _label(record.get("purpose"))
        if event == "combat_start":
            row["started"] = True
        elif event == "combat_end":
            row["ended"] = True
            row["outcome"] = _label(record.get("outcome"))
            row["end_reason"] = _label(record.get("reason"))
            duration = _number(record.get("duration_s"))
            if duration is not None and duration >= 0:
                row["duration_s"] = duration
        elif event == "combat_decision" and (decision := _label(record.get("decision"))):
            row["decisions"][decision] += 1
            if reason := _label(record.get("reason")):
                row["decision_reasons"][reason] += 1
        elif event == "combat_action":
            action = _label(record.get("action"))
            if action:
                outcome = _label(record.get("outcome")) or "unknown"
                outcomes = row["action_outcomes"].setdefault(action, Counter())
                outcomes[outcome] += 1
                if action == "tactical_strategy":
                    strategy = _label(record.get("strategy")) or "unknown"
                    row["tactical_strategy_outcomes"].setdefault(strategy, Counter())[outcome] += 1
                    if outcome == "selected":
                        previous = previous_strategies.pop(key, None)
                        if strategy != "unknown":
                            if previous is not None and previous != strategy:
                                row["observed_tactical_strategy_switches"] += 1
                            previous_strategies[key] = strategy
        elif event in ("combat_damage", "combat_target_damage"):
            damage = _number(record.get("damage"))
            if damage is not None and damage > 0:
                field = (
                    "observed_player_health_loss"
                    if event == "combat_damage" else "observed_target_health_loss"
                )
                row[field] += damage

        player = record.get("player")
        health = _number(player.get("health")) if isinstance(player, dict) else None
        if health is not None:
            minimum = row["minimum_sampled_player_health"]
            row["minimum_sampled_player_health"] = health if minimum is None else min(health, minimum)
        target = record.get("target")
        if isinstance(target, dict) and (target_type := _label(target.get("type"))):
            row["target_types"].add(target_type)
        threats = record.get("threats")
        if isinstance(threats, list):
            for threat in threats:
                if isinstance(threat, dict) and (threat_type := _label(threat.get("type"))):
                    row["observed_threat_types"].add(threat_type)

    rows = list(encounters.values())
    outcomes = Counter(row["outcome"] for row in rows if row["outcome"])
    actions: dict[str, Counter] = {}
    strategy_outcomes: dict[str, Counter] = {}
    decisions: Counter = Counter()
    reasons: Counter = Counter()
    target_types: Counter = Counter()
    threat_types: Counter = Counter()
    completed_durations = []
    open_spans = []
    for key, row in encounters.items():
        span = None
        if not row["ended"] and key in first_seen:
            span = last_seen[key] - first_seen[key]
            open_spans.append(span)
        row["open_observation_span_lower_bound_s"] = span
        if row["duration_s"] is not None:
            completed_durations.append(row["duration_s"])
        for action, action_outcomes in row["action_outcomes"].items():
            actions.setdefault(action, Counter()).update(action_outcomes)
        for strategy, observations in row["tactical_strategy_outcomes"].items():
            strategy_outcomes.setdefault(strategy, Counter()).update(observations)
        decisions.update(row["decisions"])
        reasons.update(row["decision_reasons"])
        target_types.update(row["target_types"])
        threat_types.update(row["observed_threat_types"])
        row["target_types"] = sorted(row["target_types"])
        row["observed_threat_types"] = sorted(row["observed_threat_types"])
    work_lifecycle_counts: Counter = Counter()
    for states in work_lifecycles.values():
        terminals = states & {"resumed", "abandoned"}
        if len(terminals) > 1:
            work_lifecycle_counts["conflicting_outcomes"] += 1
        elif "interrupted" not in states:
            work_lifecycle_counts["missing_interrupted_record"] += 1
        elif terminals:
            work_lifecycle_counts[next(iter(terminals))] += 1
        else:
            work_lifecycle_counts["no_terminal_record"] += 1
    return {
        "encounters": rows,
        "outcomes": dict(outcomes),
        "failed_escape_outcomes": outcomes["escape_failed"],
        "failed_escape_attempts": actions.get("escape_route", {}).get("failed", 0),
        "action_counts": {action: sum(counts.values()) for action, counts in actions.items()},
        "action_outcomes": actions,
        "tactical_strategy_outcomes": strategy_outcomes,
        "observed_tactical_strategy_switches": sum(
            row["observed_tactical_strategy_switches"] for row in rows
        ),
        "work_interruption_transitions_by_route": work_transitions,
        "observed_work_interruption_lifecycles": work_lifecycle_counts,
        "uncorrelated_work_interruption_records": uncorrelated_work_records,
        "decisions": decisions,
        "decision_reasons": reasons,
        "encounters_by_observed_target_type": target_types,
        "encounters_by_observed_threat_type": threat_types,
        "observed_player_health_loss": sum(row["observed_player_health_loss"] for row in rows),
        "observed_target_health_loss": sum(row["observed_target_health_loss"] for row in rows),
        "open_encounters": sum(not row["ended"] for row in rows),
        "completed_duration_count": len(completed_durations),
        "completed_duration_total_s": sum(completed_durations),
        "completed_duration_max_s": max(completed_durations, default=None),
        "open_observation_span_count": len(open_spans),
        "open_observation_span_total_lower_bound_s": sum(open_spans),
        "open_observation_span_max_lower_bound_s": max(open_spans, default=None),
        "encounters_missing_start": sum(not row["started"] for row in rows),
        "death_records": deaths,
        "unassigned_deaths": unassigned_deaths,
        "duplicate_records": duplicate_records,
    }


def _read_records(paths: Iterable[Path]) -> Iterable[dict[str, Any]]:
    for path in paths:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    yield record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path, help="Journal and blackbox JSONL files")
    parser.add_argument("--since", type=float, help="Inclusive Unix timestamp in seconds")
    parser.add_argument("--until", type=float, help="Exclusive Unix timestamp in seconds")
    args = parser.parse_args()
    try:
        summary = report(_read_records(args.paths), since=args.since, until=args.until)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
