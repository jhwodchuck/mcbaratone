"""Follow-up to the Nether ward gate chain: deferral, hold age and gate loops."""

from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import gameplay_plan, mining_prep
from baritone_client.automator import iron_stockpile as mine
from baritone_client.automator.local_opportunity import LocalOpportunity, OpportunityKind as Kind
from baritone_client.automator.phases import nether_prep
from baritone_client.common import piglin_ward
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_piglin_ward import Bot, OVERWORLD, WARD, GOLD, client_for

HOME = "minecraft:overworld"


def _state():
    return SimpleNamespace(custom_data={}, checkpoint_dir=None)


def _rich_bot():
    """Five gold ingots and no helmet: the hold lifts, but nothing is worn."""
    bot = Bot(dimension=OVERWORLD)
    bot.put(5, GOLD, 5)
    return bot


# --- N3: a failed departure must not burn the objective ---------------------


def _handler(monkeypatch, state_bot):
    handler = nether_prep.NetherAndBlazeHandler()
    monkeypatch.setattr(handler, "_current_dimension", lambda _: OVERWORLD)
    monkeypatch.setattr(nether_prep, "put_on_ward", lambda *_a, **_k: False)
    monkeypatch.setattr(nether_prep, "enter_portal", lambda *a, **k: pytest.fail("unsafe departure"))
    return handler


def test_failed_departure_yields_a_pacing_hold_and_a_retry_window(monkeypatch):
    state, bot = _state(), _rich_bot()
    handler = _handler(monkeypatch, bot)
    events = []
    monkeypatch.setattr(nether_prep, "emit_diagnostic", lambda name, **f: events.append((name, f)))
    monkeypatch.setattr(nether_prep, "count_item", lambda c, item: 5 if item == GOLD else 0)
    with pytest.raises(PacingHoldRequired):
        handler._enter_nether(client_for(bot), state)
    assert state.custom_data[piglin_ward._RETRY_KEY] > 0
    (name, fields), = events
    assert name == "nether_departure_deferred"
    assert fields["gold_ingots"] == 5 and fields["gold_total"] == 5


def test_deferral_holds_the_nether_for_local_work_then_releases(monkeypatch):
    state, bot = _state(), _rich_bot()
    client = client_for(bot)
    assert piglin_ward.nether_ward_hold_reason(client, state, HOME) == ""
    piglin_ward.defer_departure(state, now=1000.0)
    monkeypatch.setattr(piglin_ward.time, "time", lambda: 1100.0)
    held = piglin_ward.nether_ward_hold_reason(client, state, HOME)
    assert "retrying the Nether departure" in held
    assert piglin_ward.ward_hold_age(state, now=1100.0) is not None
    # After the window the gate lifts and clears its own marker.
    monkeypatch.setattr(piglin_ward.time, "time", lambda: 1000.0 + piglin_ward._DEPARTURE_RETRY + 1)
    assert piglin_ward.nether_ward_hold_reason(client, state, HOME) == ""
    assert piglin_ward._RETRY_KEY not in state.custom_data
    # The failing stretch is still on the books: its age and budget survive.
    assert piglin_ward.ward_hold_age(state) is not None
    assert state.custom_data[piglin_ward._DEFERRALS_KEY] == 1


def test_a_worn_ward_ignores_a_stale_deferral_and_forgets_the_hold():
    state = _state()
    bot = Bot(dimension=OVERWORLD, helmet=WARD)
    piglin_ward.defer_departure(state)
    piglin_ward._track_hold(state)
    assert piglin_ward.nether_ward_hold_reason(client_for(bot), state, HOME) == ""
    assert state.custom_data == {}


def test_a_carried_helmet_releases_the_retry_window():
    state, bot = _state(), Bot(dimension=OVERWORLD)
    bot.put(4, WARD, 1)
    piglin_ward.defer_departure(state)
    assert piglin_ward.nether_ward_hold_reason(client_for(bot), state, HOME) == ""
    assert piglin_ward._RETRY_KEY not in state.custom_data


def test_deferrals_are_bounded_and_forgotten_once_departing():
    state = _state()
    assert not piglin_ward.deferrals_exhausted(state)
    for _ in range(piglin_ward.MAX_DEFERRALS):
        piglin_ward.defer_departure(state)
    assert piglin_ward.deferrals_exhausted(state)
    piglin_ward.note_departed(state)
    assert not piglin_ward.deferrals_exhausted(state) and state.custom_data == {}


