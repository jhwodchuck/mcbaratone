"""Exercise the home producers with a live expedition priority and a persisted base."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from baritone_client import observability, production_report
from baritone_client.automator import adaptive_scheduler as adaptive, gameplay_plan as plan, local_upkeep
from baritone_client.automator.local_opportunity import OpportunityKind as Kind
from baritone_client.automator.state_manager import Phase


@pytest.fixture
def home():
    state = SimpleNamespace(custom_data={
        "base_location": [10, 64, 20],
        "structures": {"starter_house": {"origin": [10, 64, 20]}},
        "animal_pen": {"origin": [16, 64, 24], "finished": True},
        "furnace_bank": {"origin": [10, 64, 30], "finished": True},
        "adaptive_scheduler": {"opportunities": {"furnace_bank": {"last_attempt": 70}}},
    })
    signals = adaptive.GameSignals(observed=True, entities_observed=True, food=20, health=20,
                                   dimension="minecraft:overworld", position=(12, 64, 20),
                                   free_pack_slots=3, inventory={"minecraft:bread": 42})
    return state, signals


def choose(state, signals):
    return local_upkeep.production_due(state, signals, 1000, lambda *_: True, None)


def test_due_pen_gets_a_turn_without_starting_a_new_build(home):
    state, signals = home
    assert choose(state, signals).kind is Kind.ANIMAL_PEN
    state.custom_data["animal_pen"]["finished"] = False
    assert choose(state, signals).kind is Kind.FURNACE_BANK
    state.custom_data["furnace_bank"]["finished"] = False
    assert choose(state, signals) is None
    state.custom_data["structures"]["animal_pen"] = {"origin": [16, 64, 24]}
    assert choose(state, signals).kind is Kind.ANIMAL_PEN


@pytest.mark.parametrize("change", [dict(world_time=15000), dict(position=(12, 4, 20)),
                                    dict(position=(150, 64, 20)), dict(inventory_observed=False),
                                    dict(nearby_hostiles=1), dict(dimension="minecraft:the_nether")])
def test_no_detour_from_danger_or_expedition(home, change):
    state, signals = home
    assert choose(state, replace(signals, **change)) is None


def test_predeparture_tends_loaded_bank_once_and_respects_retry(home, monkeypatch):
    state, signals = home
    state.custom_data["furnace_bank"]["furnaces"] = {"slot": {"count": 1}}
    for mod, name in [(local_upkeep.pack_upkeep, "select_pack_opportunity"),
                      (local_upkeep.armor_upkeep, "select_armor_opportunity")]:
        monkeypatch.setattr(mod, name, lambda *_: None)
    scheduler = adaptive.AdaptiveScheduler(SimpleNamespace(), None, state)
    phase = Phase.NETHER_AND_BLAZE
    def turn(spent):
        return plan.plan_turn(phase, signals, focused=True, optional_spent=spent, resupply=False,
                              food_check=lambda _: "", ward_check=lambda: "")
    def pick(p):
        return scheduler.select_local_opportunity(signals, [Phase.SPAWN_BOOTSTRAP], plan=p)
    job = pick(turn(False))
    assert job.kind is Kind.FURNACE_BANK
    plan.remember_action(scheduler._runtime(), turn(False), adaptive.OpportunityResult(job, False, "busy"), 1)
    assert scheduler._runtime()["optional_before_phase"] == phase.name
    assert pick(turn(True)) is None
    rearm = plan.TurnPlan(step="rearm", allowed=frozenset())
    assert pick(rearm).kind is Kind.FURNACE_BANK
    assert pick(rearm) is None  # the graph must rearm even if another job is due
    state.custom_data["furnace_bank"]["next_check"] = 9999999999
    assert pick(turn(False)).kind is Kind.ANIMAL_PEN


def test_history_keeps_proof_separate_from_repairs_and_attempts(monkeypatch, tmp_path):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    emit = observability.emit_event
    emit("pen_lead", family="pig", gap_m=8, recovery="wait")
    emit("pen_yield", action="lure", success=True, gate_closed=True, secured=1, family="pig")
    emit("pen_yield", action="breed", success=False, gate_closed=False, offspring=5)
    emit("pen_yield", action="breed", success=True, gate_closed=True, offspring=1)
    emit("pen_yield", action="cull", success=True, gate_closed=True, family="pig", meat_collected=2)
    emit("furnace_station", status="repaired", station=[1, 2, 3])
    emit("furnace_station", status="opened", collected=3)
    emit("production_yield", source="furnace_bank", items={"minecraft:cooked_porkchop": 3})
    rows = list(production_report.history(tmp_path / "telemetry", 0))
    assert rows[0]["gap_m"] == 8
    jobs = production_report.report(rows)["jobs"]
    assert jobs["animal_pen"]["animals_secured"] == 1
    assert jobs["animal_pen"]["output"] == {"offspring": 1, "minecraft:porkchop": 2}
    assert jobs["furnace_bank"]["station_checks"] == {"repaired": 1, "opened": 1}
    assert jobs["furnace_bank"]["output"] == {"minecraft:cooked_porkchop": 3}


def test_stalled_cleanup_yields_one_turn_only_with_space_and_no_armor_need(home, monkeypatch):
    state, signals = home
    state.custom_data["adaptive_scheduler"]["opportunities"]["pack_upkeep"] = {
        "target": "pack_space", "success": False}
    pack = adaptive.LocalOpportunity(Kind.PACK_UPKEEP, 189, "tidy", target_item="pack_space")
    armor = adaptive.LocalOpportunity(Kind.ARMOR_UPKEEP, 140, "armor")
    monkeypatch.setattr(local_upkeep.pack_upkeep, "select_pack_opportunity", lambda *_: pack)
    monkeypatch.setattr(local_upkeep.armor_upkeep, "select_armor_opportunity", lambda *_: None)
    def choose_departure(free):
        turn = plan.TurnPlan(Phase.NETHER_AND_BLAZE, "blaze_supply",
                             allowed=plan.providers("space", "protection"))
        return local_upkeep.departure_work(None, state, replace(signals, free_pack_slots=free),
                                            1000, lambda *_: True, None, turn)
    assert choose_departure(0) == pack
    assert choose_departure(2).kind is Kind.ANIMAL_PEN
    monkeypatch.setattr(local_upkeep.armor_upkeep, "select_armor_opportunity", lambda *_: armor)
    assert choose_departure(2) == armor


def test_crowded_rearm_offers_one_cleanup_then_returns_control(home):
    state, signals = home
    scheduler = adaptive.AdaptiveScheduler(SimpleNamespace(), None, state)
    turn = plan.TurnPlan(step="rearm", allowed=frozenset())

    def pick(s):
        return scheduler.select_local_opportunity(s, [Phase.SPAWN_BOOTSTRAP], plan=turn)

    assert pick(signals).target_item == "pack_space"
    assert pick(signals) is None
    assert pick(replace(signals, inventory_observed=False)) is None
    assert pick(replace(signals, position=(110, 60, 120))) is None
    assert pick(replace(signals, free_pack_slots=10)).kind is Kind.ANIMAL_PEN


def test_prove_return_before_cleanup_then_take_only_one_turn(home):
    state, signals = home
    signals = replace(signals, inventory={"minecraft:blaze_rod": 6, "minecraft:bread": 48})

    def turn(phase, spent=False):
        return plan.plan_turn(phase, signals, focused=True, optional_spent=spent, resupply=False,
                              food_check=lambda _: "", ward_check=lambda: "")

    assert turn(Phase.NETHER_AND_BLAZE).step == "verify_return"
    tidy = turn(Phase.WORLD_UNLOCK)
    assert tidy.step == "make_room"
    job = adaptive.AdaptiveScheduler(SimpleNamespace(), None, state).select_local_opportunity(
        signals, [Phase.SPAWN_BOOTSTRAP], plan=tidy)
    assert job.target_item == "pack_space"
    assert turn(Phase.WORLD_UNLOCK, True).step == "acquire_pearls"


def test_hunt_rearm_keeps_smelting_without_starting_an_animal_lure(home):
    state, signals = home
    state.custom_data["pearl_gear_resupply"] = True
    assert choose(state, signals).kind is Kind.FURNACE_BANK
    state.custom_data["pearl_gear_resupply"] = False
    assert choose(state, signals).kind is Kind.ANIMAL_PEN
