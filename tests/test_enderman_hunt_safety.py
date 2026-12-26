"""Safety regressions for the Enderman pearl hunt.

Bot07 died three times in one session (server log: "was shot by Skeleton"
every time) while running ``hunt_endermen``. The hunt provoked Endermen by
looking at them, never fought them, never checked health/food, and never
noticed it had died -- it kept logging pearl progress for twelve minutes
against a corpse. These tests lock in the repair.
"""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from baritone_client.common import enderman_hunt
from baritone_client.common.tasks import PlayerDeathDetected


class HuntTransport:
    """Minimal bridge stub for the Enderman hunt loop."""

    def __init__(self, *, endermen=None, difficulty="easy"):
        self.calls = []
        self.tick = 1000
        self.position = {"x": 0, "y": 40, "z": 0}
        self.difficulty = difficulty
        self.health = 20.0
        self.food = 20
        self.endermen = endermen if endermen is not None else []

    def dispatch(self, route, payload=None, **_kwargs):
        payload = payload or {}
        self.calls.append((route, dict(payload)))
        if route == "get_state":
            return {
                "dimension": "minecraft:overworld",
                "block_position": dict(self.position),
                "difficulty": self.difficulty,
                "health": self.health,
                "food_level": self.food,
                "is_raining": False,
                "is_on_ground": True,
                "world_time": self.tick,
                "is_thundering": False,
            }
        if route == "find_blocks":
            return {
                "found": [
                    {"x": 5, "y": 40, "z": 5, "block": "minecraft:stone"},
                ]
            }
        if route == "get_block":
            return {"id": "minecraft:cave_air"}
        if route == "get_entities":
            return {"entities": list(self.endermen)}
        if route == "goto":
            self.position = {
                "x": payload.get("x", 0),
                "y": payload.get("y", 40),
                "z": payload.get("z", 0),
            }
            return {"started": True}
        return {}

    def routes(self):
        return [route for route, _payload in self.calls]


@pytest.fixture
def frozen_clock(monkeypatch):
    clock = {"now": 0.0}

    def fake_time():
        clock["now"] += 1.0
        return clock["now"]

    monkeypatch.setattr(enderman_hunt.time, "time", fake_time)
    monkeypatch.setattr(enderman_hunt.time, "sleep", lambda _s: None)
    return clock


FULL_IRON_ARMOR = {
    "helmet": "minecraft:iron_helmet",
    "chestplate": "minecraft:iron_chestplate",
    "leggings": "minecraft:iron_leggings",
    "boots": "minecraft:iron_boots",
}


@pytest.fixture
def quiet_recovery(monkeypatch):
    """Neutralize the recovery helpers so each test drives one behaviour.

    Armor defaults to a full set: the hunt refuses to start without it, so
    every test not specifically about the armor gate would otherwise exit
    early and assert nothing.
    """
    monkeypatch.setattr(enderman_hunt, "defend_or_flee", lambda *_a, **_k: False)
    monkeypatch.setattr(enderman_hunt, "heal_if_needed", lambda *_a, **_k: False)
    monkeypatch.setattr(enderman_hunt, "eat_until_hunger", lambda *_a, **_k: True)
    monkeypatch.setattr(enderman_hunt, "ensure_alive", lambda *_a, **_k: False)
    monkeypatch.setattr(
        enderman_hunt, "get_equipped_armor", lambda _c: dict(FULL_IRON_ARMOR)
    )


    monkeypatch.setattr("baritone_client.common.inventory.get_inventory", lambda c: {"minecraft:stone": 32})
    monkeypatch.setattr(enderman_hunt.pearl_sites, "sites", lambda *_a, **_k: [(5, 40, 5)])
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "movement_guard", lambda c: nullcontext())
    def ready(c, state, goal):
        c.transport.tick = 16000
        return goal
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", ready)
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "covered", lambda *_: True)
    def scan(c, radius=60):
        targets = [dict(e, uuid="example", distance=4.0, type="minecraft:enderman", can_see_player=True)
                   for e in c.transport.endermen]
        return targets, targets

    monkeypatch.setattr(enderman_hunt.pearl_combat, "scan_targets", scan)

    def move(client, x, y, z, **kwargs):
        client.transport.position = dict(x=x, y=y, z=z)
        return True

    monkeypatch.setattr(enderman_hunt, "_supervised_goto", move)


