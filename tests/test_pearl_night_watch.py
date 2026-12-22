"""A covered watch spans the hunting window, using one validated scan per poll."""
from types import SimpleNamespace

import pytest

from baritone_client.common import enderman_hunt as hunt
from tests.test_pearl_combat import CENTER, World, mob


@pytest.fixture
def watch(monkeypatch):
    client = World()
    client.entities = []
    w = SimpleNamespace(now=0, tick=12500, calls=0, events=[], covered=True, safety=True,
                        client=client, engaged=[], weather=False)
    recorder = SimpleNamespace(record=lambda action, **kw: w.events.append((action, kw)))
    read = client.dispatch

    def dispatch(route, params):
        assert route == "get_combat_snapshot" and params == {"radius": 60}
        w.calls += 1
        return read(route, params)

    def live(c):
        return dict(block_position=dict(zip("xyz", CENTER)), world_time=w.tick,
                    is_raining=w.weather, health=20)

    def sleep(seconds):
        w.now += seconds
        w.advance()

    def engage(c, target, center, **kw):
        w.engaged.append(target["id"])
        return "lost"

    w.advance = lambda: None
    w.run = lambda deadline=1200: hunt._watch(client, CENTER, recorder, 12, deadline)
    monkeypatch.setattr(client, "dispatch", dispatch)
    monkeypatch.setattr(hunt, "time", SimpleNamespace(time=lambda: w.now, sleep=sleep))
    monkeypatch.setattr(hunt, "_enderman_safety_tick", lambda c: w.safety)
    monkeypatch.setattr(hunt, "_live", live)
    monkeypatch.setattr(hunt, "count_item", lambda *_: client.pearls)
    monkeypatch.setattr(hunt.pearl_shelter, "covered", lambda *_: w.covered)
    w.resumes, w.resume = 0, False

    def resume(*_):
        w.resumes += 1
        w.safety = w.safety or w.resume
        return w.resume

    w.real_resume = hunt._resume_watch
    monkeypatch.setattr(hunt, "_resume_watch", resume)
    monkeypatch.setattr(hunt.pearl_combat, "engage", engage)
    return w


def test_new_opportunity_after_three_minutes_can_be_collected(watch):
    def advance():
        if watch.now == 350:
            watch.client.entities = [mob()]
        if watch.now == 351:
            watch.client.pearls = 12

    watch.advance = advance
    assert watch.run() == "target_met"
    assert watch.engaged == [11]
    assert watch.calls == 351


@pytest.mark.parametrize("event,expected", [("dawn", "dawn"), ("cover", "cover_lost"),
                                            ("safety", "safety_stop"), ("rain", "weather")])
def test_dawn_and_safety_still_end_the_watch(watch, event, expected):
    def advance():
        if watch.now == 220:
            watch.tick = 23500 if event == "dawn" else 18000
            watch.covered = event != "cover"
            watch.safety = event != "safety"
            watch.weather = event == "rain"

    watch.advance = advance
    assert watch.run() == expected
    assert watch.calls == 220


@pytest.mark.parametrize("deadline,expected", [(101, "timeout"), (5000, "barren")])
def test_world_clock_paused_watch_remains_bounded(watch, deadline, expected):
    assert watch.run(deadline) == expected
    assert watch.now == watch.calls == min(deadline, 550)


def test_minute_summary_counts_distinct_endermen_without_extra_reads(watch):
    hidden = dict(mob(eid=1, x=40), can_see_player=False)
    visible = mob(eid=2, x=45)
    in_reach = mob(eid=3)
    watch.client.entities = [hidden, visible, in_reach, mob(health=0), mob("minecraft:zombie", eid=4)]
    assert watch.run(61) == "timeout"
    reports = [fields["reason"] for action, fields in watch.events if action == "watch"]
    assert len(reports) == 2
    assert all("living=3 visible=1 eligible=2" in report for report in reports)
    assert watch.calls == 61 and set(watch.engaged) == {2, 3}


def test_partial_scan_never_reports_zero(watch):
    watch.client.extra = {"skipped_count": 1}
    assert watch.run() == "scan_unavailable"
    assert watch.calls == 1 and not watch.engaged
    reason = watch.events[-1][1]["reason"]
    assert "scan unavailable" in reason and "living=" not in reason


def test_defended_mob_does_not_cost_the_rest_of_the_night(watch):
    watch.resume = True

    def advance():
        if watch.now == 100:
            watch.safety = False
        if watch.now == 300:
            watch.tick = 23500

    watch.advance = advance
    assert watch.run() == "dawn"
    assert watch.resumes == 1 and watch.calls == 300


def test_repeated_attacks_still_end_the_watch(watch):
    watch.resume = True
    watch.advance = lambda: setattr(watch, "safety", False)
    assert watch.run() == "safety_stop"
    assert watch.resumes == hunt._MAX_WATCH_RESUMES


def test_report_separates_endermen_in_caves_below(watch):
    below = dict(mob(eid=1, x=10), can_see_player=False)
    below["position"] = dict(below["position"], y=CENTER[1] - 50)
    beside = dict(mob(eid=2, x=40), can_see_player=False)
    watch.client.entities = [below, beside]
    watch.run(2)
    report = next(kw["reason"] for action, kw in watch.events if action == "watch")
    assert "living=2 visible=0 eligible=0 level=1" in report


@pytest.fixture
def returning(watch, monkeypatch):
    w = watch
    w.at, w.settled, w.safe, w.pending, w.travel = (CENTER[0] + 5, *CENTER[1:]), True, True, False, "arrived"
    w.walks = 0

    def travel(*_):
        w.walks += 1
        if w.travel == "arrived":
            w.at = CENTER
        return w.travel

    monkeypatch.setattr(hunt.time, "monotonic", lambda: w.now, raising=False)
    monkeypatch.setattr(hunt, "_live", lambda c: dict(block_position=dict(zip("xyz", w.at))))
    monkeypatch.setattr(hunt, "_travel", travel)
    monkeypatch.setattr(hunt.defence_walks, "_settle", lambda *_: w.settled)
    monkeypatch.setattr(hunt.pearl_shelter, "_safe", lambda *_: w.safe)
    monkeypatch.setattr(hunt.pearl_recovery, "_pending", lambda *_: w.pending)
    w.again = lambda deadline=100: w.real_resume(
        w.client, CENTER, SimpleNamespace(record=lambda *a, **k: w.events.append((a[0], k))), deadline)
    return w


def test_walks_back_to_verified_cover(returning):
    assert returning.again() is True
    assert returning.walks == 1 and returning.events[-1][0] == "resume_watch"


@pytest.mark.parametrize("field,value,walks", [
    ("settled", False, 0), ("safe", False, 0), ("pending", True, 0), ("at", (900, 70, 0), 0),
    ("travel", "unsafe", 1), ("covered", False, 1), ("safety", False, 1)])
def test_any_doubt_ends_the_hunt_instead_of_resuming(returning, field, value, walks):
    setattr(returning, field, value)
    assert returning.again() is False
    assert returning.walks == walks and not returning.events


def test_no_resume_after_the_deadline(returning):
    assert returning.again(deadline=0) is False
    assert not returning.walks
