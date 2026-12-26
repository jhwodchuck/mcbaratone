"""Offline coverage for adaptive blaze spawner approach selection."""

import json
from types import SimpleNamespace

import pytest

from baritone_client.common import blaze_spawners, combat, navigation, nether
from baritone_client.common.fortress_recovery import BlazeApproachRecovery
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired, TaskResult
from baritone_client.world_identity import WorldIdentity

FAILED = (18, 65, 3)
ALTERNATE = (5, 64, 8)
CENTER = (95, 64, 95)
SNAPSHOT = {
    "dimension": "minecraft:the_nether",
    "difficulty": "normal",
    "block_position": {"x": 0, "y": 64, "z": 0},
}


def _state(data=None, seed=18):
    return SimpleNamespace(
        bound_world_identity=WorldIdentity(seed=seed),
        custom_data={} if data is None else data,
        get_locations=lambda key: {key: [dict(zip("xyz", CENTER), dimension=SNAPSHOT["dimension"])]},
    )


def test_stalled_spawner_survives_reload_and_fresh_scan_ignores_it(monkeypatch):
    state = _state()
    shared = [FAILED]
    rods = 0
    events = []

    def dispatch(route, payload):
        if route == "get_state":
            return SNAPSHOT
        if route == "get_block":
            return {"id": "minecraft:spawner"}
        if route == "find_blocks":
            events.append("scan")
            assert payload["radius"] == 20
            return {"found": [
                dict(zip("xyz", FAILED), block="minecraft:spawner"),
                dict(zip("xyz", ALTERNATE), block="minecraft:spawner"),
                {"x": 6, "y": 64, "z": 8, "block": "minecraft:nether_bricks"},
            ]}
        pytest.fail(route)

    def travel(_, position, *, radius, timeout, require_nether, on_stall=None):
        assert require_nether and 0 < timeout <= 60
        events.append(position)
        if position == FAILED:
            on_stall()
        return position == ALTERNATE

    def hunt(*_, **__):
        nonlocal rods
        rods = 6
        return TaskResult.ok("loot acquired")

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(nether, "_shared_blaze_spawners", lambda *_: shared)
    monkeypatch.setattr(nether, "_publish_blaze_spawner", lambda *_: None)
    monkeypatch.setattr(nether, "_travel_to", travel)
    monkeypatch.setattr(nether, "count_item", lambda *_: rods)
    monkeypatch.setattr(blaze_spawners, "count_item", lambda *_: rods)
    monkeypatch.setattr(blaze_spawners, "has_full_armor", lambda *_, **__: True)
    monkeypatch.setattr(blaze_spawners, "hunt_mobs", hunt)
    monkeypatch.setattr(nether.time, "sleep", lambda _: None)
    monkeypatch.setattr(nether.time, "time", lambda: 2000)

    assert nether.hunt_blazes(client, 6, 60, state=state) == 0
    assert events == [FAILED, CENTER]
    assert not BlazeApproachRecovery(state, SNAPSHOT).cooling(FAILED)
    assert nether.hunt_blazes(client, 6, 60, state=state) == 6
    assert events == [FAILED, CENTER, FAILED, "scan", ALTERNATE]
    assert not BlazeApproachRecovery(state, SNAPSHOT).cooling(FAILED)

    # Reload a checkpoint with an active cooldown and prefer a viable shared sighting.
    recovery = BlazeApproachRecovery(state, SNAPSHOT)
    recovery.record_stall(FAILED)
    recovery.record_stall(FAILED)
    state = _state(json.loads(json.dumps(state.custom_data)))
    shared.append(ALTERNATE)
    rods = 0
    events.clear()
    assert nether.hunt_blazes(client, 6, 60, state=state) == 6
    assert events == [ALTERNATE]


def test_stall_history_respects_expiry_world_and_verified_approach(monkeypatch):
    now = 2000
    monkeypatch.setattr(nether.time, "time", lambda: now)
    state = _state()
    recovery = BlazeApproachRecovery(state, SNAPSHOT)
    recovery.record_stall(FAILED)
    recovery.record_stall(FAILED)
    assert recovery.cooling(FAILED)
    assert not BlazeApproachRecovery(_state(state.custom_data, seed=19), SNAPSHOT).cooling(FAILED)
    assert not BlazeApproachRecovery(state, dict(SNAPSHOT, world_seed=19)).cooling(FAILED)
    assert not BlazeApproachRecovery(state, dict(SNAPSHOT, dimension="minecraft:overworld")).cooling(FAILED)
    now += 601
    recovery = BlazeApproachRecovery(state, SNAPSHOT)
    assert not recovery.cooling(FAILED)
    recovery.record_stall(FAILED)
    assert not recovery.cooling(FAILED)
    recovery.verified_approach(FAILED)
    recovery.record_stall(FAILED)
    assert not recovery.cooling(FAILED)


