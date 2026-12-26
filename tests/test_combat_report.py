"""Replay synthetic combat journal and blackbox records offline."""

import json
from collections import deque
from datetime import datetime, timezone
from types import SimpleNamespace

from baritone_client import observability
from baritone_client.common.combat_director import TacticalStrategy, record_strategy
from baritone_client.common.combat_interruption import RouteInterruption
from baritone_client.common.combat_report import _read_records, main, report
from baritone_client.common.combat_telemetry import get_combat_telemetry


def event(name, timestamp, encounter="fight", session="run", **fields):
    return {
        "event": name,
        "unix_time": timestamp,
        "session_id": session,
        "encounter_id": encounter,
        **fields,
    }


def test_replayed_blackbox_overlap_and_death():
    start = event(
        "combat_start", 100, player={"health": 16},
        threats=[{"type": "zombie"}, {"type": "skeleton"}, {"type": "skeleton"}],
    )
    action = event("combat_action", 102, action="melee_attack", outcome="dispatched")
    damage = event("combat_damage", 104, damage=4, player={"health": 12})
    death = {
        "event": "death_state",
        "session_id": "run",
        "timestamp": datetime.fromtimestamp(105, tz=timezone.utc).isoformat(),
    }
    records = [
        damage,
        start,
        event("combat_decision", 101, decision="engage", reason="single threat", target={"type": "zombie"}),
        action,
        event("combat_target_damage", 103, damage=3),
        death,
        damage,
        dict(reversed(list(action.items()))),
    ]

    summary = report(records, since=100, until=106)
    encounter, = summary["encounters"]
    assert summary["duplicate_records"] == 2
    assert summary["open_encounters"] == 1
    assert summary["death_records"] == 1
    assert summary["unassigned_deaths"] == 0
    assert summary["outcomes"] == {}
    assert encounter["death_observed"]
    assert encounter["outcome"] is None
    assert encounter["target_types"] == ["zombie"]
    assert encounter["decisions"] == {"engage": 1}
    assert encounter["action_outcomes"] == {"melee_attack": {"dispatched": 1}}
    assert encounter["observed_target_health_loss"] == 3
    assert encounter["observed_player_health_loss"] == 4
    assert encounter["minimum_sampled_player_health"] == 12
    assert summary["observed_target_health_loss"] == 3
    assert summary["observed_player_health_loss"] == 4
    assert summary["action_counts"] == {"melee_attack": 1}
    assert summary["decision_reasons"] == {"single threat": 1}
    assert summary["encounters_by_observed_target_type"] == {"zombie": 1}
    assert summary["encounters_by_observed_threat_type"] == {"zombie": 1, "skeleton": 1}


def test_window_can_contain_end_without_start_and_separates_sessions():
    summary = report(
        [
            event("combat_start", 100),
            event("combat_end", 103, outcome="escape_failed"),
            event("combat_start", 102, session="other"),
            event("combat_end", 105, session="other", outcome="target_killed"),
            event("death_state", 104, session="unrelated"),
        ],
        since=102,
        until=105,
    )
    assert summary["outcomes"] == {"escape_failed": 1}
    assert summary["failed_escape_outcomes"] == 1
    assert summary["failed_escape_attempts"] == 0
    assert summary["unassigned_deaths"] == 1
    assert summary["open_encounters"] == 1
    assert summary["encounters_missing_start"] == 1
    assert {row["session_id"] for row in summary["encounters"]} == {"run", "other"}


def test_death_is_unassigned_when_multiple_encounters_are_open():
    summary = report([
        event("combat_start", 100),
        event("combat_start", 101, encounter="second"),
        event("death_state", 102),
    ])
    assert summary["unassigned_deaths"] == 1
    assert all(not row["death_observed"] for row in summary["encounters"])


def test_old_incomplete_encounter_is_not_assigned_to_a_later_death():
    summary = report([
        event("combat_start", 100),
        event("death_state", 161),
    ])
    assert summary["unassigned_deaths"] == 1
    assert not summary["encounters"][0]["death_observed"]


