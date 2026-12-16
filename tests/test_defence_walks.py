"""Defence must not end walks it has no reason to end (live A1 2026-12-15)."""

import threading
import time
from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.common import combat, defence_walks
from baritone_client.common.combat_action import exclusive_combat_action
from baritone_client.common.defense import DefenseDecision, DefenseMode


class Transport:
    def __init__(self, state=None, error=None):
        # The bridge get_state shape: "food_level", not "food".
        self.state = state if state is not None else {"health": 20.0, "food_level": 20}
        self.error = error
        self.sent = []

    def dispatch(self, route, payload, **_kwargs):
        self.sent.append((route, payload))
        if route == "get_state":
            if self.error:
                raise self.error
            return dict(self.state)
        return {}


def client(**kwargs):
    return SimpleNamespace(transport=Transport(**kwargs))


HOLD = DefenseDecision(DefenseMode.RECOVER, "recovery hysteresis")


@pytest.mark.parametrize("health,food,expected", [
    (20.0, 20, True), (12.0, 18, True), (11.9, 20, False), (20.0, 17, False),
])
def test_idle_hysteresis_needs_a_fed_healthy_player(health, food, expected):
    bot = client(state={"health": health, "food_level": food})
    assert defence_walks.idle_hysteresis(bot, HOLD) is expected


def test_idle_hysteresis_also_reads_the_tick_payload_food_key():
    assert defence_walks.idle_hysteresis(client(state={"health": 20.0, "food": 20}), HOLD)


def test_idle_hysteresis_is_only_the_post_fight_timer():
    threat = SimpleNamespace(entity={"type": "minecraft:zombie"})
    assert not defence_walks.idle_hysteresis(client(), DefenseDecision(DefenseMode.RECOVER, "critical health"))
    assert not defence_walks.idle_hysteresis(client(), DefenseDecision(DefenseMode.RECOVER, HOLD.reason, threat))
    assert not defence_walks.idle_hysteresis(client(error=RuntimeError("bridge")), HOLD)
    assert not defence_walks.idle_hysteresis(client(state={"health": 20.0}), HOLD)


def test_a_fed_healthy_hold_no_longer_stops_the_walk(monkeypatch):
    bot = client()
    monkeypatch.setattr(combat, "eat_until_hunger", lambda *_a, **_k: pytest.fail("nothing to eat"))
    assert combat._handle_defense_recovery(bot, HOLD, allow_safe_recovery_movement=False) is False
    assert [r for r, _ in bot.transport.sent] == ["get_state"]  # no #stop, no cancel
    assert bot._last_defense_intervention == "idle_recovery_hysteresis"


def test_a_hungry_hold_still_stops_to_eat(monkeypatch):
    bot = client(state={"health": 20.0, "food_level": 10})
    eaten = []
    monkeypatch.setattr(combat, "eat_until_hunger", lambda *_a, **_k: eaten.append(1) or True)
    assert combat._handle_defense_recovery(bot, HOLD, allow_safe_recovery_movement=False) is True
    assert ("cancel", {}) in bot.transport.sent and eaten == [1]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(defence_walks.time, "monotonic", c.monotonic)
    monkeypatch.setattr(defence_walks.time, "sleep", c.sleep)
    return c


def scripted_walk(bot, clock, results, outcome="defense_abort", spent=10.0):
    timeouts = []

    def walk(timeout):
        timeouts.append(timeout)
        clock.now += min(spent, timeout)  # a real goto stops at its timeout
        ok = results.pop(0)
        if not ok:
            bot._last_navigation_outcome = outcome
        return ok

    return walk, timeouts


def test_a_defence_abort_is_resumed_and_the_wait_is_not_billed(monkeypatch, clock):
    bot = client()
    settled = []

    def settle(_client, until):
        settled.append(until)
        clock.now += 12.0  # the fight, billed to nobody's walk
        return True

    monkeypatch.setattr(defence_walks, "_settle", settle)
    walk, timeouts = scripted_walk(bot, clock, [False, True])
    assert defence_walks.walk_resuming(bot, walk, 90, label="tunnel rejoin")
    assert timeouts == [90, 80] and len(settled) == 1


@pytest.mark.parametrize("outcome,evidence,survival", [
    ("stalled", {}, False),
    ("route_guard_abort", {}, False),
    ("defense_abort", {}, True),
    ("unknown", {"requested_outcome": "timeout"}, False),
])
def test_other_failures_are_not_retried(monkeypatch, clock, outcome, evidence, survival):
    bot = client()
    monkeypatch.setattr(defence_walks, "_settle", lambda *_a: pytest.fail("must not settle"))
    walk, timeouts = scripted_walk(bot, clock, [False, True], outcome=outcome)
    bot._last_navigation_evidence = evidence
    bot._last_navigation_survival_abort = survival
    assert not defence_walks.walk_resuming(bot, walk, 90, label="walk")
    assert len(timeouts) == 1