def test_hold_age_starts_with_the_hold_and_is_kept_across_polls(monkeypatch):
    state, bot = _state(), Bot(dimension=OVERWORLD)  # no gold at all
    client = client_for(bot)
    monkeypatch.setattr(piglin_ward.time, "time", lambda: 500.0)
    assert piglin_ward.nether_ward_hold_reason(client, state, HOME)
    monkeypatch.setattr(piglin_ward.time, "time", lambda: 800.0)
    assert piglin_ward.nether_ward_hold_reason(client, state, HOME)
    assert piglin_ward.ward_hold_age(state, now=800.0) == 300.0
    assert piglin_ward.ward_hold_age(_state()) is None


def test_nether_is_never_held_and_the_ward_hold_leaves_no_age(monkeypatch):
    state = _state()
    assert piglin_ward.nether_ward_hold_reason(client_for(Bot(dimension="minecraft:the_nether")), state, "minecraft:the_nether") == ""
    assert piglin_ward.ward_hold_age(state) is None


def test_unreadable_inventory_still_waits_even_with_a_deferral(monkeypatch):
    state = _state()
    piglin_ward.defer_departure(state)
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda *_: None)
    assert "verified" in piglin_ward.nether_ward_hold_reason(object(), state, HOME)


def test_the_failure_is_charged_again_after_repeated_deferrals(monkeypatch):
    state, bot = _state(), _rich_bot()
    handler = _handler(monkeypatch, bot)
    events = []
    monkeypatch.setattr(nether_prep, "emit_diagnostic", lambda name, **f: events.append(f))
    monkeypatch.setattr(nether_prep, "count_item", lambda c, item: 5 if item == GOLD else 0)
    for _ in range(piglin_ward.MAX_DEFERRALS):
        with pytest.raises(PacingHoldRequired):
            handler._enter_nether(client_for(bot), state)
    assert handler._enter_nether(client_for(bot), state) is False  # charged: the objective can be abandoned
    assert [e["charged"] for e in events] == [False] * piglin_ward.MAX_DEFERRALS + [True]


def test_death_during_the_deferral_inventory_read_is_not_swallowed(monkeypatch):
    from baritone_client.common.tasks import PlayerDeathDetected

    handler = _handler(monkeypatch, None)

    def dead(*_a):
        raise PlayerDeathDetected("died")

    monkeypatch.setattr(nether_prep, "count_item", dead)
    with pytest.raises(PlayerDeathDetected):
        handler._enter_nether(None, _state())


def test_successful_departure_forgets_earlier_deferrals(monkeypatch):
    state = _state()
    piglin_ward.defer_departure(state)
    handler = nether_prep.NetherAndBlazeHandler()
    monkeypatch.setattr(handler, "_current_dimension", lambda _: OVERWORLD)
    monkeypatch.setattr(nether_prep, "put_on_ward", lambda *_a, **_k: True)
    monkeypatch.setattr(handler, "_persisted_portal_candidates", lambda *_: [])
    assert handler._enter_nether(None, state) is False  # no portal known, but the helmet is worn
    assert state.custom_data == {}


# --- N4: a failed optional upgrade keeps the helmet that is already worn -----


def test_failed_upgrade_still_reports_the_durable_worn_helmet(monkeypatch):
    bot = Bot(dimension=OVERWORLD, helmet=WARD, helmet_damage=77 - piglin_ward.WARD_FLOOR - 1)
    bot.put(3, WARD, 1, damage=0)  # a fresh spare invites the upgrade
    client = client_for(bot)
    from baritone_client.common import armor_swap

    def boom(*_a, **_k):
        raise RuntimeError("swap rejected")

    monkeypatch.setattr(armor_swap, "swap_armor_in", boom)
    assert piglin_ward.put_on_ward(client, _state()) is True