def test_nested_escape_failure_and_ranged_observations_are_action_counts():
    failed = event("combat_action", 101, action="escape_route", outcome="failed")
    summary = report([
        event("combat_start", 100),
        failed,
        event("combat_action", 102, action="escape_route", outcome="verified"),
        event("combat_action", 103, action="ranged_attack_observation", outcome="target_disappeared"),
        event("combat_end", 104, outcome="area_clear"),
        failed,
    ])
    assert summary["outcomes"] == {"area_clear": 1}
    assert summary["failed_escape_outcomes"] == 0
    assert summary["failed_escape_attempts"] == 1
    assert summary["action_counts"] == {"escape_route": 2, "ranged_attack_observation": 1}
    assert summary["action_outcomes"]["ranged_attack_observation"] == {"target_disappeared": 1}


def test_cli_accepts_rotated_logs_with_truncated_lines(tmp_path, monkeypatch, capsys):
    journal = tmp_path / "events.jsonl"
    journal.write_text(
        json.dumps(event("combat_end", 2, outcome="area_clear")) + "\n{\"ev",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["combat_report", str(journal)])
    main()
    assert json.loads(capsys.readouterr().out)["outcomes"] == {"area_clear": 1}


def test_open_standoff_span_and_explicit_completed_durations():
    summary = report([
        event("combat_start", 100, encounter="standoff"),
        event("combat_snapshot", 120, encounter="standoff"),
        event("combat_snapshot", 320, encounter="standoff"),
        event("combat_end", 322, encounter="closed", duration_s=17),
        event("combat_end", 323, encounter="missing_duration"),
        event("combat_snapshot", 330, encounter="standoff"),
    ], since=110, until=330)
    standoff, closed, missing = summary["encounters"]
    assert standoff["open_observation_span_lower_bound_s"] == 200
    assert standoff["duration_s"] is None
    assert closed["duration_s"] == 17
    assert closed["open_observation_span_lower_bound_s"] is None
    assert missing["duration_s"] is None
    assert summary["completed_duration_count"] == 1
    assert summary["completed_duration_total_s"] == 17
    assert summary["completed_duration_max_s"] == 17
    assert summary["open_observation_span_count"] == 1
    assert summary["open_observation_span_total_lower_bound_s"] == 200
    assert summary["open_observation_span_max_lower_bound_s"] == 200


def test_out_of_range_health_and_duration_do_not_break_replay():
    summary = report([
        event("combat_start", 100, player={"health": 10**400}),
        event("combat_end", 200, duration_s=10**400),
    ])
    encounter, = summary["encounters"]
    assert encounter["minimum_sampled_player_health"] is None
    assert summary["completed_duration_count"] == 0


def test_tactical_replay_keeps_selection_attempt_and_verified_observation_distinct():
    def strategy(timestamp, name, outcome):
        return event(
            "combat_action", timestamp, action="tactical_strategy",
            strategy=name, outcome=outcome, target={"type": "blaze"},
        )

    verified = strategy(108, "cover", "verified")
    summary = report([
        event("combat_start", 100, player={"health": 16}),
        strategy(101, "ranged", "selected"),
        strategy(102, "ranged", "attempted"),
        event("combat_action", 103, action="ranged_attack_observation", outcome="target_disappeared"),
        strategy(104, "ranged", "handled"),
        strategy(105, "cover", "selected"),
        strategy(106, "cover", "attempted"),
        event("combat_damage", 107, damage=2),
        verified,
        verified,
        strategy(109, None, "selected"),
        strategy(110, "escape", "selected"),
        event("combat_end", 111, outcome="area_clear"),
    ])
    assert summary["tactical_strategy_outcomes"] == {
        "ranged": {"selected": 1, "attempted": 1, "handled": 1},
        "cover": {"selected": 1, "attempted": 1, "verified": 1},
        "unknown": {"selected": 1},
        "escape": {"selected": 1},
    }
    assert summary["observed_tactical_strategy_switches"] == 1
    assert summary["outcomes"] == {"area_clear": 1}
    assert summary["observed_player_health_loss"] == 2
    assert summary["action_outcomes"]["ranged_attack_observation"] == {"target_disappeared": 1}