def test_hunt_runs_hostile_defense_every_poll(
    monkeypatch, frozen_clock, quiet_recovery
):
    """Skeletons in the cave -- not Endermen -- are what actually killed Bot07."""
    transport = HuntTransport()
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 0)

    defended = []
    monkeypatch.setattr(
        enderman_hunt, "defend_or_flee", lambda *_a, **_k: defended.append(True) or False
    )

    enderman_hunt.hunt_endermen(client, target_count=12, timeout=20)

    assert defended, "hunt never ran hostile defense; cave skeletons go unanswered"


def test_a_dead_bot_stops_hunting(monkeypatch, frozen_clock, quiet_recovery):
    """The old loop logged pearl progress for 12 minutes against a corpse."""
    transport = HuntTransport()
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 0)

    def die(*_a, **_k):
        raise PlayerDeathDetected("died mid-hunt")

    monkeypatch.setattr(enderman_hunt, "defend_or_flee", die)

    fallback = []
    monkeypatch.setattr(
        enderman_hunt.pearl_combat, "engage", lambda *_a, **_k: fallback.append(True) or {}
    )

    with pytest.raises(PlayerDeathDetected):
        enderman_hunt.hunt_endermen(client, target_count=12, timeout=20)

    assert not fallback, "death was swallowed and the hunt restarted itself"


def test_provoked_endermen_are_actually_fought(
    monkeypatch, frozen_clock, quiet_recovery
):
    """Looking at an Enderman aggroes it; the old loop then just slept."""
    enderman = {"id": 42, "position": {"x": 3, "y": 40, "z": 3}}
    transport = HuntTransport(endermen=[enderman])
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 0)

    fought = []
    monkeypatch.setattr(
        enderman_hunt.pearl_combat,
        "engage",
        lambda _c, target, center, **_k: fought.append((target["id"], center)) or "confirmed_kill",
    )

    enderman_hunt.hunt_endermen(client, target_count=12, timeout=30)

    assert fought == [(42, (5, 40, 5))]  # actual gaze and attack tested in test_pearl_combat


def test_hunt_stops_below_the_regeneration_floor(
    monkeypatch, frozen_clock, quiet_recovery
):
    """Food under 18 means no natural regen, so the fight cannot be survived."""
    transport = HuntTransport()
    transport.food = 6
    transport.health = 10.0
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 0)
    monkeypatch.setattr(enderman_hunt, "eat_until_hunger", lambda *_a, **_k: False)

    engaged = []
    monkeypatch.setattr(
        enderman_hunt.pearl_combat, "engage", lambda *_a, **_k: engaged.append(True) or False
    )

    enderman_hunt.hunt_endermen(client, target_count=12, timeout=30)

    assert not engaged, "hunt kept provoking Endermen while unable to heal"


def test_barren_location_is_abandoned_instead_of_burning_the_timeout(
    monkeypatch, frozen_clock, quiet_recovery
):
    """Bot07 spent 12+ minutes at 0/12 pearls in a cave with no Endermen."""
    transport = HuntTransport(endermen=[])
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 0)

    timeout = 100000
    enderman_hunt.hunt_endermen(client, target_count=12, timeout=timeout)

    # The stub clock advances one second per call, so an unabandoned hunt runs
    # until it exhausts the timeout. Returning far short of it is the proof.
    assert frozen_clock["now"] < timeout / 10, (
        "hunt never abandoned a barren area; it burned its whole timeout at 0 pearls"
    )


