"""Exercise the scheduler through dispatch, then verify expedition postconditions."""

from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest

from baritone_client import nether_report, observability
from baritone_client.automator import adaptive_scheduler as scheduler
from baritone_client.automator import bow_kit, iron_stockpile as mine, nether_kit, spent_gear
from baritone_client.automator.phases import nether_prep
from baritone_client.common import nether, piglin_ward, resources, tunnel_miner
from tests.test_adaptive_scheduler import _post_food_planner, _signals
from tests.test_bow_kit import crafting, home
from tests.test_iron_stockpile import bot, gold, state, home as mining_home, crafted
from tests.test_piglin_ward import Bot, OVERWORLD, client_for
from tests.test_spent_gear import tool

Kind = scheduler.OpportunityKind


def test_ward_trip_survives_dispatch_with_low_iron(bot, gold, monkeypatch):
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    bot.ingots, bot.banked, bot.gold_ingots = 8, 12, 2
    st = state({mine.KEY: {"entrance": [16, 70, 0]}})
    worker = scheduler.AdaptiveScheduler(bot, None, st)
    monkeypatch.setattr(worker, "observe", lambda: _signals(inventory={"minecraft:bread": 40}))
    monkeypatch.setattr(scheduler.armor_upkeep, "select_armor_opportunity", lambda *_: None)
    monkeypatch.setattr(scheduler.home_works, "select", lambda *_: pytest.fail("optional work"))
    monkeypatch.setattr(tunnel_miner.TunnelMiner, "descend", lambda *_: None)
    monkeypatch.setattr(tunnel_miner.TunnelMiner, "retreat", lambda *_: True)
    goals = []

    def mine_gold(miner, goal, count):
        goals.append((miner.ores, goal, count()))
        bot.raw_gold = goal
        return "quota"

    monkeypatch.setattr(tunnel_miner.TunnelMiner, "mine", mine_gold)
    result = worker.next_step(_post_food_planner()).opportunity_result
    assert result.opportunity.kind is Kind.GOLD_TRIP
    assert result.success and (result.before, result.after) == (0, 3)
    (ores, goal, start), = goals
    assert tunnel_miner.GOLD_ORES <= ores and (goal, start) == (3, 0)
    assert "gold_next" in st.custom_data[mine.KEY] and "next_trip" not in st.custom_data[mine.KEY]


def test_ward_priority_still_checks_clocks_need_and_safety(bot, gold):
    bot.banked, bot.ingots = 0, 6
    st = state()
    assert mine.select_mining_job(bot, st, _signals(), 1000).kind is Kind.IRON_REFILL
    bot.ingots = 10
    assert mine.select_mining_job(bot, st, _signals(), 1000).kind is Kind.GOLD_TRIP
    ready = lambda *_: True
    assert not mine.run_mining_job(bot, st, Kind.GOLD_TRIP, lambda *_: False)[0]
    gold.gold = False
    assert not mine.run_mining_job(bot, st, Kind.GOLD_TRIP, ready)[0]
    gold.gold = True
    bot.health = 6
    assert not mine.run_mining_job(bot, st, Kind.GOLD_TRIP, ready)[0]


def test_a_ready_expedition_does_not_survey_home_projects(monkeypatch):
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    worker = scheduler.AdaptiveScheduler(None, None, state())
    monkeypatch.setattr(worker, "observe", lambda: _signals(inventory={"minecraft:bread": 40}))
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda *_: False)
    monkeypatch.setattr(scheduler.home_works, "select", lambda *_: pytest.fail("home survey"))
    monkeypatch.setattr(scheduler.house_upkeep, "select_house_upkeep_opportunity",
                        lambda *_: pytest.fail("house upkeep"))
    assert worker.next_step(_post_food_planner()).objective.phase.name == "NETHER_AND_BLAZE"


def test_no_portal_entry_after_unverified_swap(monkeypatch):
    handler = nether_prep.NetherAndBlazeHandler()
    monkeypatch.setattr(handler, "_current_dimension", lambda _: OVERWORLD)
    monkeypatch.setattr(nether_prep, "put_on_ward", lambda *_: False)
    monkeypatch.setattr(handler, "_persisted_portal_candidates", lambda *_: [(2, 64, 4)])
    monkeypatch.setattr(nether_prep, "enter_portal", lambda *a, **k: pytest.fail("unsafe departure"))
    assert not handler._enter_nether(None, None)