@pytest.mark.parametrize("sample, defense, error, recorded", [
    (SNAPSHOT, False, None, True),
    ({}, False, None, False),
    (SNAPSHOT, True, None, False),
    (SNAPSHOT, False, PlayerDeathDetected, False),
    (SNAPSHOT, False, SurvivalRecoveryRequired, False),
])
def test_travel_records_observed_stall_but_preserves_survival(sample, defense, error, recorded, monkeypatch):
    cancellations = []
    stalls = []

    def dispatch(route, _):
        if route == "get_state":
            return sample
        if route == "cancel":
            cancellations.append(True)
        return {}

    def survival(*_):
        if error:
            raise error("interrupted")
        return False

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(combat, "survival_tick", survival)
    monkeypatch.setattr(navigation, "run_navigation_defense", lambda *_: defense)
    monkeypatch.setattr(nether, "try_lower_surface_egress", lambda *_, **__: None)
    monkeypatch.setattr(nether.time, "sleep", lambda _: None)
    if error:
        with pytest.raises(error):
            nether._travel_to(client, FAILED, radius=4, on_stall=lambda: stalls.append(True))
    else:
        assert not nether._travel_to(client, FAILED, radius=4, on_stall=lambda: stalls.append(True))
    assert bool(cancellations) is (not defense)
    assert bool(stalls) is recorded

@pytest.mark.parametrize("armor, block, hunts, had_prior_stall", [
    (False, "minecraft:spawner", 0, True),
    (True, "minecraft:void_air", 0, True),
    (True, "minecraft:air", 0, True),
    (True, "minecraft:spawner", 1, False),
])
def test_camp_only_clears_route_history_after_verified_approach(
    armor, block, hunts, had_prior_stall, monkeypatch,
):
    recovery = BlazeApproachRecovery(_state(), SNAPSHOT)
    recovery.record_stall(FAILED)
    combat_calls = []
    travel_calls = []

    def travel(*_, **__):
        travel_calls.append(True)
        return True

    def hunt(*_, **__):
        combat_calls.append(True)
        return TaskResult.fail("unsafe to continue combat")

    def dispatch(route, _):
        if route == "get_state":
            return SNAPSHOT
        if route == "get_block":
            return {"id": block}
        pytest.fail(route)

    monkeypatch.setattr(blaze_spawners, "has_full_armor", lambda *_, **__: armor)
    monkeypatch.setattr(blaze_spawners, "hunt_mobs", hunt)
    monkeypatch.setattr(blaze_spawners, "count_item", lambda *_: 0)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert not blaze_spawners.camp_blaze_spawner(
        client, FAILED, target_count=6, deadline=nether.time.time() + 20,
        travel_to=travel, recovery=recovery,
    )
    assert bool(travel_calls) is armor
    assert len(combat_calls) == hunts
    recovery.record_stall(FAILED)
    assert recovery.cooling(FAILED) is had_prior_stall

def test_travel_deadline_does_not_mark_recently_progressing_path_stalled(monkeypatch):
    elapsed = 0.0
    stalls = []
    calls = []

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    def dispatch(route, _):
        calls.append(route)
        if route == "get_state":
            return {"is_pathing": True, "position": {"x": min(10, int(elapsed)), "y": 64, "z": 0}}
        return {}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)
    monkeypatch.setattr(navigation, "run_navigation_defense", lambda *_: False)
    monkeypatch.setattr(nether.time, "time", lambda: elapsed)
    monkeypatch.setattr(nether.time, "sleep", sleep)
    assert not nether._travel_to(
        client, (100, 64, 0), radius=4, timeout=12,
        defense_check_interval=1, on_stall=lambda: stalls.append(True),
    )
    assert calls.count("get_state") == 12
    assert calls[-1] == "cancel"
    assert stalls == []