def test_travel_legs_are_defended_not_raw_goto(
    monkeypatch, frozen_clock, quiet_recovery
):
    """Bot07's fatal 18 damage was taken *while walking* to a spawn pocket.

    The loop-top safety tick could not see it: a raw ``goto`` plus a fixed
    sleep left a 33-second undefended gap, and the next check found 2.0 health.
    Travel must go through the supervised navigator instead.
    """
    transport = HuntTransport()
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 0)

    supervised = []
    monkeypatch.setattr(
        enderman_hunt,
        "_supervised_goto",
        lambda _c, x, y, z, **_k: supervised.append((x, y, z)) or True,
    )

    enderman_hunt.hunt_endermen(client, target_count=12, timeout=30)

    assert supervised, "hunt travelled without the supervised navigator"
    raw_gotos = [r for r in transport.routes() if r == "goto"]
    assert not raw_gotos, (
        f"hunt still issues unsupervised raw goto ({len(raw_gotos)}); "
        "the travel leg would be undefended again"
    )


def test_peaceful_difficulty_bails_out_immediately(
    monkeypatch, frozen_clock, quiet_recovery
):
    """Endermen do not spawn on Peaceful; hunting is pure wasted runtime."""
    transport = HuntTransport(difficulty="peaceful")
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 3)

    assert enderman_hunt.hunt_endermen(client, target_count=12, timeout=30) == 3
    assert "goto" not in transport.routes()


def test_naked_bot_never_provokes_an_enderman(
    monkeypatch, frozen_clock, quiet_recovery
):
    """The fleet's 20 deaths all carried "only 0/4 armor pieces" telemetry.

    Provoking a 40-health mob with no armor is unsurvivable regardless of how
    good the combat loop is, so the hunt must refuse before it starts.
    """
    enderman = {"id": 7, "position": {"x": 2, "y": 40, "z": 2}}
    transport = HuntTransport(endermen=[enderman])
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 0)
    monkeypatch.setattr(enderman_hunt, "get_equipped_armor", lambda _c: {})

    engaged = []
    monkeypatch.setattr(
        enderman_hunt.pearl_combat,
        "engage",
        lambda *_a, **_k: engaged.append(True) or False,
    )

    enderman_hunt.hunt_endermen(client, target_count=12, timeout=30)

    assert not engaged, "an unarmored bot still provoked an Enderman"


def test_armored_bot_may_hunt(monkeypatch, frozen_clock, quiet_recovery):
    """The gate must not block a properly equipped bot, or nothing progresses."""
    enderman = {"id": 7, "position": {"x": 2, "y": 40, "z": 2}}
    transport = HuntTransport(endermen=[enderman])
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_a: 0)

    engaged = []
    monkeypatch.setattr(
        enderman_hunt.pearl_combat,
        "engage",
        lambda *_a, **_k: engaged.append(True) or True,
    )

    enderman_hunt.hunt_endermen(client, target_count=12, timeout=30)

    assert engaged, "a fully armored bot was blocked from hunting"


def test_hunt_records_only_observed_pearl_gain(monkeypatch, frozen_clock, quiet_recovery):
    transport = HuntTransport(endermen=[{"id": 12, "position": dict(x=3, y=40, z=3)}])
    client = SimpleNamespace(transport=transport)
    stock = [2]
    events = []
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: stock[0])
    monkeypatch.setattr("baritone_client.common.pearl_telemetry.emit_diagnostic",
                        lambda name, **kw: events.append((name, kw)))

    def gain(*args, **kwargs):
        stock[0] += 1
        return "gained"

    monkeypatch.setattr(enderman_hunt.pearl_combat, "engage", gain)
    assert enderman_hunt.hunt_endermen(client, target_count=3, timeout=60) == 3
    assert events[-1][1]["gained"] == events[-1][1]["confirmed_kills"] == 1
    assert events[-1][1]["reason"] == "target_met"