@pytest.mark.parametrize("failure,empty,expected", [(1, True, True), (1, False, False), (2, True, False)])
def test_only_reconcile_a_rejected_first_swap(failure, empty, expected):
    bot = Bot(dimension=OVERWORLD)
    bot.put(20, piglin_ward.WARD)
    calls = []
    menu = {"type": "CraftingMenu", "cursor_empty": empty, "sync_id": 7}

    def dispatch(route, payload):
        if route == "get_screen":
            return menu
        if route == "close_screen":
            menu.update(type="InventoryMenu", sync_id=0)
            bot.main[20], bot.main[24] = bot.main[24], bot.main[20]
        if route == "inventory_click":
            calls.append(payload["slot"])
            if len(calls) == failure:
                raise RuntimeError("Stale sync_id; no click dispatched")
        return bot.dispatch(route, payload)

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert piglin_ward.put_on_ward(client, provision=False) is expected
    if expected:
        assert calls == [20, 24, 5, 24]
        assert bot.worn["helmet"]["id"] == piglin_ward.WARD
    else:
        assert len(calls) == failure


@pytest.mark.parametrize("observed", [False, True])
def test_ward_uses_verified_manual_table_route(monkeypatch, observed):
    amounts = [0]
    monkeypatch.setattr(resources, "count_item", lambda *_: amounts[0])

    def manual(client, item, count):
        assert item == piglin_ward.WARD and count == 1
        amounts[0] = int(observed)
        return True

    monkeypatch.setattr(resources, "craft", manual)
    assert resources._craft_with_table(None, piglin_ward.WARD, 1) is observed


@pytest.mark.parametrize("piece", ["sword", "pickaxe"])
def test_lower_tier_backup_cannot_retire_last_expedition_tool(piece):
    worn = tool(0, "iron_" + piece, 248, 250)
    pack = [worn, tool(1, "stone_" + piece, 0, 131)]
    assert not spent_gear.spent_gear(pack)
    pack.append(tool(2, "diamond_" + piece, 0, 1561))
    assert spent_gear.spent_gear(pack) == {(worn["id"], 248)}


def test_expedition_quiver_uses_only_missing_batches(crafting, home):
    bot, log = crafting
    bot.add(bow_kit.ARROW, 20)
    assert bow_kit.run_bow_kit(bot, None, expedition=True)[0]
    assert bot.count(bow_kit.ARROW) == 32
    assert log.count(("craft", bow_kit.ARROW, 4)) == 2


def test_restock_replaces_worn_iron_even_with_a_copper_backup(crafting, monkeypatch):
    bot, _ = crafting
    bot.add("minecraft:iron_ingot", 5)
    bot.add("minecraft:iron_sword", 1, damage=248, max_damage=250)
    bot.add("minecraft:copper_sword", 1, damage=0, max_damage=190)
    bot.add("minecraft:stick", 4)
    monkeypatch.setattr(nether_kit, "count_item", lambda _, item: bot.count(item))
    made = []

    def craft(_, item, count):
        made.append(item)
        bot.add(item, count, damage=0, max_damage=250)
        return True

    monkeypatch.setattr(bow_kit, "_craft", craft)
    for _ in range(2):
        nether_kit._restock_tools(bot, None, (0, 64, 0))
    assert made == ["minecraft:iron_sword", "minecraft:iron_pickaxe"]


@pytest.mark.parametrize("pool,filled", [(False, False), (True, False), (True, True)])
def test_fill_requires_a_pool_and_observed_inventory(monkeypatch, pool, filled):
    water = "minecraft:water"
    cells = [dict(x=x, y=63, z=1, block=water) for x in range(3 if pool else 1)]
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda route, _:
        {"found": cells} if route == "find_blocks" else {"id": water, "state": {"level": 0}}))
    calls = []
    monkeypatch.setattr(nether_kit, "goto", lambda *a, **k: True)
    monkeypatch.setattr(nether_kit, "select_item", lambda *a, **k: True)
    monkeypatch.setattr(nether_kit, "use_water_bucket", lambda *a, **k: calls.append(a) or True)
    monkeypatch.setattr(nether_kit, "count_item", lambda _, item:
                        int(item == "minecraft:bucket" or (bool(calls) and filled)))
    assert nether_kit._fill_bucket(client) is filled
    assert len(calls) == int(pool)