@pytest.mark.parametrize("reject_after_egress", [False, True])
@pytest.mark.parametrize("rejection", [{"status": "error"}, {"data": {"accepted": False}}])
def test_rejected_goto_does_not_mark_approach_stalled(reject_after_egress, rejection, monkeypatch):
    calls = []
    stalls = []

    def dispatch(route, _):
        calls.append(route)
        if route == "goto":
            return {} if reject_after_egress and calls.count("goto") == 1 else rejection
        if route == "get_state":
            return SNAPSHOT
        return {}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)
    monkeypatch.setattr(navigation, "run_navigation_defense", lambda *_: False)
    monkeypatch.setattr(nether, "try_lower_surface_egress", lambda *_, **__: (0, 63, 0))
    monkeypatch.setattr(nether.time, "sleep", lambda _: None)
    assert not nether._travel_to(client, FAILED, radius=4, on_stall=lambda: stalls.append(True))
    assert calls.count("goto") == (2 if reject_after_egress else 1)
    assert calls.count("get_state") == (4 if reject_after_egress else 0)
    assert stalls == []

@pytest.mark.parametrize("initial_result, expected_second", [
    ("unloaded", FAILED),
    ("read_error", FAILED),
    ("stale", ALTERNATE),
    ("stalled", ALTERNATE),
])
def test_fresh_local_sighting_only_retries_inconclusive_shared_attempt(
    initial_result, expected_second, monkeypatch,
):
    rods = 0
    travels = []
    reads = 0

    def dispatch(route, _):
        nonlocal reads
        if route == "get_state":
            return SNAPSHOT
        if route == "find_blocks":
            return {"found": [
                dict(zip("xyz", position), block="minecraft:spawner")
                for position in (FAILED, ALTERNATE)
            ]}
        if route == "get_block":
            reads += 1
            if reads == 1 and initial_result == "unloaded":
                return {"id": "minecraft:void_air"}
            if reads == 1 and initial_result == "read_error":
                raise RuntimeError("temporarily unavailable")
            if reads == 1 and initial_result == "stale":
                return {"id": "minecraft:air"}
            return {"id": "minecraft:spawner"}
        pytest.fail(route)

    def travel(_, position, *, radius, timeout, require_nether, on_stall):
        assert require_nether and 0 < timeout <= 60
        travels.append(position)
        if position == FAILED and initial_result == "stalled":
            on_stall()
            return False
        return True

    def hunt(*_, **__):
        nonlocal rods
        rods = 6
        return TaskResult.ok("loot acquired")

    state = _state()
    state.get_locations = lambda key: {key: []}
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(nether, "_shared_blaze_spawners", lambda *_: [FAILED])
    monkeypatch.setattr(nether, "_publish_blaze_spawner", lambda *_: None)
    monkeypatch.setattr(nether, "_travel_to", travel)
    monkeypatch.setattr(nether, "count_item", lambda *_: rods)
    monkeypatch.setattr(blaze_spawners, "count_item", lambda *_: rods)
    monkeypatch.setattr(blaze_spawners, "has_full_armor", lambda *_, **__: True)
    monkeypatch.setattr(blaze_spawners, "hunt_mobs", hunt)
    monkeypatch.setattr(nether.time, "time", lambda: 2000)
    assert nether.hunt_blazes(client, 6, 60, state=state) == 6
    assert travels == [FAILED, expected_second]


def test_stalled_frontier_uses_another_cell_after_reload_without_blacklisting_a_spawner(monkeypatch):
    state = _state()
    alternative = (47, 65, 3)
    calls = []

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: SNAPSHOT))

    def travel(client, target, *, radius, timeout, require_nether, on_stall):
        assert require_nether and 0 < timeout <= 45
        calls.append(target)
        if target == FAILED:
            on_stall()
            return False
        return True

    monkeypatch.setattr(nether, "_travel_to", travel)
    for _ in range(3):
        recovery = BlazeApproachRecovery(state, SNAPSHOT)
        nether._advance_blaze_frontier(
            client, [FAILED, (19, 65, 3), alternative], set(), [],
            current=(0, 64, 0), center=CENTER, frontier_index=0, recovery=recovery,
        )
        state = _state(json.loads(json.dumps(state.custom_data)))

    assert calls == [FAILED, FAILED, alternative]
    assert recovery.blocked_cell(FAILED)
    assert not recovery.cooling(FAILED)
    assert not recovery.blocked_cell((18, 70, 3))
    assert not BlazeApproachRecovery(_state(state.custom_data, seed=42), SNAPSHOT).blocked_cell(FAILED)