def test_failed_first_equip_still_fails(monkeypatch):
    bot = Bot(dimension=OVERWORLD)
    bot.put(3, WARD, 1, damage=0)
    from baritone_client.common import armor_swap

    monkeypatch.setattr(armor_swap, "swap_armor_in", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no")))
    assert piglin_ward.put_on_ward(client_for(bot), _state()) is False


# --- m4: a successful pack tidy is progress, not a stall --------------------


def _outcome(kind, before, after, success=True, item=""):
    return SimpleNamespace(opportunity=SimpleNamespace(kind=kind, target_item=item),
                           success=success, before=before, after=after)


def _stalls(runtime, kind):
    return runtime["expedition_actions"][kind.value]["stalls"]


def test_pack_tidy_that_frees_slots_is_not_a_stall():
    runtime = {}
    plan = gameplay_plan.TurnPlan(gameplay_plan.Phase.NETHER_AND_BLAZE, "make_room")
    for _ in range(3):  # three successful tidies, each shrinking the shortfall
        gameplay_plan.remember_action(runtime, plan, _outcome(Kind.PACK_UPKEEP, 4, 2, item="pack_space"), 1.0)
    assert _stalls(runtime, Kind.PACK_UPKEEP) == 0
    gameplay_plan.remember_action(runtime, plan, _outcome(Kind.PACK_UPKEEP, 4, 4, item="pack_space"), 1.0)
    assert _stalls(runtime, Kind.PACK_UPKEEP) == 1
    gameplay_plan.remember_action(runtime, plan, _outcome(Kind.PACK_UPKEEP, 2, 4, item="pack_space"), 1.0)
    assert _stalls(runtime, Kind.PACK_UPKEEP) == 2  # a growing shortfall is no progress
    gameplay_plan.remember_action(runtime, plan, _outcome(Kind.PACK_UPKEEP, 4, 2, success=False), 1.0)
    assert _stalls(runtime, Kind.PACK_UPKEEP) == 3


def test_gold_trip_progress_still_counts_gained_units():
    runtime = {}
    plan = gameplay_plan.TurnPlan(gameplay_plan.Phase.NETHER_AND_BLAZE, "gold")
    gameplay_plan.remember_action(runtime, plan, _outcome(Kind.GOLD_TRIP, 0, 3), 1.0)
    assert _stalls(runtime, Kind.GOLD_TRIP) == 0
    gameplay_plan.remember_action(runtime, plan, _outcome(Kind.GOLD_TRIP, 3, 3), 1.0)
    assert _stalls(runtime, Kind.GOLD_TRIP) == 1


# --- m5: mining prep must not wait for the pickaxe it makes -----------------


def test_prep_is_offered_when_the_pickaxe_is_the_missing_piece(monkeypatch):
    from baritone_client.automator import mining_gates

    calls = []

    def fake_stock(client, state, signals, *, require_pickaxe=True):
        calls.append(require_pickaxe)
        return (None, "missing_usable_pickaxe") if require_pickaxe else (40, "")

    monkeypatch.setattr(mining_gates, "departure_stock", fake_stock)
    monkeypatch.setattr(mining_prep, "_home", lambda _s: (0, 70, 0))
    monkeypatch.setattr(mine, "_gold_pickaxe_ready", lambda *_a, **_k: False)
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda *_: True)
    trace = SimpleNamespace(mining_blocker="missing_usable_pickaxe", mining_stock=None, mining_reasons={})
    signals = SimpleNamespace(safe_for_local_work=True)
    offer = mining_prep.select_mining_prep(None, _state(), signals, 0.0, lambda *_: True, trace)
    assert isinstance(offer, LocalOpportunity) and offer.kind is Kind.MINING_PREP
    assert calls == [False]


def test_prep_still_refused_when_iron_is_short(monkeypatch):
    from baritone_client.automator import mining_gates

    monkeypatch.setattr(mining_gates, "departure_stock",
                        lambda *_a, require_pickaxe=True, **_k: (2, "") if not require_pickaxe else (None, "missing_usable_pickaxe"))
    monkeypatch.setattr(mining_prep, "_home", lambda _s: (0, 70, 0))
    trace = SimpleNamespace(mining_blocker="missing_usable_pickaxe", mining_stock=None, mining_reasons={})
    assert mining_prep.select_mining_prep(None, _state(), SimpleNamespace(safe_for_local_work=True),
                                          0.0, lambda *_: True, trace) is None
    assert trace.mining_reasons["mining_prep"] == "iron_refill_needed"


# --- gold trips need less room than iron trips ------------------------------


from tests.test_iron_preparation import setup  # noqa: E402,F401  (fixture)


def _compaction(monkeypatch, setup, free_after):
    import sys

    def compact(_client, _anchor, required):
        setup.free = free_after
    monkeypatch.setitem(sys.modules, "baritone_client.automator.mining_compaction",
                        SimpleNamespace(compact_home_stacks=compact))


def test_seven_free_slots_admit_a_gold_trip_but_not_an_iron_trip(setup, monkeypatch):
    from baritone_client.automator import iron_preparation as prep

    setup.tool, setup.free = True, 7
    _compaction(monkeypatch, setup, 7)
    assert mine.GOLD_ROOM_WANTED <= 7 < mine.ROOM_WANTED
    assert prep.prepare_iron_inventory(object(), object(), mine.GOLD_ROOM_WANTED) == ""
    assert "inventory space" in prep.prepare_iron_inventory(object(), object())