def test_an_unverified_defence_cancel_is_resumed(monkeypatch, clock):
    bot = client()
    monkeypatch.setattr(defence_walks, "_settle", lambda *_a: True)
    walk, timeouts = scripted_walk(bot, clock, [False, True], outcome="unknown")
    bot._last_navigation_evidence = {"requested_outcome": "defense_abort"}
    assert defence_walks.walk_resuming(bot, walk, 90, label="walk")
    assert len(timeouts) == 2


def test_resumes_are_bounded(monkeypatch, clock):
    bot = client()
    monkeypatch.setattr(defence_walks, "_settle", lambda *_a: True)
    walk, timeouts = scripted_walk(bot, clock, [False] * 9, spent=1.0)
    assert not defence_walks.walk_resuming(bot, walk, 90, label="walk")
    assert len(timeouts) == defence_walks.RESUME_ATTEMPTS


def test_a_stale_outcome_never_causes_a_resume(monkeypatch, clock):
    bot = client()
    bot._last_navigation_outcome = "defense_abort"  # from an earlier walk
    monkeypatch.setattr(defence_walks, "_settle", lambda *_a: pytest.fail("stale outcome"))
    calls = []
    assert not defence_walks.walk_resuming(bot, lambda t: calls.append(t) or False, 90, label="walk")
    assert calls == [90]


def test_the_hard_deadline_bounds_walking_and_settling(monkeypatch, clock):
    bot = client()
    seen = []
    monkeypatch.setattr(defence_walks, "_settle", lambda _c, until: seen.append(until) or True)
    walk, timeouts = scripted_walk(bot, clock, [False, False, True], spent=10.0)
    deadline = clock.now + 15.0
    assert not defence_walks.walk_resuming(bot, walk, 90, label="walk", hard_deadline=deadline)
    assert timeouts == [15, 5] and seen == [deadline, deadline]


def _defence(monkeypatch, replies, modes):
    from baritone_client.common import navigation

    monkeypatch.setattr(navigation, "run_navigation_defense", lambda _c: replies.pop(0))
    monkeypatch.setattr(combat, "_defense_runtime", lambda _c: SimpleNamespace(mode=modes.pop(0)))


def test_settle_needs_clear_defence_and_health(monkeypatch, clock):
    from baritone_client.common import navigation

    replies, modes = [True, None, False], [DefenseMode.ENGAGE, DefenseMode.ALERT, DefenseMode.CLEAR]
    _defence(monkeypatch, replies, modes)
    assert defence_walks._settle(client(), clock.now + 15) is True
    assert not replies and not modes
    monkeypatch.setattr(navigation, "run_navigation_defense", lambda _c: True)
    assert defence_walks._settle(client(), clock.now + 3) is False
    monkeypatch.setattr(navigation, "run_navigation_defense", lambda _c: pytest.fail("hurt"))
    assert defence_walks._settle(client(state={"health": 11.0, "food_level": 20}), clock.now + 15) is False
    assert defence_walks._settle(client(state={"health": 15.0, "food_level": 10}), clock.now + 15) is False


def test_a_fed_player_waits_to_regenerate_before_walking_back(monkeypatch, clock):
    bot = client(state={"health": 13.0, "food_level": 20})
    ticks = []

    def regen(_c):
        ticks.append(1)
        bot.transport.state["health"] = min(20.0, bot.transport.state["health"] + 1.0)
        return False

    from baritone_client.common import navigation
    monkeypatch.setattr(navigation, "run_navigation_defense", regen)
    monkeypatch.setattr(combat, "_defense_runtime", lambda _c: SimpleNamespace(mode=DefenseMode.CLEAR))
    assert defence_walks._settle(bot, clock.now + 15) is True
    assert bot.transport.state["health"] >= defence_walks.RESUME_HEALTH and len(ticks) >= 3
    bot.transport.state["health"] = 13.0
    monkeypatch.setattr(navigation, "run_navigation_defense", lambda _c: False)  # no regen
    assert defence_walks._settle(bot, clock.now + 15) is False


def test_a_closing_threat_is_never_settled(monkeypatch, clock):
    """A defence tick that acts (evade, engage) is never calm."""
    _defence(monkeypatch, [True, False] * 99, [DefenseMode.ALERT] * 999)
    assert defence_walks._settle(client(), clock.now + 15) is False


def test_a_threat_holding_still_in_view_settles_only_after_it_holds(monkeypatch, clock):
    """ALERT also returns False from a defence tick: a skeleton 12 m off, not closing."""
    replies, modes = [False] * 99, [DefenseMode.ALERT] * 99
    _defence(monkeypatch, replies, modes)
    start = clock.now
    assert defence_walks._settle(client(), clock.now + 15) is True
    assert 99 - len(replies) == defence_walks.ALERT_CALM_TICKS
    assert clock.now - start >= (defence_walks.ALERT_CALM_TICKS - 1) * 0.5


def test_an_unreadable_settle_ends_the_walk_instead_of_raising(monkeypatch, clock):
    assert defence_walks._settle(client(error=TimeoutError("bridge")), clock.now + 15) is False