def test_stalls_recover_once_and_yield(monkeypatch, frozen_clock, quiet_recovery):
    from baritone_client.common import pearl_recovery

    client = SimpleNamespace(transport=HuntTransport())
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    recoveries = []
    monkeypatch.setattr(pearl_recovery, "recover", lambda c, **kw: recoveries.append(kw) or True)
    goals = []

    def fail(c, *goal, **kwargs):
        goals.append(goal)
        c._last_navigation_outcome = "stalled"
        return False

    monkeypatch.setattr(enderman_hunt, "_supervised_goto", fail)
    assert enderman_hunt.hunt_endermen(client, timeout=300) == 0
    assert recoveries == [{"stalled": True}]
    # The only available goal is retried once after recovery, then excluded.
    assert goals == [(5, 40, 5), (5, 40, 5)]


def test_barren_site_rotates_and_partial_build_is_retried(monkeypatch, frozen_clock, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport())
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": [3, 40, 3]}})
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    visits = []
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", lambda c, s, goal: visits.append(goal))
    for _ in range(4):
        enderman_hunt.hunt_endermen(client, state=state, timeout=60)
    assert visits == [(3, 40, 3)] * 3 + [(5, 40, 5)]


def test_daylight_never_provokes(monkeypatch, frozen_clock, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport(endermen=[{"id": 42, "position": dict(x=5,y=40,z=5)}]))
    read = enderman_hunt._live
    monkeypatch.setattr(enderman_hunt, "_live", lambda c: dict(read(c), world_time=6000))
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    monkeypatch.setattr(enderman_hunt.pearl_combat, "engage", lambda *_a, **_k: pytest.fail("daytime attack"))
    assert enderman_hunt.hunt_endermen(client, timeout=60) == 0


def test_unverified_recovery_does_not_issue_second_goal(monkeypatch, frozen_clock, quiet_recovery):
    from baritone_client.common import pearl_recovery

    client = SimpleNamespace(transport=HuntTransport())
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    goals = []
    monkeypatch.setattr(pearl_recovery, "recover", lambda c, **kw: None)

    def fail(c, *goal, **kwargs):
        goals.append(goal)
        c._last_navigation_outcome = "stalled"
        return False

    monkeypatch.setattr(enderman_hunt, "_supervised_goto", fail)
    assert enderman_hunt.hunt_endermen(client, timeout=300) == 0
    assert len(goals) == 1


def test_shortage_before_departure(monkeypatch, frozen_clock, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport())
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    monkeypatch.setattr("baritone_client.common.inventory.get_inventory", lambda c: {"minecraft:stone": 28})
    monkeypatch.setattr(enderman_hunt, "_supervised_goto", lambda *_a, **_k: pytest.fail("no materials"))
    assert enderman_hunt.hunt_endermen(client, timeout=300) == 0


def test_defense_intervention_cancels_travel(monkeypatch, frozen_clock, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport())
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    monkeypatch.setattr(enderman_hunt, "defend_or_flee", lambda c: True)
    monkeypatch.setattr(enderman_hunt, "_supervised_goto", lambda *_a, **_k: pytest.fail("unsafe navigation"))
    assert enderman_hunt.hunt_endermen(client, timeout=300) == 0


def test_pending_dig_does_not_start_another_trip(monkeypatch, frozen_clock, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport())
    client.transport._pearl_recovery_pending = True
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    monkeypatch.setattr(enderman_hunt, "_enderman_safety_tick", lambda *_: pytest.fail("pending dig"))
    assert enderman_hunt.hunt_endermen(client, timeout=300) == 0