def test_active_path_can_detour_and_change_levels(monkeypatch):
    monkeypatch.setattr(nether.time, "sleep", lambda _: None)
    monkeypatch.setattr("baritone_client.common.combat.survival_tick", lambda *_: False)
    monkeypatch.setattr("baritone_client.common.navigation.run_navigation_defense", lambda *_: False)
    positions = iter([(0, 80, 0), (1, 80, 0), (2, 80, 0), (3, 80, 0), (4, 80, 0), (0, 65, 0)])
    observed = []

    def dispatch(route, payload):
        if route == "get_state":
            observed.append(next(positions))
            return {"health": 20, "is_pathing": True, "block_position": dict(zip("xyz", observed[-1]))}
        return {}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert nether._travel_to(client, (0, 64, 0), radius=3)
    assert len(observed) == 6


def test_retained_history_distinguishes_attempts_hunts_and_scheduler_turns(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(observability.time, "time", lambda: 3600.0)
    observability.emit_event("scheduler_decision", selected="NETHER_AND_BLAZE", blaze_rods=1)
    observability.emit_event("scheduler_decision", held_phase="NETHER_AND_BLAZE", blaze_rods=1)
    observability.emit_event("nether_attempt", blaze_rods=1)
    observability.emit_event("nether_attempt", blaze_rods=1)
    monkeypatch.setattr(nether_prep, "hunt_blazes", lambda *a, **k: 4)
    assert not nether_prep.NetherAndBlazeHandler._hunt_blazes(None, None)
    events = nether_report.history(tmp_path / "telemetry", since=0)
    assert nether_report.daily_progress(events, timezone(timedelta(hours=-5))) == {
        "1969-12-31": dict(holds=1, selections=1, attempts=2, hunts=1, peak_rods=4)}
    old = [{"event": "scheduler_decision", "selected": "NETHER_AND_BLAZE", "unix_time": 0}]
    assert nether_report.daily_progress(old)["1970-01-01"]["attempts"] is None


def test_a_returning_bot_is_not_held_for_departure_supplies(monkeypatch):
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    worker = scheduler.AdaptiveScheduler(None, None, state())
    monkeypatch.setattr(worker, "observe", lambda: _signals(
        dimension="minecraft:the_nether", inventory={"minecraft:blaze_rod": 6}))
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda *_: pytest.fail("departure gate"))
    assert worker.next_step(_post_food_planner()).objective.phase.name == "NETHER_AND_BLAZE"


def test_scan_reached_frontier_before_backtracking(monkeypatch):
    current = [0, 64, 0]
    scans = []
    travel = []
    rods = [0]
    clock = iter(range(100, 180))
    monkeypatch.setattr(nether.time, "time", lambda: next(clock))
    monkeypatch.setattr(nether.time, "sleep", lambda _: None)
    monkeypatch.setattr(nether, "count_item", lambda *_: rods[0])
    monkeypatch.setattr(nether, "_shared_blaze_spawners", lambda *_: [])

    def arrive(client, target, **kwargs):
        travel.append(target)
        current[:] = target
        return True

    def camp(client, target, **kwargs):
        rods[0] = 6
        return True

    def dispatch(route, payload):
        if route == "get_state":
            return {"difficulty": "normal", "block_position": dict(zip("xyz", current))}
        if route == "find_blocks":
            scans.append(current[0])
            block = "minecraft:spawner" if current[0] else "minecraft:nether_bricks"
            return {"found": [dict(block=block, x=12, y=64, z=0)]}
        pytest.fail(route)

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(nether, "_travel_to", arrive)
    monkeypatch.setattr(nether, "_camp_blaze_spawner", camp)
    assert nether.hunt_blazes(client, 6, 60) == 6
    assert scans == [0, 12] and travel == [(12, 64, 0)]


def test_pick_preparation_can_unlock_a_ward_trip_below_stock_target(bot, gold, monkeypatch, mining_home, crafted):
    bot.ingots, bot.banked, bot.pick_id = 4, 8, "minecraft:stone_pickaxe"
    mining_home.planks = 8
    st = state()
    signals = _signals(inventory={"minecraft:bread": 44})
    prep = scheduler.mining_prep
    assert not prep.select_mining_prep(bot, st, signals, 1000, lambda *_: True)
    job = prep.select_mining_prep(bot, st, signals, 1000, lambda *_: True, ward_priority=True)
    assert job.ward_priority and job.kind is Kind.MINING_PREP

    monkeypatch.setattr(mine, "_near", lambda *_: True)
    assert prep.run_mining_prep(bot, st, ward_priority=job.ward_priority)[0]
    assert crafted == [(mine.IRON_PICKAXE, 1)] and bot.ingots == 7
    assert mine.select_mining_job(bot, st, signals, 1000).kind is Kind.GOLD_TRIP