def test_work_interruption_replay_retains_resumption_after_combat_ends():
    def transition(timestamp, interruption_id, outcome, route="goto"):
        return event(
            "combat_work_interruption", timestamp, encounter=None,
            interruption_id=interruption_id, route=route, outcome=outcome,
        )

    resumed = transition(107, "trip-1", "resumed")
    summary = report([
        transition(99, "earlier", "interrupted"),
        event("combat_start", 101),
        transition(102, "trip-1", "interrupted"),
        transition(103, "earlier", "resumed"),
        event("combat_end", 105, outcome="area_clear"),
        resumed,
        resumed,
        transition(108, "trip-2", "interrupted", route="nether_goto"),
        transition(109, "trip-2", "abandoned", route="nether_goto"),
        transition(110, "trip-3", "interrupted"),
        transition(111, None, None),
    ], since=100)
    assert summary["work_interruption_transitions_by_route"] == {
        "goto": {"interrupted": 2, "resumed": 2, "unknown": 1},
        "nether_goto": {"interrupted": 1, "abandoned": 1},
    }
    assert summary["observed_work_interruption_lifecycles"] == {
        "resumed": 1, "abandoned": 1,
        "missing_interrupted_record": 1, "no_terminal_record": 1,
    }
    assert summary["uncorrelated_work_interruption_records"] == 1
    assert len(summary["encounters"]) == 1


def test_runtime_tactics_and_interruption_survive_journal_serialization(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(observability, "_RECENT_EVENTS", deque(maxlen=4000))
    client = SimpleNamespace(transport=SimpleNamespace())
    recorder = get_combat_telemetry(client)
    recorder.begin_encounter(source="defend_or_flee", purpose="hostile_defense")
    encounter_id = recorder.encounter_id
    decision = SimpleNamespace(reason="ranged threat", primary=None)
    record_strategy(client, TacticalStrategy.COVER, decision, "selected")
    record_strategy(client, TacticalStrategy.COVER, decision, "attempted")
    recorder.end_encounter(outcome="area_clear")

    route = RouteInterruption(client, "goto", {"x": 4, "y": 65, "z": 8})
    assert not route.recover(
        {}, permitted=False, within_deadline=lambda: True,
        verify=lambda state: state, route_safe=lambda state: True,
    )

    records = list(_read_records([tmp_path / "telemetry" / "events.jsonl"]))
    strategy, = [row for row in records if row.get("outcome") == "selected"]
    assert strategy["strategy"] == "cover"
    assert strategy["encounter_id"] == encounter_id
    interruptions = [row for row in records if row["event"] == "combat_work_interruption"]
    assert len(interruptions) == 2
    assert {row["session_id"] for row in interruptions} == {strategy["session_id"]}
    assert len({row["interruption_id"] for row in interruptions}) == 1
    summary = report(records)
    assert summary["tactical_strategy_outcomes"] == {"cover": {"selected": 1, "attempted": 1}}
    assert summary["observed_work_interruption_lifecycles"] == {"abandoned": 1}
    assert summary["uncorrelated_work_interruption_records"] == 0


def test_close_contact_response_requires_same_mob_session_and_acknowledgement():
    spider = {"type": "minecraft:spider", "uuid": "a", "id": 3, "distance": 2.8}
    second = dict(spider, uuid="b", type="zombie")
    contact = event("combat_decision", 10, purpose="hostile_defense", decision="evade",
                    threats=[spider, second, dict(spider, uuid="c", distance=2.9),
                             {"type": "husk", "distance": 1}, None])

    def swing(time, mob, **kw):
        return event("combat_action", time, action="melee_attack", outcome="dispatched",
                     target=mob, bridge_result={"attacked": True}, **kw)

    records = [swing(11.5, spider), contact, swing(9, second), dict(contact, unix_time=11),
               swing(10.1, second, session="another"), swing(10.2, second, encounter="other"),
               dict(swing(10.3, second), bridge_result={}), swing(12, spider), contact,
               dict(swing(10.4, second), outcome="declined")]
    summary = report(records)
    assert summary["observed_close_contacts"] == 2
    assert summary["contacts_with_acknowledged_swing"] == 1
    assert summary["contacts_without_observed_swing"] == 1
    assert summary["max_observed_contact_to_swing_s"] == 1.5
    assert report(records, until=11.5)["max_observed_contact_to_swing_s"] is None
    assert report(records, since=11.1)["observed_close_contacts"] == 0
