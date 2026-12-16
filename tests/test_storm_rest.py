"""Phantoms near home send the bot to bed instead of into a futile flight."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import safety_recovery, storm_rest
from baritone_client.automator.adaptive_scheduler import (
    AdaptiveScheduler,
    LocalOpportunity,
    OpportunityKind,
)

BED = (100, 64, 200)


class _Client:
    def __init__(self, *, pos=(103, 64, 201), health=20.0, dimension="minecraft:overworld",
                 bed_block="minecraft:red_bed", chat=()):
        self.live = {}
        self.pos, self.health, self.dimension = pos, health, dimension
        self.bed_block, self.chat = bed_block, list(chat)
        self.calls = []
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    def dispatch(self, route, payload):
        self.calls.append((route, payload))
        if route == "get_state":
            x, y, z = self.pos
            return {**self.live, "block_position": {"x": x, "y": y, "z": z}, "health": self.health,
                    "dimension": self.dimension, "is_dead": False,
                    "is_sleeping": bool(self.routes("interact_block") and not self.chat
                                        and not self.routes("wake_up"))}
        if route == "get_block":
            return {"id": self.bed_block}
        if route == "get_events":
            if payload.get("limit") == 1:
                return {"latest_seq": 7}
            return {"events": [{"data": {"message": m}} for m in self.chat]}
        return {}

    def routes(self, name):
        return [payload for route, payload in self.calls if route == name]


def _state(bed=BED):
    custom = {"home_respawn": {"bed": list(bed)}} if bed else {}
    return SimpleNamespace(custom_data=custom)


@pytest.fixture
def world(monkeypatch):
    """Phantom counts per scan, and a bed walk that succeeds."""
    monkeypatch.setattr(storm_rest, "_ground_threat", lambda c: False)
    scans = {"phantoms": [3, 0]}
    walks = []

    def phantoms(_client, radius=32):
        values = scans["phantoms"]
        return values.pop(0) if len(values) > 1 else values[0]

    monkeypatch.setattr(storm_rest, "_scan_phantoms", phantoms)
    monkeypatch.setattr(storm_rest, "_walk_to_bed", lambda _c, bed: walks.append(bed) or True)
    return SimpleNamespace(scans=scans, walks=walks)


def _rest(client, state=None, now=1000.0):
    waits = []
    result = storm_rest.rest_from_phantoms(client, state or _state(), now=now, sleep=waits.append)
    return result, waits


def test_phantoms_send_the_bot_to_its_home_bed(world):
    client = _Client()
    result, waits = _rest(client)

    assert result == (True, "slept in the home bed with 3 phantom(s) about; 0 left", 3, 0)
    assert world.walks == [BED]
    assert client.routes("interact_block") == [{"x": 100, "y": 64, "z": 200, "expected_dimension": "minecraft:overworld",
                                               "expected_block": "minecraft:red_bed"}]
    # It stays down long enough for the 100-tick sleep, then leaves the bed.
    assert sum(waits) >= storm_rest.SLEEP_WAIT > 5.0
    assert client.routes("wake_up") == [{}]


@pytest.mark.parametrize("phrase,reason", [
    ("block.minecraft.bed.not_safe", "monsters nearby"),
    ("You may not rest now; there are monsters nearby", "monsters nearby"),
    ("You can sleep only at night or during thunderstorms", "no storm"),
    ("block.minecraft.bed.obstructed", "obstructed"),
])
def test_a_refused_bed_reports_why_and_stops_waiting(world, phrase, reason):
    client = _Client(chat=[phrase])
    result, waits = _rest(client)

    assert result == (False, f"bed at {BED} refused sleep ({reason})", 3, 3)
    assert waits == [1.0]
    assert client.routes("wake_up") == []


@pytest.mark.parametrize("change", [
    {"phantoms": 0},
    {"pos": (100 + storm_rest.BED_REACH + 1, 64, 200)},
    {"health": storm_rest.MIN_HEALTH - 0.5},
    {"dimension": "minecraft:the_nether"},
    {"bed": None},
])
def test_no_attempt_without_phantoms_a_near_bed_or_a_safe_margin(world, change):
    world.scans["phantoms"] = [change.pop("phantoms", 3)]
    bed = change.pop("bed", BED)
    client = _Client(**change)
    result, _ = _rest(client, _state(bed))

    assert result is None
    assert world.walks == [] and client.routes("interact_block") == []


def test_one_attempt_a_minute_whatever_the_outcome(world):
    client = _Client(chat=["block.minecraft.bed.not_safe"])
    assert _rest(client, now=1000.0)[0][0] is False
    world.scans["phantoms"] = [3]
    assert _rest(client, now=1000.0 + storm_rest.RETRY_SECONDS - 1)[0] is None
    assert _rest(client, now=1000.0 + storm_rest.RETRY_SECONDS)[0] is not None
    assert len(world.walks) == 2


def test_missing_bed_or_failed_walk_is_reported_not_slept(world, monkeypatch):
    gone = _Client(bed_block="minecraft:air")
    assert _rest(gone)[0] == (False, f"home bed at {BED} is missing", 3, 3)
    assert gone.routes("interact_block") == []

    world.scans["phantoms"] = [3]
    monkeypatch.setattr(storm_rest, "_walk_to_bed", lambda _c, _b: False)
    stuck = _Client()
    assert _rest(stuck)[0] == (False, f"could not reach the home bed at {BED}", 3, 3)
    assert stuck.routes("interact_block") == []


def test_phantoms_near_counts_only_phantoms(monkeypatch):
    import baritone_client.common.combat as combat

    monkeypatch.setattr(combat, "get_nearby_entities", lambda *_a, **_k: [
        {"type": "minecraft:phantom"}, {"type": "minecraft:zombie"}, {"type": "phantom"}])
    assert storm_rest.phantoms_near(object()) == 2

    def broken(*_a, **_k):
        raise RuntimeError("bridge down")

    monkeypatch.setattr(combat, "get_nearby_entities", broken)
    assert storm_rest.phantoms_near(object()) == 0


@pytest.mark.parametrize("entities,defends", [
    ([{"type": "minecraft:phantom", "position": {"x": 1, "y": 66, "z": 0}, "distance": 2.0}], False),
    ([{"type": "minecraft:zombie", "position": {"x": 3, "y": 64, "z": 0}, "distance": 3.0}], True),
])
def test_the_walk_defends_against_ground_mobs_but_not_phantoms(monkeypatch, entities, defends):
    import baritone_client.common.combat as combat
    import baritone_client.common.navigation as navigation

    client = _Client(pos=(0, 64, 0))
    defended = []
    monkeypatch.setattr(combat, "get_nearby_entities", lambda *_a, **_k: [dict(e) for e in entities])
    monkeypatch.setattr(combat, "defend_or_flee", lambda *_a, **_k: defended.append(True) or True)

    def goto(_client, x, y, z, **kwargs):
        assert kwargs["radius"] == 1
        assert (x, y, z) == BED
        return kwargs["on_defense"]()

    monkeypatch.setattr(navigation, "goto", goto)
    assert storm_rest._walk_to_bed(client, BED) is defends
    assert defended == ([True] if defends else [])


def test_self_defense_job_rests_before_fleeing(monkeypatch):
    scheduler = AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), _state())
    opportunity = LocalOpportunity(OpportunityKind.SELF_DEFENSE, 320, "phantoms")
    fled = []
    monkeypatch.setattr(safety_recovery, "defend_or_flee", lambda *_a, **_k: fled.append(1))

    monkeypatch.setattr(storm_rest, "rest_from_phantoms", lambda _c, _s: (True, "slept", 3, 0))
    result = scheduler.run_local_opportunity(opportunity)
    assert (result.success, result.detail, result.before, result.after) == (True, "slept", 3, 0)
    assert fled == []

    monkeypatch.setattr(storm_rest, "rest_from_phantoms", lambda _c, _s: None)
    observed = iter((SimpleNamespace(nearby_hostiles=1, health=20.0),
                     SimpleNamespace(nearby_hostiles=0, health=20.0)))
    monkeypatch.setattr(scheduler, "observe", lambda: next(observed))
    scheduler.run_local_opportunity(opportunity)
    assert fled

@pytest.mark.parametrize("storm,trigger", [(False, "night"), (True, "thunderstorm")])
def test_preventive_sleep_without_phantoms_and_persistent_age(world, monkeypatch, storm, trigger):
    client, state = _Client(), _state()
    world.scans["phantoms"] = [0]
    client.live.update(can_sleep_here=True, is_thundering=storm)
    events = []
    monkeypatch.setattr(storm_rest, "emit_diagnostic", lambda name, **kw: events.append((name, kw)))
    monkeypatch.setattr(storm_rest.time, "sleep", lambda _: None)
    assert storm_rest.sleep_due(client, state) == trigger
    assert storm_rest.run_sleep(client, state)[0]
    assert events[-1][0] == "sleep_outcome" and events[-1][1]["success"]
    assert state.custom_data["last_verified_sleep"] > 0
    delattr(client, storm_rest._LAST_ATTEMPT)
    assert not storm_rest.sleep_due(client, state)
    assert events[-1][1]["reason"] == "recent_sleep"
    state.custom_data["last_verified_sleep"] -= 601
    assert storm_rest.sleep_due(client, state) == trigger


def test_sleep_window_and_mining_hold_survive_refused_bed(world, monkeypatch):
    client, state = _Client(chat=["monsters nearby"]), _state()
    monkeypatch.setattr(storm_rest.time, "sleep", lambda _: None)
    world.scans["phantoms"] = [2]
    assert not storm_rest.sleep_due(client, state)
    client.live.update(can_sleep_here=False)
    assert not storm_rest.sleep_due(client, state)
    assert storm_rest.defer_mining(client, state)
    client.live.update(can_sleep_here=True)
    assert not storm_rest.run_sleep(client, state)[0]
    assert "last_verified_sleep" not in state.custom_data
    assert not storm_rest.sleep_due(client, state)
    assert storm_rest.defer_mining(client, state)
    world.scans["phantoms"] = [0]
    assert not storm_rest.defer_mining(client, state)


def test_preventive_rest_never_walks_from_underground_or_into_ground_threat(world, monkeypatch):
    client, state = _Client(pos=(100, 12, 200)), _state()
    client.live.update(can_sleep_here=True)
    assert not storm_rest.sleep_due(client, state)
    client.pos = BED
    monkeypatch.setattr(storm_rest, "_ground_threat", lambda _: True)
    assert not storm_rest.run_sleep(client, state)[0]
    assert not world.walks


def test_unreadable_departure_observations_hold_mining(monkeypatch):
    client, state = _Client(), _state()
    monkeypatch.setattr(storm_rest, "_scan_phantoms", lambda _: None)
    assert storm_rest.defer_mining(client, state)
    monkeypatch.setattr(storm_rest, "_live", lambda _: {})
    assert storm_rest.defer_mining(client, state)