def test_gold_room_still_demands_its_own_minimum(setup, monkeypatch):
    from baritone_client.automator import iron_preparation as prep

    setup.tool, setup.free = True, mine.GOLD_ROOM_WANTED - 1
    _compaction(monkeypatch, setup, setup.free)
    assert "inventory space" in prep.prepare_iron_inventory(object(), object(), mine.GOLD_ROOM_WANTED)


@pytest.mark.parametrize("kind,expected", [("gold", (mine.GOLD_ROOM_WANTED,)), ("iron", ())])
def test_supply_trip_passes_the_room_for_its_kind(monkeypatch, kind, expected):
    from baritone_client.automator import iron_preparation

    seen = []

    def stop(client, state, *room):
        seen.append(room)
        return "stop here"

    monkeypatch.setattr(iron_preparation, "prepare_iron_inventory", stop)
    monkeypatch.setattr("baritone_client.automator.armor_recovery._home", lambda _s: None)
    monkeypatch.setattr(mine, "_make_room", lambda *_: 0)
    monkeypatch.setattr(mine, "iron_stock", lambda *_: 40)
    monkeypatch.setattr(mine, "refill_target", lambda *_: 100, raising=False)
    monkeypatch.setattr("baritone_client.automator.mining_gates.refill_target", lambda *_: 100)
    monkeypatch.setattr(mine, "_gold_blocker", lambda *_a, **_k: "")
    ok, detail, *_ = mine._run_supply_trip(SimpleNamespace(), _state(), mine._TripObservation(kind=kind),
                                           now=1.0, stock=40)
    assert (ok, detail) == (False, "stop here")
    assert seen == [expected]


def test_expedition_propagates_the_pacing_hold_and_the_objective_keeps_its_attempts(monkeypatch):
    from baritone_client.automator import objective

    handler = nether_prep.NetherAndBlazeHandler()
    monkeypatch.setattr(handler, "_current_dimension", lambda _: OVERWORLD)
    monkeypatch.setattr(handler, "_ensure_nether_readiness", lambda *_: True)
    monkeypatch.setattr(handler, "_prepare_portal", lambda *_: True)
    monkeypatch.setattr(nether_prep, "put_on_ward", lambda *_a, **_k: False)
    monkeypatch.setattr(nether_prep, "count_item", lambda *_: 0)
    monkeypatch.setattr(nether_prep, "emit_diagnostic", lambda *_a, **_k: None)
    with pytest.raises(PacingHoldRequired):
        handler._run_expedition(client_for(Bot(dimension=OVERWORLD)), _state(), 6, return_after_hunt=True)
    # The controller turns that into mark_pacing_hold, which refunds the attempt.
    obj = objective.Objective(phase=nether_prep.Phase.NETHER_AND_BLAZE)
    planner = objective.ObjectivePlanner.__new__(objective.ObjectivePlanner)
    obj.attempts = 3
    for _ in range(5):
        obj.attempts += 1  # the controller charges an attempt per start
        assert planner.mark_pacing_hold(obj, "pacing_hold")
    assert obj.attempts == 3 and obj.status is objective.ObjStatus.BLOCKED


# --- telemetry survives into the retained history ---------------------------


def test_new_fields_are_retained_in_job_history():
    fields = observability._HISTORY_FIELDS
    assert "ward_hold_age_s" in fields["scheduler_decision"].split()
    assert {"gold_ingots", "gold_total", "charged"} <= set(fields["nether_departure_deferred"].split())


# --- repeated space refusals respect the gold trip's smaller room ----------


def test_space_refusals_let_a_gold_trip_run_at_seven_free_slots():
    from baritone_client.automator import work_retry

    gold = LocalOpportunity(Kind.GOLD_TRIP, 175, "gold")
    tidy = LocalOpportunity(Kind.PACK_UPKEEP, 189, "tidy", target_item="pack_space")
    signals = SimpleNamespace(free_pack_slots=7, safe_for_local_work=True)
    offers = [gold, tidy]
    work_retry.prioritize_recovery({"space_refusals": 3}, offers, signals)
    assert offers[0].score >= 193 and offers[1].score == 189  # the trip is boosted, not the tidy
    iron = LocalOpportunity(Kind.IRON_REFILL, 170, "iron")
    offers = [iron, tidy]
    work_retry.prioritize_recovery({"space_refusals": 3}, offers, signals)
    assert offers[0].score == 170 and offers[1].score >= 193  # iron still needs ten
