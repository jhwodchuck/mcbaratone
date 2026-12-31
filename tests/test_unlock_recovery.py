"""End preparation must recover between attempts without hiding durable progress."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from baritone_client.automator import adaptive_scheduler as scheduler, mining_gates
from baritone_client.automator import progress_control, unlock_recovery as recovery
from baritone_client.automator.local_opportunity import LocalOpportunity, OpportunityKind as Kind
from baritone_client.automator.state_manager import Phase
from tests.test_adaptive_scheduler import _post_food_planner, _signals, _state


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    state = _state({"base_location": [0, 64, 0]})
    planner = _post_food_planner()
    planner.restore([*planner.completed_phases(), Phase.NETHER_AND_BLAZE])
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *a, **k: {}))
    bot = scheduler.AdaptiveScheduler(client, None, state)
    w = SimpleNamespace(state=state, client=client, planner=planner, scheduler=bot,
                        executor=SimpleNamespace(interruption_reason=None),
                        obj=planner._by_phase[Phase.WORLD_UNLOCK], events=[], now=1000, jobs={})
    w.signals = _signals(free_pack_slots=12, inventory={"minecraft:bread": 48, "minecraft:blaze_rod": 6})
    monkeypatch.setattr(bot, "observe", lambda: w.signals)
    monkeypatch.setattr(bot, "run_local_opportunity", lambda j: scheduler.OpportunityResult(j, False, "blocked"))
    monkeypatch.setattr(recovery, "time", SimpleNamespace(time=lambda: w.now))
    monkeypatch.setattr(recovery, "emit_diagnostic", lambda event, **kw: w.events.append((event, kw)))
    monkeypatch.setattr(scheduler.storm_rest, "defer_mining", lambda *_: False)
    for mod, selector, job in [
        (scheduler.pack_upkeep, "select_pack_opportunity", Kind.PACK_UPKEEP),
        (scheduler.armor_upkeep, "select_armor_opportunity", Kind.ARMOR_UPKEEP),
        (scheduler.iron_stockpile, "select_mining_job", Kind.IRON_REFILL),
        (scheduler.gear_recycling, "select_gear_recycling", Kind.GEAR_RECYCLING),
    ]:
        monkeypatch.setattr(mod, selector, lambda *_, key=job: w.jobs.get(key))
    w.decide = lambda: bot.next_step(planner)
    return w


def fail(w, n=3):
    for _ in range(n):
        progress_control.baseline_objective_evidence(w, w.obj)
        progress_control.record_attempt_evidence(w, w.obj, False, False)


def test_handler_failure_paces_rearmed_objective_and_real_progress_clears_it(world):
    fail(world, 2)
    assert world.decide().objective is world.obj
    fail(world, 1)
    assert world.decide().role_hold
    assert world.events[-1][0] == "unlock_stall"
    assert world.events[-1][1]["delay_s"] == 30
    world.state.custom_data["stronghold_coords"] = [40, 40]
    progress_control.record_attempt_evidence(world, world.obj, False, False)
    assert world.decide().objective is world.obj
    assert world.events[-1] == ("unlock_stall_reset", {"reason": "progress", "repeats": 3})


def test_retries_bounded_even_after_restart(world):
    fail(world, 20)
    assert world.decide().role_hold
    assert world.events[-1][1]["delay_s"] == 300
    world.scheduler.state = _state(world.state.custom_data.copy())
    world.now += 299
    assert world.decide().role_hold
    world.now += 1
    assert world.decide().objective is world.obj


@pytest.mark.parametrize("dimension", ["minecraft:the_end", "minecraft:the_nether"])
def test_no_delay_outside_overworld(world, dimension):
    fail(world)
    world.signals = replace(world.signals, dimension=dimension)
    assert world.decide().objective is world.obj


def test_ascent_high_water_can_advance_but_stalled_climb_is_paced(world):
    world.state.custom_data["pearl_ascent_pending"] = True
    world.signals = replace(world.signals, position=(5, 12, 9))
    assert world.decide().objective is world.obj
    fail(world)
    assert world.decide().role_hold
    world.signals = replace(world.signals, position=(5, 17, 9))
    assert world.decide().objective is world.obj


@pytest.mark.parametrize("kind", [Kind.ARMOR_UPKEEP, Kind.IRON_REFILL, Kind.GEAR_RECYCLING])
def test_admit_repair_before_hunting_then_let_handler_recheck(world, kind):
    world.state.custom_data["pearl_gear_resupply"] = True
    world.jobs[kind] = LocalOpportunity(kind, 190, "repair")
    fail(world, 1)
    assert world.decide().opportunity_result.opportunity.kind is kind
    assert world.decide().objective is world.obj


def test_full_pack_forbids_trip_and_allows_tidy_during_backoff(world):
    world.state.custom_data["pearl_gear_resupply"] = True
    world.signals = replace(world.signals, free_pack_slots=0)
    world.jobs[Kind.ARMOR_UPKEEP] = LocalOpportunity(Kind.ARMOR_UPKEEP, 195, "kit")
    world.jobs[Kind.IRON_REFILL] = LocalOpportunity(Kind.IRON_REFILL, 220, "trip")
    world.jobs[Kind.PACK_UPKEEP] = LocalOpportunity(Kind.PACK_UPKEEP, 180, "tidy", target_item="pack_space")
    fail(world)
    assert world.decide().opportunity_result.opportunity.kind is Kind.PACK_UPKEEP
    world.jobs.clear()
    assert world.decide().role_hold


def test_no_trip_away_from_home_or_with_uncertain_controls(world):
    world.state.custom_data["pearl_gear_resupply"] = True
    world.jobs[Kind.IRON_REFILL] = LocalOpportunity(Kind.IRON_REFILL, 180, "trip")
    fail(world)
    world.client.transport._pearl_recovery_pending = True
    assert world.decide().role_hold
    world.client.transport._pearl_recovery_pending = False
    world.signals = replace(world.signals, position=(100, 65, 100))
    assert world.decide().role_hold


def test_armor_resupply_prioritizes_iron_over_gold_and_honors_cooldowns(world, monkeypatch):
    world.state.custom_data["pearl_gear_resupply"] = True
    monkeypatch.setattr(scheduler.iron_stockpile, "_gold_blocker", lambda *_a, **_k: "")
    assert mining_gates.refill_target(world.state) == 48
    reasons = {}
    offer = mining_gates.mining_offer(world.client, world.state, world.now, None, 32, reasons)
    assert offer.kind is Kind.IRON_REFILL and reasons["gold_trip"] == "armor_resupply"
    assert mining_gates.mining_offer(world.client, world.state, world.now, lambda *_: False, 32, {}) is None
    world.state.custom_data.pop("pearl_gear_resupply")
    assert mining_gates.mining_offer(world.client, world.state, world.now, None, 32, {}).kind is Kind.GOLD_TRIP


def _start_batch(world, monkeypatch, **changes):
    from baritone_client.automator import pearl_armor_kit as kit
    from baritone_client.common import crafting_stations, escape_kit
    from baritone_client.common.furnace_tending import FurnaceVisit
    from collections import Counter

    world.state.custom_data.update(pearl_gear_resupply=True,
                                   structures={"starter_house": {"furnace": [1, 64, 0]}})
    visit = FurnaceVisit(opened=True, slots_verified=True, input_item=kit.RAW, loaded=14,
                         fuelled=2, fuel_count=1, input_count=14)
    monkeypatch.setattr(kit, "time", SimpleNamespace(time=lambda: world.now))
    monkeypatch.setattr(escape_kit, "_home", lambda *a: True)
    monkeypatch.setattr(escape_kit, "_snapshot", lambda *a: Counter({kit.RAW: 14, "minecraft:coal": 2}))
    monkeypatch.setattr(crafting_stations, "run_station", lambda *a, **kw: replace(visit, **changes))
    kit._smelt(world.client, world.state, (0, 64, 0), 7)
    return kit


def test_funded_armor_iron_preempts_reserve_and_backoff_until_collection(world, monkeypatch):
    fail(world, 12)
    kit = _start_batch(world, monkeypatch)
    world.jobs[Kind.IRON_REFILL] = LocalOpportunity(Kind.IRON_REFILL, 200, "refill")
    world.now += 6
    assert world.decide().role_hold
    reasons = {}
    assert mining_gates.mining_offer(world.client, world.state, world.now, None, 0, reasons) is None
    assert reasons["iron_refill"] == "armor_iron_processing"
    assert kit.batch_due(world.state, world.now) == 1072
    world.now = 1072
    assert world.decide().objective is world.obj
    assert not world.signals.count(kit.IRON)
    world.now = 1133
    _start_batch(world, monkeypatch, loaded=0, fuelled=0)
    assert kit.batch_due(world.state, world.now) is None
    assert mining_gates.mining_offer(world.client, world.state, world.now, None, 0, {}).kind is Kind.IRON_REFILL


@pytest.mark.parametrize("changes", [
    {"slots_verified": False}, {"opened": False}, {"input_item": "minecraft:raw_gold"},
    {"fuelled": 0, "fuel_count": 0}, {"input_count": True}, {"input_count": 65},
    {"problem": "unverified"}, {"collected": {"minecraft:iron_ingot": 7}},
])
def test_no_wait_for_unconfirmed_or_already_satisfied_furnace(world, monkeypatch, changes):
    kit = _start_batch(world, monkeypatch, **changes)
    assert kit.batch_due(world.state, world.now) is None


def test_armor_batch_must_still_belong_to_the_same_home(world, monkeypatch):
    kit = _start_batch(world, monkeypatch)
    world.state.custom_data["structures"]["starter_house"]["furnace"][0] += 1
    assert kit.batch_due(world.state, world.now) is None


def test_unconfirmed_stub_does_not_start_wait(world):
    from baritone_client.automator import pearl_armor_kit as kit

    kit._remember_batch(world.state, (1, 64, 0), SimpleNamespace(loaded=14, slots_verified=True), 7)
    assert kit.BATCH not in world.state.custom_data


def test_furnace_blocks_dispatch_but_never_withholds_satisfied_kit(world, monkeypatch):
    kit = _start_batch(world, monkeypatch)
    monkeypatch.setattr(mining_gates, "departure_stock", lambda *a: (0, ""))
    monkeypatch.setattr(scheduler.iron_stockpile, "time", SimpleNamespace(time=lambda: world.now))
    run = scheduler.iron_stockpile.run_mining_job
    ok, detail, _, _ = run(world.client, world.state, Kind.IRON_REFILL, lambda *_: True)
    assert not ok and "armor_iron_processing" in detail
    world.state.custom_data.pop(kit.KEY)
    assert kit.batch_due(world.state, world.now) is None


def test_yard_audit_only_uses_idle_recovery_delay(world, monkeypatch):
    from baritone_client.automator import yard_light

    monkeypatch.setattr(yard_light, "due", lambda *a: True)
    world.state.custom_data["pearl_gear_resupply"] = True
    fail(world)
    world.jobs[Kind.IRON_REFILL] = LocalOpportunity(Kind.IRON_REFILL, 90, "repair")
    assert world.decide().opportunity_result.opportunity.kind is Kind.IRON_REFILL
    world.jobs.clear()
    assert world.decide().opportunity_result.opportunity.target_item == "yard_light"
    world.now += 301
    assert world.decide().objective is world.obj


@pytest.mark.parametrize("free", [3, 8, 9])
def test_home_armor_can_run_before_mining_reserve_is_restored(world, free):
    world.state.custom_data["pearl_gear_resupply"] = True
    world.signals = replace(world.signals, free_pack_slots=free)
    world.jobs[Kind.ARMOR_UPKEEP] = LocalOpportunity(Kind.ARMOR_UPKEEP, 190, "cover empty slots")
    world.jobs[Kind.IRON_REFILL] = LocalOpportunity(Kind.IRON_REFILL, 220, "iron")
    fail(world)
    assert world.decide().opportunity_result.opportunity.kind is Kind.ARMOR_UPKEEP


@pytest.mark.parametrize("free", [None, True, 0, 1, 2, 37])
def test_no_armor_work_during_recovery_without_working_room(world, free):
    world.state.custom_data["pearl_gear_resupply"] = True
    world.signals = replace(world.signals, free_pack_slots=free)
    world.jobs[Kind.ARMOR_UPKEEP] = LocalOpportunity(Kind.ARMOR_UPKEEP, 190, "repair")
    fail(world)
    assert world.decide().role_hold


@pytest.mark.parametrize("free,expected", [(8, Kind.PACK_UPKEEP), (10, Kind.IRON_REFILL)])
def test_recycling_failure_yields_to_restore_trip_then_remains_fallback(world, free, expected):
    world.state.custom_data["pearl_gear_resupply"] = True
    world.signals = replace(world.signals, free_pack_slots=free)
    runtime = recovery.scheduler_runtime(world.state)
    runtime["opportunities"] = {"gear_recycling": {"success": False}}
    runtime["expedition_actions"] = {expected.value: {"stalls": 5}}
    world.jobs[Kind.GEAR_RECYCLING] = LocalOpportunity(Kind.GEAR_RECYCLING, 165, "combine")
    world.jobs[expected] = LocalOpportunity(expected, 185, "resume", target_item="pack_space")
    fail(world)
    assert world.decide().opportunity_result.opportunity.kind is expected
    del world.jobs[expected]
    assert world.decide().opportunity_result.opportunity.kind is Kind.GEAR_RECYCLING


def test_compact_history_preserves_bounded_recovery_evidence(tmp_path, monkeypatch):
    import json
    from baritone_client import observability

    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    emit = observability.emit_event
    emit("pack_space", eligible=["minecraft:redstone", "private text", "minecraft:token"],
         attempted=[(1, 2, 3), [True, 0, 1]], full=[[2, 3, 4]] * 20, refused=["private text"])
    emit("pearl_armor", missing={"minecraft:iron_boots": 4, "private text": 0, "minecraft:secret": 1})
    emit("escape_kit", missing={"picks": 1, "planks": 4, "minecraft:stick": 2, "minecraft:dirt": False})
    pack, gear, kit = map(json.loads, (tmp_path / "telemetry/job_history.jsonl").read_text().splitlines())
    assert pack["eligible"] == ["minecraft:redstone"]
    assert pack["attempted"] == [[1, 2, 3]] and not pack["refused"] and len(pack["full"]) == 12
    assert gear["missing"] == {"minecraft:iron_boots": 4}
    assert kit["missing"] == {"picks": 1, "planks": 4, "minecraft:stick": 2}

def test_old_synthetic_height_is_replaced_once_even_across_reload(world):
    data = world.state.custom_data
    data["pearl_ascent_pending"] = True
    runtime = data.setdefault("adaptive_scheduler", {})
    runtime["ascent_high"] = 64
    world.signals = replace(world.signals, position=(5, 12, 9))
    fail(world, 9)
    assert world.decide().objective is world.obj
    assert "ascent_high" not in runtime
    assert runtime["observed_ascent_high"] == 12
    fail(world)
    world.scheduler.state = _state(data.copy())
    assert world.decide().role_hold
    world.signals = replace(world.signals, position=(5, 13, 9))
    assert world.decide().objective is world.obj


@pytest.mark.parametrize("meals,free,away,pending,repair,admit", [
    (24, 10, False, False, True, True),
    (23, 10, False, False, True, False),
    (24, 9, False, False, True, False),
    (24, 10, True, False, True, False),
    (24, 10, False, True, True, False),
    (24, 10, False, False, False, False),
])
def test_food_hold_limits_local_iron_to_safe_armor_recovery(
        world, meals, free, away, pending, repair, admit):
    world.state.custom_data["pearl_gear_resupply"] = repair
    world.client.transport._pearl_recovery_pending = pending
    signals = replace(world.signals, free_pack_slots=free, position=(100 if away else 0, 64, 0),
                      inventory={"minecraft:bread": meals, "minecraft:blaze_rod": 6})
    plan = recovery.gameplay_plan.TurnPlan(Phase.WORLD_UNLOCK, "meals", "food hold",
                                          recovery.gameplay_plan.providers("meals"))
    result = recovery.pace(world.state, signals, plan, world.client)
    assert result.hold == "food hold"
    assert (Kind.IRON_REFILL in result.allowed) is admit
    assert Kind.GOLD_TRIP not in result.allowed
    assert (Kind.GEAR_RECYCLING in result.allowed) == (repair and not away and not pending)