def test_duplicate_partial_alternate_resurveys_without_returning(monkeypatch, frozen_clock, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport())
    stale = [31, 40, 2]
    data = {"pearl_shelter": {"center": stale, "complete": False},
            "pearl_scout": {"alternate": stale, "dry": 0, "deferred": 2}}
    state = SimpleNamespace(custom_data=data)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    visits = []
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", lambda c, s, goal: visits.append(goal))
    monkeypatch.setattr(enderman_hunt.pearl_sites, "sites", lambda *a, **k: [tuple(stale), (6, 40, 8)])
    enderman_hunt.hunt_endermen(client, state=state, timeout=60)
    assert visits == [(6, 40, 8)]
    assert "alternate" not in data["pearl_scout"]
    assert "pearl_shelter" not in data
    assert stale in data["pearl_scout"]["misses"]


def test_partial_build_progress_resets_failures_then_invalid_ground_retires(monkeypatch, frozen_clock, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport())
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": [3, 40, 3], "complete": False},
                                         "pearl_scout": {"deferred": 2}})
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 0)
    def build(c, s, goal):
        c._pearl_build_progress = 4
        c._pearl_build_stop = "placement_unverified"
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", build)
    with pytest.raises(enderman_hunt.PacingHoldRequired, match="shelter advanced"):
        enderman_hunt.hunt_endermen(client, state=state, timeout=60)
    assert state.custom_data["pearl_scout"]["deferred"] == 0
    assert state.custom_data["pearl_shelter"]["center"] == [3, 40, 3]
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare",
                        lambda c, s, goal: setattr(c, "_pearl_build_stop", "no_clear_site"))
    enderman_hunt.hunt_endermen(client, state=state, timeout=60)
    assert "pearl_shelter" not in state.custom_data


def test_only_distinct_completed_alternate_reused():
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": [3, 40, 3], "complete": True}})
    record = {"dry": 2, "alternate": [20, 40, 5], "alternate_complete": True}
    hunt = SimpleNamespace(record=lambda *a, **k: None)
    assert enderman_hunt._resume(state, record, (0, 40, 0), hunt) == (20, 40, 5)
    assert record["alternate"] == [3, 40, 3]
    assert record["dry"] == 0


def test_failed_rotation_recovers_previous_verified_roof():
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": [3, 40, 3], "complete": True}})
    record = {"dry": 2}
    hunt = SimpleNamespace(record=lambda *a, **k: None)
    assert enderman_hunt._resume(state, record, (0, 40, 0), hunt) is None
    assert enderman_hunt._resume(state, record, (0, 40, 0), hunt) == (3, 40, 3)
    assert "alternate" not in record
    assert state.custom_data["pearl_shelter"]["complete"]


@pytest.mark.parametrize("interruption,expected", [
    ("defense_abort", "arrived"), ("unknown", "unsafe"), ("survival_abort", "unsafe"),
    ("persistent", "unsafe"), ("unsafe", "unsafe"), ("aquatic", "unsafe"),
    ("unsettled", "unsafe"), ("pending", "unsafe"), ("no_armor", "unsafe"),
])
def test_only_resume_a_settled_defended_approach(monkeypatch, quiet_recovery, interruption, expected):
    client = SimpleNamespace(transport=HuntTransport())
    events, goals = [], []
    hunt = SimpleNamespace(record=lambda action, **fields: events.append(action))
    goal = (7, 40, 3)

    def travel(c, *point, **options):
        goals.append(point)
        assert not options["route_guard"]({"dimension": "minecraft:the_nether"})
        if len(goals) == 1 or interruption == "persistent":
            c._last_navigation_outcome = (interruption if interruption in ("unknown", "survival_abort")
                                          else "defense_abort")
            c._last_navigation_evidence = {"requested_outcome": "defense_abort"}
            c._last_defense_intervention = "aquatic" if interruption == "aquatic" else "melee"
            c.transport._pearl_recovery_pending = interruption == "pending"
            return False
        c.transport.position = dict(zip("xyz", point))
        return True

    monkeypatch.setattr(enderman_hunt, "_supervised_goto", travel)
    monkeypatch.setattr(enderman_hunt.defence_walks, "_settle", lambda *_: interruption != "unsettled")
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "_safe", lambda *_: interruption != "unsafe")
    if interruption == "no_armor":
        monkeypatch.setattr(enderman_hunt, "get_equipped_armor", lambda c: {})
    assert enderman_hunt._travel(client, goal, hunt, enderman_hunt.time.time() + 90) == expected
    attempts = {"defense_abort": 2, "persistent": 3}.get(interruption, 1)
    assert goals == [goal] * attempts
    assert events.count("resume_approach") == attempts - 1