def test_other_gold_does_not_displace_iron_before_a_blaze_hunt(monkeypatch):
    from baritone_client.common import inventory

    bot = Bot(dimension=OVERWORLD)
    client = client_for(bot)
    bot.put(26, "minecraft:golden_boots")
    monkeypatch.setattr(inventory, "withdraw_required_from_catalog", lambda *a, **kw: 0)
    assert piglin_ward.gold_wanted(client, None)
    assert not piglin_ward.put_on_ward(client)
    assert bot.clicks == []
    bot.put(24, piglin_ward.WARD)
    assert piglin_ward.put_on_ward(client)
    assert inventory.has_full_armor(client, minimum_material="iron")
    assert bot.worn["helmet"]["id"] == piglin_ward.WARD


def test_gold_cooldown_does_not_start_a_routine_refill(bot, gold, monkeypatch):
    monkeypatch.setenv("MC_FLEET_ROLE", "balanced")
    bot.ingots, bot.banked = 8, 12
    st = state({mine.KEY: {"gold_retry": 2000}})
    worker = scheduler.AdaptiveScheduler(bot, None, st)
    monkeypatch.setattr(worker, "observe", lambda: _signals(inventory={"minecraft:bread": 40}))
    monkeypatch.setattr(scheduler.time, "time", lambda: 1000)
    monkeypatch.setattr(scheduler.armor_upkeep, "select_armor_opportunity", lambda *_: None)
    monkeypatch.setattr(worker, "run_local_opportunity", lambda *_: pytest.fail("routine refill"))
    assert worker.next_step(_post_food_planner()).role_hold


def test_unavailable_travel_position_cannot_count_as_arrival(monkeypatch):
    calls = []
    monkeypatch.setattr("baritone_client.common.combat.survival_tick", lambda *_: False)
    monkeypatch.setattr("baritone_client.common.navigation.run_navigation_defense", lambda *_: False)

    def dispatch(route, _):
        calls.append(route)
        return {"health": 20}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert not nether._travel_to(client, (0, 64, 0), radius=4)
    assert calls[-1] == "cancel"


@pytest.mark.parametrize("distance,arrives", [(60, True), (60, False), (10, False)])
def test_shared_spawner_before_fortress_and_no_widening_from_portal(monkeypatch, distance, arrives):
    state = SimpleNamespace(get_locations=lambda key: {key: [dict(x=distance, y=64, z=0)]})
    calls = []
    pos = dict(x=0, y=64, z=0)
    rods = [0]
    clock = iter(range(100, 180))

    def dispatch(route, _):
        if route == "get_state":
            return {"difficulty": "normal", "block_position": pos}
        if route == "find_blocks":
            calls.append("scan")
            return {"found": [dict(block="minecraft:spawner", x=distance, y=65, z=1)]}
        pytest.fail(route)

    def travel(_, target, radius, timeout):
        assert target == (distance, 64, 0) and 0 < timeout <= 60
        calls.append("approach")
        if arrives:
            pos["x"] = distance
        return arrives

    def camp(_, target, **kw):
        if target == (12, 62, 1):
            calls.append("shared")
            return False
        rods[0] = 6
        return True

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(nether, "_travel_to", travel)
    monkeypatch.setattr(nether, "_shared_blaze_spawners", lambda *_: [(12, 62, 1)])
    monkeypatch.setattr(nether, "_publish_blaze_spawner", lambda *_: None)
    monkeypatch.setattr(nether, "_camp_blaze_spawner", camp)
    monkeypatch.setattr(nether, "count_item", lambda *_: rods[0])
    monkeypatch.setattr(nether.time, "time", lambda: next(clock))
    monkeypatch.setattr(nether.time, "sleep", lambda _: None)
    assert nether_prep.NetherAndBlazeHandler()._locate_fortress(client, state)
    reached = arrives or distance <= 20
    assert nether.hunt_blazes(client, 6, 60, state=state) == (6 if reached else 0)
    assert calls == ["shared"] + (["approach"] if distance > 20 else []) + (["scan"] if reached else [])