@pytest.mark.parametrize("case, attempts", [
    ("fortress", 2), ("spawner", 2), ("second_defense", 2),
    ("cancel_failed", 1), ("arrival_cancel_failed", 2), ("threat", 1), ("incomplete", 1), ("burning", 1),
    ("wrong_world", 1), ("path_active", 1), ("deadline", 1), ("death", 1),
])
def test_defended_hunt_retries_same_goal_once_only_when_safe(monkeypatch, case, attempts):
    now = [2000]
    goals, cancellations = [], []
    shared = [] if case == "fortress" else [FAILED, ALTERNATE]
    state = _state()
    state.get_locations = lambda key: {key: [dict(x=190, y=64, z=0, dimension="the_nether")]}
    rods = 0
    scoped = dict(SNAPSHOT, entity_uuid="fixture-player", world_seed=18, snapshot_tick=70,
                  navigation={"goal_id": 6})

    def dispatch(route, payload):
        if route == "goto":
            goals.append(payload.copy())
            assert len(goals) <= attempts
            return {**payload, "accepted": True, "applied": True,
                    "goal_id": 5 + len(goals), "applied_tick": 70 if len(goals) == 1 else 81}
        if route == "get_state":
            if len(goals) == 2:
                return dict(scoped, block_position=goals[-1], snapshot_tick=82,
                            navigation={"goal_id": 7})
            return scoped
        if route == "cancel":
            cancellations.append(len(goals))
            failed = case == "cancel_failed" or (case == "arrival_cancel_failed" and len(goals) == 2)
            return {"cancelled": not failed}
        if route == "get_combat_snapshot":
            if case == "deadline":
                now[0] += 60
            player = dict(scoped, snapshot_tick=81, health=20, food_level=20, is_dead=case == "death",
                          is_pathing=case == "path_active", path_calculating=False,
                          is_on_ground=True, on_fire=case == "burning", eyes_in_water=False)
            if case == "wrong_world":
                player["dimension"] = "minecraft:overworld"
            entities = [{"type": "minecraft:small_fireball", "distance": 3}] if case == "threat" else []
            return dict(player=player, entities=entities, skipped_count=int(case == "incomplete"),
                        count=len(entities), snapshot_version=1, tick=81, radius=16)
        if route == "get_block" and case == "spawner":
            return {"id": "minecraft:spawner"}
        if route == "find_blocks" and case == "fortress":
            nonlocal rods
            rods = 6
            now[0] += 60
            return {"found": []}
        pytest.fail(route)

    def hunt(*args, **kwargs):
        nonlocal rods
        rods = 6
        return TaskResult.ok("loot acquired")

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(nether.time, "time", lambda: now[0])
    monkeypatch.setattr(nether.time, "sleep", lambda _: None)
    monkeypatch.setattr(nether, "_shared_blaze_spawners", lambda *_: shared)
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)
    monkeypatch.setattr(navigation, "run_navigation_defense",
                        lambda *_: len(goals) == 1 or case == "second_defense")
    monkeypatch.setattr(blaze_spawners, "has_full_armor", lambda *a, **kw: True)
    monkeypatch.setattr(blaze_spawners, "hunt_mobs", hunt)
    for module in (nether, blaze_spawners):
        monkeypatch.setattr(module, "count_item", lambda *_: rods)
    if case == "death":
        with pytest.raises(PlayerDeathDetected):
            nether.hunt_blazes(client, 6, 60, state=state)
    else:
        assert nether.hunt_blazes(client, 6, 60, state=state) == (6 if case in ("fortress", "spawner") else 0)
    assert len(goals) == attempts and goals == [goals[0]] * attempts
    assert goals[0]["x"] == (190 if case == "fortress" else FAILED[0])
    if attempts == 2:
        assert cancellations == [1, 2]
    elif case == "wrong_world":
        assert cancellations == []
    else:
        assert cancellations == [1]
    assert not BlazeApproachRecovery(state, SNAPSHOT).targets