@pytest.mark.parametrize("find_site", [True, False])
def test_empty_sector_does_not_end_the_hunt(monkeypatch, quiet_recovery, find_site):
    client = SimpleNamespace(transport=HuntTransport())
    events = []
    hunt = SimpleNamespace(record=lambda action, **fields: events.append(action))
    goal = (7, 40, 3)
    monkeypatch.setattr(enderman_hunt.pearl_sites, "sites",
                        lambda *a, **kw: [goal] if find_site and events else [])
    result = enderman_hunt._refuge(client, SimpleNamespace(custom_data={}), hunt,
                                   enderman_hunt.time.time() + 90)
    assert result == ((goal, "ready") if find_site else (None, "no_safe_site"))
    assert events.count("survey") == (2 if find_site else 3)


@pytest.mark.parametrize("outcome,safe,expected", [
    ("stalled", True, "nearby"), ("timeout", False, "stalled"),
    ("survival_abort", True, "unsafe"), ("route_guard_abort", True, "unsafe"),
])
def test_nearby_survey_only_on_grounded_safe_stall(monkeypatch, quiet_recovery, outcome, safe, expected):
    client = SimpleNamespace(transport=HuntTransport())
    hunt = SimpleNamespace(record=lambda *a, **kw: None)

    def stop(c, *args, **kwargs):
        c._last_navigation_outcome = outcome
        return False

    monkeypatch.setattr(enderman_hunt, "_supervised_goto", stop)
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "_here", lambda c: (0, 40, 0))
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "_safe", lambda *_: safe)
    assert enderman_hunt._travel(client, (1, 40, 1), hunt, enderman_hunt.time.time() + 90) == expected


@pytest.mark.parametrize("tick", [10500, 16000, 23999])
def test_delay_uncovered_scouting_without_charging_failure(monkeypatch, quiet_recovery, tick):
    client = SimpleNamespace(transport=HuntTransport())
    client.transport.tick = tick
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": [3, 40, 3], "complete": False}})
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 1)
    monkeypatch.setattr(enderman_hunt, "_travel", lambda *_: pytest.fail("exposed trip"))
    with pytest.raises(enderman_hunt.PacingHoldRequired):
        enderman_hunt.hunt_endermen(client, state=state)
    assert state.custom_data["pearl_shelter"]["center"] == [3, 40, 3]
    assert not state.custom_data["pearl_scout"].get("deferred")


def test_invalid_saved_roof_resurveys_in_same_hunt(monkeypatch, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport())
    old, new = (3, 40, 3), (13, 40, 10)
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": list(old), "complete": True}})
    hunt = SimpleNamespace(record=lambda *a, **k: None)
    visits = []

    def prepare(c, s, goal):
        visits.append(goal)
        if goal == old:
            c._pearl_build_stop = "no_clear_site"
            return None
        return goal

    def survey(c, anchor, visited, **kwargs):
        assert anchor == (0, 40, 0) and old in visited
        return [old, new]

    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", prepare)
    monkeypatch.setattr(enderman_hunt.pearl_sites, "sites", survey)
    assert enderman_hunt._refuge(client, state, hunt, enderman_hunt.time.time() + 90) == (new, "ready")
    assert visits == [old, new]


