"""Offline coverage for Nether death attribution (placeholder coordinates)."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import phase_executor as phase_executor_module
from baritone_client.automator.phase_executor import PhaseExecutor, PhaseHandler
from baritone_client.automator.state_manager import Phase
from baritone_client.common import nether_activity
from baritone_client.common.tasks import PlayerDeathDetected

NETHER = "minecraft:the_nether"
ROWS = {
    "nether_portal": [{"x": 0, "y": 70, "z": 0, "dimension": NETHER},
                      {"x": 60, "y": 70, "z": 60, "dimension": NETHER},
                      {"x": 9, "y": 65, "z": 10, "dimension": "minecraft:overworld"}],
    "nether_fortress": [{"x": 10, "y": 65, "z": 40, "dimension": "the_nether"}],
}


@pytest.fixture
def clock(monkeypatch):
    now = [10_000.0]
    events = []
    monkeypatch.setattr(nether_activity, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(nether_activity, "emit_diagnostic", lambda event, **fields: events.append((event, fields)))
    monkeypatch.setattr(nether_activity, "_LAST", dict.fromkeys(("activity", "at", "spawner", "target")))
    return SimpleNamespace(now=now, events=events)


def _client(dimension=NETHER, error=None):
    def dispatch(route, _payload):
        assert route == "get_state"
        if error is not None:
            raise error
        return {"dimension": dimension, "block_position": {"x": 10, "y": 65, "z": 10}, "is_dead": True}

    return SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))


def _state():
    return SimpleNamespace(get_locations=lambda key: {key: ROWS.get(key, [])})


def test_death_context_names_the_activity_and_distances(clock):
    nether_activity.mark("camp_fight", spawner=(10, 65, 30))
    assert clock.events == [("nether_activity", {"activity": "camp_fight", "spawner": [10, 65, 30],
                                                 "target": None})]
    clock.now[0] += 120
    nether_activity.emit_death_context(_client(), _state())
    event, fields = clock.events[-1]
    assert event == "nether_death_context"
    assert fields["activity"] == "camp_fight" and fields["activity_age_s"] == 120.0
    assert fields["death_pos"] == [10, 65, 10] and fields["spawner"] == [10, 65, 30]
    assert fields["d_portal"] == round((10 ** 2 + 5 ** 2 + 10 ** 2) ** 0.5, 1)
    assert fields["d_fortress"] == 30.0 and fields["d_spawner"] == 20.0


def test_stale_mark_reads_unknown(clock):
    nether_activity.mark("fortress_walk", target=(10, 65, 40))
    clock.now[0] += 1801
    nether_activity.emit_death_context(_client(), _state())
    assert clock.events[-1][1]["activity"] == "unknown"


def test_overworld_death_without_a_recent_mark_emits_nothing(clock):
    nether_activity.emit_death_context(_client("minecraft:overworld"), _state())
    assert clock.events == []


def test_overworld_death_after_a_nether_trip_is_not_a_nether_death(clock):
    nether_activity.mark("camp_return", spawner=(10, 65, 30))
    clock.now[0] += 600
    nether_activity.emit_death_context(_client("minecraft:overworld"), _state())
    assert [event for event, _ in clock.events] == ["nether_activity"]
    # The trip is over: a later Nether death is not blamed on its mark.
    nether_activity.emit_death_context(_client(), _state())
    assert clock.events[-1][1]["activity"] == "unknown"


def test_a_nether_death_reads_unknown_without_a_mark(clock):
    nether_activity.emit_death_context(_client(), _state())
    (event, fields), = clock.events
    assert event == "nether_death_context" and fields["activity"] == "unknown"
    assert fields["activity_age_s"] is None and fields["d_spawner"] is None


@pytest.mark.parametrize("error, emitted", [(PlayerDeathDetected("dead"), True), (RuntimeError("no"), False)])
def test_scheduler_failures_emit_only_for_a_death(clock, error, emitted):
    nether_activity.mark("camp_fight", spawner=(10, 65, 30))
    nether_activity.emit_if_death(error, _client(), _state())
    assert (clock.events[-1][0] == "nether_death_context") is emitted


def test_scheduler_opportunity_death_emits_the_context(monkeypatch):
    from baritone_client.automator import adaptive_scheduler

    class Recorded(Exception):
        pass

    calls = []

    def emit(client, state):
        calls.append((client, state))
        raise Recorded  # stop before the scheduler's bookkeeping

    def hunt(*_args):
        raise PlayerDeathDetected("slain by Blaze")

    monkeypatch.setattr(nether_activity, "emit_death_context", emit)
    monkeypatch.setattr(adaptive_scheduler, "run_role_opportunity", hunt)
    scheduler = adaptive_scheduler.AdaptiveScheduler.__new__(adaptive_scheduler.AdaptiveScheduler)
    scheduler.client, scheduler.state = SimpleNamespace(), SimpleNamespace()
    nether_supply = adaptive_scheduler.OpportunityKind.NETHER_SUPPLY
    with pytest.raises(Recorded):
        scheduler.run_local_opportunity(SimpleNamespace(kind=nether_supply, assigned_role=None))
    assert calls == [(scheduler.client, scheduler.state)]


def test_fortress_walk_is_marked_before_the_walk(monkeypatch):
    from baritone_client.common import nether_travel

    order = []
    monkeypatch.setattr(nether_activity, "mark", lambda activity, **kw: order.append((activity, kw)))
    monkeypatch.setattr(nether_travel, "blaze_travel", lambda *_a, **_k: order.append("walk") or True)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: {
        "dimension": NETHER, "block_position": {"x": 0, "y": 65, "z": 0}}))
    state = SimpleNamespace(get_locations=lambda key: {key: [{"x": 10, "y": 65, "z": 40, "dimension": NETHER}]})
    assert nether_travel.fortress_search_center(client, state, deadline=10 ** 12) == (10, 65, 40)
    assert order == [("fortress_walk", {"target": (10, 65, 40)}), "walk"]


def test_a_recent_mark_still_explains_a_death_the_bridge_cannot_place(clock):
    nether_activity.mark("camp_return", spawner=(10, 65, 30))
    nether_activity.emit_death_context(_client(error=RuntimeError("bridge down")), _state())
    fields = clock.events[-1][1]
    assert fields["activity"] == "camp_return" and fields["death_pos"] is None and fields["d_spawner"] is None
    # The mark is spent: a later death is not blamed on it.
    nether_activity.emit_death_context(_client("minecraft:overworld"), _state())
    assert len(clock.events) == 2


def test_every_failure_is_swallowed(clock):
    nether_activity.emit_death_context(SimpleNamespace(), None)
    nether_activity.emit_death_context(_client(error=PlayerDeathDetected("dead")), SimpleNamespace())
    nether_activity.mark("camp_fight", spawner="not a cell")
    nether_activity.emit_death_context(_client(), SimpleNamespace())
    assert clock.events[-1][1]["d_portal"] is None and clock.events[-1][1]["spawner"] is None


def test_phase_executor_death_path_emits_the_context(monkeypatch):
    calls = []

    class DeadHandler(PhaseHandler):
        def execute(self, client, resources, state):
            raise PlayerDeathDetected("dead")

        def get_name(self):
            return "Dead phase"

        def on_exit(self, client, resources, state):
            pass

    monkeypatch.setattr(phase_executor_module.nether_activity, "emit_death_context",
                        lambda client, state: calls.append((client, state)))
    state = SimpleNamespace(update_progress=lambda *_a, **_k: None, record_phase_payload=lambda *_a, **_k: None)
    client = SimpleNamespace()
    executor = PhaseExecutor(client, SimpleNamespace(refresh_inventory=lambda: None), state,
                             max_retries=3, retry_delay=0, screenshot_enabled=False)
    executor.register_handler(Phase.FOOD_AND_IRON, DeadHandler())
    assert not executor.execute_phase(Phase.FOOD_AND_IRON)
    assert calls == [(client, state)] and executor.interruption_reason == "player_death"