def _deadly_camp(recovery, monkeypatch):
    def hunt(*_, **__):
        raise PlayerDeathDetected("slain by Blaze")

    def dispatch(route, _):
        if route == "get_state":
            return SNAPSHOT
        if route == "get_block":
            return {"id": "minecraft:spawner"}
        pytest.fail(route)

    monkeypatch.setattr(blaze_spawners, "has_full_armor", lambda *_, **__: True)
    monkeypatch.setattr(blaze_spawners, "hunt_mobs", hunt)
    monkeypatch.setattr(blaze_spawners, "count_item", lambda *_: 0)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    with pytest.raises(PlayerDeathDetected):
        blaze_spawners.camp_blaze_spawner(
            client, FAILED, target_count=6, deadline=nether.time.time() + 20,
            travel_to=lambda *_, **__: True, recovery=recovery,
        )


def test_two_deaths_at_a_spawner_rest_it_across_reload(monkeypatch):
    """Live A1 2026-12-16: six deaths at one open spawner in 22 minutes, no rods."""
    state = _state()
    recovery = BlazeApproachRecovery(state, SNAPSHOT)
    _deadly_camp(recovery, monkeypatch)
    assert not recovery.deadly(FAILED)  # one death is not yet a pattern
    _deadly_camp(BlazeApproachRecovery(state, SNAPSHOT), monkeypatch)
    reloaded = BlazeApproachRecovery(_state(json.loads(json.dumps(state.custom_data))), SNAPSHOT)
    assert reloaded.deadly(FAILED) and not reloaded.deadly(ALTERNATE)


def test_spawner_death_rest_expires_and_is_per_world(monkeypatch):
    from baritone_client.common import fortress_recovery

    state = _state()
    now = {"t": 10_000.0}
    monkeypatch.setattr(fortress_recovery.time, "time", lambda: now["t"])
    recovery = BlazeApproachRecovery(state, SNAPSHOT)
    recovery.record_death(FAILED)
    recovery.record_death(FAILED)
    assert recovery.deadly(FAILED)
    assert not BlazeApproachRecovery(_state(state.custom_data, seed=19), SNAPSHOT).deadly(FAILED)
    now["t"] += fortress_recovery.DEATH_WINDOW + 1
    assert not BlazeApproachRecovery(state, SNAPSHOT).deadly(FAILED)


def test_hunt_skips_a_deadly_shared_spawner(monkeypatch):
    state = _state()
    recovery = BlazeApproachRecovery(state, SNAPSHOT)
    recovery.record_death(FAILED)
    recovery.record_death(FAILED)
    camped = []
    monkeypatch.setattr(nether, "_shared_blaze_spawners", lambda *_: [FAILED])
    monkeypatch.setattr(nether, "_camp_blaze_spawner", lambda _c, position, **_: camped.append(position))
    from baritone_client.common import nether_travel

    monkeypatch.setattr(nether_travel, "fortress_search_center", lambda *_: None)
    monkeypatch.setattr(nether, "scan_blaze_blocks", lambda *_: [])
    monkeypatch.setattr(nether, "count_item", lambda *_: 0)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda route, _: SNAPSHOT))
    nether.hunt_blazes(client, target_count=6, timeout=5, state=state)
    assert camped == []


@pytest.mark.parametrize("results, health, expected, walks", [
    ([False, True], 20.0, True, 2),           # defended once, then reached
    ([False, False, False], 20.0, False, 3),  # bounded
    ([False, True], 9.0, False, 1),           # too hurt to walk again
])
def test_portal_approach_survives_a_defence_cancel(monkeypatch, results, health, expected, walks):
    """Live A1 2026-12-16: one defence cancel ended each walk to the return portal."""
    queue = iter(results)
    calls = []
    monkeypatch.setattr(nether, "_leave_water_before_travelling", lambda *_: None)
    monkeypatch.setattr(nether, "_travel_to", lambda *_a, **_k: calls.append(1) or next(queue))
    from baritone_client.common import nether_safety

    monkeypatch.setattr(nether_safety.time, "sleep", lambda _s: None)
    client = SimpleNamespace(transport=SimpleNamespace(
        dispatch=lambda route, _p: dict(SNAPSHOT, health=health)))
    assert nether._approach_and_relocate(client, (-50, 82, -7)) is expected
    assert len(calls) == walks