def test_verified_roof_can_be_revisited_at_night(monkeypatch, quiet_recovery):
    client = SimpleNamespace(transport=HuntTransport())
    client.transport.tick = 16000
    goal = (3, 40, 3)
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": list(goal), "complete": True}})
    hunt = SimpleNamespace(record=lambda *a, **k: None)
    assert enderman_hunt._refuge(client, state, hunt, enderman_hunt.time.time() + 90) == (goal, "ready")


def test_verified_construction_holds_are_bounded_and_record_final_counts(monkeypatch, quiet_recovery):
    from copy import deepcopy
    from baritone_client.common import pearl_telemetry

    client = SimpleNamespace(transport=HuntTransport())
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": [3, 40, 3], "complete": False}})
    ends = []
    monkeypatch.setattr(pearl_telemetry, "emit_diagnostic", lambda event, **kw:
                        ends.append(kw) if event == "pearl_hunt_end" else None)
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 1)

    def partial(c, s, goal):
        c._pearl_build_progress = 11
        c._pearl_build_stop = "placement_unverified"

    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", partial)
    for attempt in range(3):
        with pytest.raises(enderman_hunt.PacingHoldRequired):
            enderman_hunt.hunt_endermen(client, state=state)
        assert len(ends) == attempt + 1
        assert ends[-1]["reason"] == "construction_progress"
        assert ends[-1]["final"] == 1 and ends[-1]["gained"] == 0
        state = deepcopy(state)

    assert enderman_hunt.hunt_endermen(client, state=state) == 1
    assert ends[-1]["reason"] == "shelter_deferred"
    assert state.custom_data["pearl_scout"]["deferred"] == 0
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", lambda c, s, goal: goal)
    monkeypatch.setattr(enderman_hunt, "_watch", lambda *_, **__: "barren")
    assert enderman_hunt.hunt_endermen(client, state=state) == 1
    assert "build_holds" not in state.custom_data["pearl_scout"]


@pytest.mark.parametrize("changes", [0, False, True, None, -1, "11"])
def test_idle_or_invalid_build_evidence_consumes_normal_retry(monkeypatch, quiet_recovery, changes):
    client = SimpleNamespace(transport=HuntTransport(), _pearl_build_progress=4)
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": [3, 40, 3], "complete": False}})
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 1)

    def idle(c, s, goal):
        assert c._pearl_build_progress == 0
        c._pearl_build_progress = changes
        c._pearl_build_stop = "placement_unverified"

    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", idle)
    assert enderman_hunt.hunt_endermen(client, state=state) == 1
    assert state.custom_data["pearl_scout"]["deferred"] == 1
    assert "build_holds" not in state.custom_data["pearl_scout"]


@pytest.mark.parametrize("case", ["here", "away", "damaged", "complete"])
def test_local_only_resume_never_rescouts_or_walks_to_another_site(monkeypatch, quiet_recovery, case):
    client = SimpleNamespace(transport=HuntTransport())
    center = (1, 40, 0)
    state = SimpleNamespace(custom_data={"pearl_shelter": {"center": list(center), "complete": case == "complete"}})
    hunt = SimpleNamespace(record=lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(enderman_hunt, "_travel", lambda *a: pytest.fail("no departure"))
    monkeypatch.setattr(enderman_hunt.pearl_sites, "sites", lambda *a, **kw: pytest.fail("no survey"))
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "_here", lambda c: (20, 40, 0) if case == "away" else (0, 40, 0))

    def prepare(c, s, goal, *, fixed_site):
        assert fixed_site and goal == center
        calls.append(goal)
        if case == "damaged":
            c._pearl_build_stop = "no_clear_site"
            return None
        return center

    monkeypatch.setattr(enderman_hunt.pearl_shelter, "prepare", prepare)
    result, _ = enderman_hunt._refuge(client, state, hunt, enderman_hunt.time.time() + 60, local_only=True)
    assert result == (center if case == "here" else None)
    assert calls == ([center] if case in ("here", "damaged") else [])