@pytest.mark.parametrize("intervention", ["aquatic", "incomplete_snapshot"])
def test_a_non_fight_defence_abort_is_not_resumed(monkeypatch, clock, intervention):
    bot = client()
    monkeypatch.setattr(defence_walks, "_settle", lambda *_a: pytest.fail("not a fight"))
    walk, timeouts = scripted_walk(bot, clock, [False, True])
    bot._last_defense_intervention = intervention
    assert not defence_walks.walk_resuming(bot, walk, 90, label="walk")
    assert len(timeouts) == 1


def test_walking_and_settling_are_bounded_without_a_hard_deadline(monkeypatch, clock):
    bot = client()
    seen = []

    def settle(_client, until):
        seen.append(until - clock.now)
        clock.now = until  # a fight that uses every second it may
        return True

    monkeypatch.setattr(defence_walks, "_settle", settle)
    walk, timeouts = scripted_walk(bot, clock, [False] * 9, spent=40.0)
    start = clock.now
    assert not defence_walks.walk_resuming(bot, walk, 90, label="walk")
    assert clock.now - start <= 90 + 2 * defence_walks.SETTLE_SECONDS
    assert timeouts == [90, 50, 10]


def test_settle_raises_on_death(monkeypatch, clock):
    from baritone_client.common.tasks import PlayerDeathDetected

    with pytest.raises(PlayerDeathDetected):
        defence_walks._settle(client(state={"health": 0.0, "is_dead": True}), clock.now + 15)


def test_a_waiting_acquire_gets_input_once_a_short_action_ends():
    bot = client()
    held, release = threading.Event(), threading.Event()

    def short_action():
        with exclusive_combat_action(bot):
            held.set()
            release.wait(2)

    worker = threading.Thread(target=short_action)
    worker.start()
    held.wait(2)
    with exclusive_combat_action(bot, blocking=False) as owned:
        assert owned is False  # the old single try
    threading.Timer(0.2, release.set).start()
    with exclusive_combat_action(bot, blocking=False, wait_seconds=2.0) as owned:
        assert owned is True
    worker.join(2)


def _events(tmp_path):
    import json

    path = tmp_path / "telemetry" / "events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_a_cancel_names_its_thread_and_the_real_outcome_is_linked(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    observability.observe_command_response("goto", {"x": 1, "y": 64, "z": 2}, {})
    worker = threading.Thread(
        target=observability.observe_command_response, args=("cancel", {}, {}), name="System-SafetySystem")
    worker.start()
    worker.join()
    assert observability.finish_navigation("stalled", {"cancel_status": "stopped"})
    assert not observability.finish_navigation("stalled", {})  # linked only once
    ended = [e for e in _events(tmp_path) if e["event"] == "navigation_ended"][-1]
    outcome = [e for e in _events(tmp_path) if e["event"] == "navigation_outcome"][-1]
    assert ended["outcome"] == "cancelled"
    assert ended["evidence"]["cancel_source"] == "System-SafetySystem"
    assert outcome["navigation_id"] == ended["navigation_id"]
    assert outcome["outcome"] == "stalled" and outcome["cancel_source"] == "System-SafetySystem"


def test_a_new_walk_or_a_late_finish_does_not_link_to_an_old_cancel(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    observability.observe_command_response("goto", {"x": 1, "y": 64, "z": 2}, {})
    observability.observe_command_response("cancel", {}, {})
    observability.observe_command_response("goto", {"x": 5, "y": 64, "z": 2}, {})
    assert observability.finish_navigation("arrived", {})
    assert not observability.finish_navigation("stalled", {})
    observability.observe_command_response("goto", {"x": 1, "y": 64, "z": 2}, {})
    observability.observe_command_response("cancel", {}, {})
    real = time.monotonic_ns()
    monkeypatch.setattr(observability.time, "monotonic_ns", lambda: real + 11_000_000_000)
    assert not observability.finish_navigation("stalled", {})
    assert not any(e["event"] == "navigation_outcome" for e in _events(tmp_path))


def test_a_column_walk_never_inherits_an_earlier_cancel(tmp_path, monkeypatch):
    """goto_xz walks with chat '#goto', which opens no navigation record."""
    from baritone_client.common import navigation, navigation_supervision

    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    observability.observe_command_response("explore", {}, {})
    observability.observe_command_response("cancel", {}, {})
    monkeypatch.setattr(navigation_supervision, "goto_xz",
                        lambda *_a, **_k: observability.finish_navigation("defense_abort", {}))
    assert navigation.goto_xz(client(), 5, 5) is False
    assert not any(e["event"] == "navigation_outcome" for e in _events(tmp_path))


def test_a_cancel_with_no_walk_records_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(observability, "_ACTIVE_NAVIGATION", None)
    monkeypatch.setattr(observability, "_CANCELLED_NAVIGATION", None)
    observability.observe_command_response("cancel", {}, {})
    assert not (tmp_path / "telemetry" / "events.jsonl").exists()