def _camp_spies(monkeypatch, rods, hunt_ok=True):
    """Record hunts, surveys and activity marks around one camp."""
    from baritone_client.common import fortress_shelter, nether_activity

    hunts, surveys, marks = [], [], []

    def hunt(client, **kwargs):
        hunts.append(kwargs)
        rods[0] += 2
        return TaskResult.ok("loot acquired") if hunt_ok else TaskResult.fail("unsafe recovery")

    monkeypatch.setattr(blaze_spawners, "hunt_mobs", hunt)
    monkeypatch.setattr(blaze_spawners, "count_item", lambda *_: rods[0])
    monkeypatch.setattr(fortress_shelter, "survey_shelter",
                        lambda *args, **kwargs: surveys.append((args, kwargs)))
    monkeypatch.setattr(nether_activity, "mark", lambda activity, **kwargs: marks.append((activity, kwargs)))
    return hunts, surveys, marks


@pytest.mark.parametrize("hunt_ok, rods_after, expected, marks_seen", [
    (True, 6, True, ["camp_fight", "camp_done"]),
    (False, 6, False, ["camp_fight", "camp_left"]),
    (True, 2, False, ["camp_fight", "camp_return"]),
])
def test_camp_surveys_after_each_hunt_and_marks_its_activity(hunt_ok, rods_after, expected, marks_seen,
                                                             monkeypatch):
    spawner, approach = (0, 64, 40), (0, 64, 0)
    recovery = BlazeApproachRecovery(_state(), SNAPSHOT)
    rods = [rods_after - 2]
    hunts, surveys, marks = _camp_spies(monkeypatch, rods, hunt_ok)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: pytest.fail("no bridge call")))
    assert blaze_spawners._camp(client, spawner, target_count=6, deadline=nether.time.time() + 20,
                                travel_to=lambda *_a, **_k: False, approach=approach,
                                recovery=recovery) is expected
    anchor = blaze_spawners._retreat_anchor(spawner, approach)
    assert anchor == (0, 64, 16)
    assert surveys == [((client, recovery, spawner), {})]
    assert [activity for activity, _ in marks] == marks_seen
    assert all(kwargs == {"spawner": spawner} for _, kwargs in marks)
    assert hunts == [dict(
        mob_types=["blaze"], required_loot={"minecraft:blaze_rod": 8 - rods_after}, search_radius=20,
        timeout=hunts[0]["timeout"], heal_threshold=16.0, explore_when_empty=False, no_retreat=True,
        recover_after_combat=True, recovery_anchor=anchor,
    )]


def test_camp_passes_its_recovery_to_every_survey(monkeypatch):
    recovery = BlazeApproachRecovery(_state(), SNAPSHOT)
    rods = [4]
    hunts, surveys, marks = _camp_spies(monkeypatch, rods)
    monkeypatch.setattr(blaze_spawners, "has_full_armor", lambda *_, **__: True)

    def dispatch(route, _):
        if route == "get_state":
            return SNAPSHOT
        if route == "get_block":
            return {"id": "minecraft:spawner"}
        pytest.fail(route)

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert blaze_spawners.camp_blaze_spawner(
        client, FAILED, target_count=6, deadline=nether.time.time() + 20,
        travel_to=lambda *_a, **_k: True, recovery=recovery,
    )
    # Once from the approach, before walking in, and once after the hunt.
    assert surveys == [((client, recovery, FAILED), {})] * 2 and len(hunts) == 1
    assert [activity for activity, _ in marks] == ["spawner_approach", "camp_fight", "camp_done"]


def test_a_raising_survey_leaves_the_camp_result_unchanged(monkeypatch):
    from baritone_client.common import fortress_shelter

    def broken(*_args):
        raise RuntimeError("view unavailable")

    real = fortress_shelter.survey_shelter
    _camp_spies(monkeypatch, [4])
    monkeypatch.setattr(fortress_shelter, "survey_shelter", real)
    monkeypatch.setattr(fortress_shelter, "_survey", broken)
    recovery = BlazeApproachRecovery(_state(), SNAPSHOT)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: pytest.fail("no bridge call")))
    assert blaze_spawners._camp(client, (0, 64, 40), target_count=6, deadline=nether.time.time() + 20,
                                travel_to=lambda *_a, **_k: False, approach=(0, 64, 0), recovery=recovery)
