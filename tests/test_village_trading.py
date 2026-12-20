"""Simulated game client including merchant change returned on menu close."""
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.automator import village_trading as trading
from baritone_client.common import merchant_visit as merchant, pearl_market as market
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_pack_pressure import pack

HOME = (0, 70, 0)
DEST = (160, 71, 0)
GEM, PEARL, CARROT = market.GEM, market.PEARL, market.CARROT


def offer(item=GEM, cost=5, result=PEARL, *, uses=0, index=0, quantity=1):
    return dict(index=index, uses=uses, max_uses=12, xp=2, price_multiplier=.05, available=uses < 12, out_of_stock=uses >= 12,
                cost_a=dict(id=item, count=cost), cost_b=dict(id="minecraft:air", count=0),
                result=dict(id=result, count=quantity))


def menu(*offers, level=4, xp=150):
    return dict(type="MerchantMenu", sync_id=45, cursor_empty=True,
                merchant=dict(trader_level=level, trader_xp=xp), merchant_offers=list(offers))


def test_expert_buys_only_missing_pearls_and_prefers_them_to_more_emeralds():
    screen = menu(offer(market.FLESH, 32, GEM), offer(index=1))
    counts = Counter({GEM: 5, CARROT: 64, market.FLESH: 32})
    assert market.choose(screen, "cleric", counts, 2).purpose == "pearl"
    counts[PEARL] = 2
    assert market.choose(screen, "cleric", counts, 2) is None


@pytest.mark.parametrize("payment,price,role,keep", [
    (CARROT, 22, "farmer", 54), (market.BEET, 15, "farmer", 1),
    ("minecraft:stick", 32, "fletcher", 16), ("minecraft:potato", 26, "farmer", 16),
    ("minecraft:wheat", 20, "farmer", 24), (market.FLESH, 32, "cleric", 0)])
def test_income_preserves_reserves(payment, price, role, keep):
    screen = menu(offer(payment, price, GEM), level=1, xp=0)
    counts = Counter({payment: price + keep, "minecraft:bread": 32})
    assert market.choose(screen, role, counts, 10).purpose == "earn"
    counts[payment] -= 1
    assert not market.choose(screen, role, counts, 10)
    counts[payment] += 1
    counts["minecraft:bread"] = 0
    if payment != CARROT:
        assert not market.choose(screen, role, counts, 10)


@pytest.mark.parametrize("item", ["gold_ingot", "iron_ingot", "diamond", "iron_pickaxe", "blaze_rod"])
def test_protected_goods_never_sold(item):
    item = "minecraft:" + item
    assert not market.choose(menu(offer(item, 1, GEM)), "cleric", Counter({item: 64, CARROT: 64}), 12)


@pytest.mark.parametrize("level", [1, 2, 3])
def test_only_spend_on_useful_cleric_levels(level):
    item, price = market.LEVEL_GOODS[level]
    counts = Counter({GEM: 18, CARROT: 54})
    screen = menu(offer(GEM, price, item), level=level, xp=market.LEVEL_XP[level] - 1)
    assert market.choose(screen, "cleric", counts, 4).purpose == "level"
    assert not market.choose(screen, "cleric", counts, 4, spent=13-price)
    assert not market.choose(screen, "cleric", counts, 4, supplier_known=True)
    screen["merchant"]["trader_xp"] += 1
    assert not market.choose(screen, "cleric", counts, 4)


def test_sold_out_supplier_remembered_but_no_overpayment_or_unverified_offers():
    counts = Counter({GEM: 10, CARROT: 54})
    sold = menu(offer(uses=12))
    assert market.describe(sold, "cleric")["sells_pearls"]
    two = offer()
    two["cost_b"] = dict(id="minecraft:gold_ingot", count=1)
    for invalid in (sold, menu(offer(cost=6)), menu(two), menu(offer(), level=3)):
        assert not market.choose(invalid, "cleric", counts, 9)
    for change in (dict(available=False), dict(uses=True), dict(index=1)):
        with pytest.raises(ValueError):
            market.choose(menu(dict(offer(), **change)), "cleric", counts, 9)


def pos(point):
    return dict(zip("xyz", point))


def location(point):
    return dict(pos(point), dimension=trading.OVERWORLD)


def villager():
    return dict(type=merchant.VILLAGER, id=21, uuid="adult", level=4, is_baby=False,
                profession="minecraft:cleric", position=pos(DEST), is_living=True,
                can_see_player=True, distance=1, velocity=pos((0, 0, 0)))


class Bridge:
    def __init__(self):
        self.loc = HOME
        self.trades = 0
        self.opened = False
        self.screen = menu(offer())
        self.counts = Counter({GEM: 12, CARROT: 54})
        self.refund = Counter()
        self.before = []
        self.entity = villager()
        self.calls = []
        self.fault = ""
        self.tick = 1000

    def dispatch(self, route, p, **kwargs):
        self.calls.append(route)
        if route == "get_version":
            return {"capabilities": {"guarded_trade_v1": self.fault != "old_bridge"}}
        if route == "get_state":
            return dict(block_position=pos(self.loc), position=pos(self.loc), health=20, food_level=20,
                        is_on_ground=True, is_dead=False, is_pathing=False, path_calculating=False,
                        is_using_item=False, has_gui=self.opened, game_mode="survival", eyes_in_water=False,
                        on_fire=False, dimension=trading.OVERWORLD, is_raining=False, is_thundering=False,
                        world_time=self.tick)
        if route == "get_inventory":
            raw = dict(pack(16), selected_slot=0)
            if self.opened and self.fault == "hotbar":
                raw["selected_slot"] = 10
            for index, (item, count) in enumerate(self.counts.items(), 9):
                if count:
                    raw["inventory"][index].update(id=item, count=count, plain_for_feed=self.fault != "custom")
            return raw
        if route in ("get_entities", "get_combat_snapshot"):
            return dict(radius=p["radius"], entities=[self.entity], tick=12, skipped_count=0, count=1,
                        snapshot_version=1, player=self.dispatch("get_state", {}))
        if route == "get_screen":
            return deepcopy(self.screen) if self.opened else dict(sync_id=0, cursor_empty=True)
        if route == "entity_interact":
            assert p["entity_id"] == self.entity["id"]
            self.opened = True
            return dict(accepted=True)
        if route == "close_screen":
            self.opened = False
            level = self.entity["level"]
            if self.screen["merchant"]["trader_xp"] >= market.LEVEL_XP.get(level, 10000):
                self.entity["level"] += 1
            self.counts.update(self.refund)
            self.refund.clear()
            return {}
        if route == "select_trade":
            row = self.screen["merchant_offers"][0]
            payment = row["cost_a"]["id"]
            result = row["result"]["id"]
            assert self.opened and self.before[-1]["pending"]["payment"] == payment
            assert p == dict(sync_id=45, index=0, count=0,
                             expected_offer=dict(row, price_multiplier=0.05000000074505806))
            slots = [dict(slot=j, id="minecraft:air", count=0) for j in range(39)]
            slots[0].update(id=payment, count=self.counts[payment], plain_for_feed=True)
            slots[2].update(**row["result"], plain_for_feed=True)
            self.screen["slots"] = slots
            selected = deepcopy(row)
            if self.fault == "changed":
                row["cost_a"]["count"] += 1
            if self.fault == "occupied":
                slots[30].update(id="minecraft:diamond", count=1)
            return dict(sync_id=45, requested_count=0, completed_count=0, selected_index=0, acquired_results=[],
                        selected_offer=selected, uses_before=row["uses"], uses_after=row["uses"],
                        inputs_autofilled=True, selection_packet_sent=True)
        if route == "inventory_click":
            assert p == dict(sync_id=45, slot=2, type="SWAP", button=0)
            row = self.screen["merchant_offers"][0]
            payment, result = row["cost_a"]["id"], row["result"]["id"]
            slots = self.screen["slots"]
            before = dict(menu_type="MerchantMenu", sync_id=45, slots=deepcopy(slots), cursor=deepcopy(slots[1]))
            self.trades += 1
            self.refund[payment] = self.counts[payment] - row["cost_a"]["count"]
            self.counts[payment] = 0
            slots[0]["count"] = self.refund[payment]
            slots[30].update(**row["result"], plain_for_feed=True)
            if self.fault != "missing":
                self.counts[result] += row["result"]["count"]
            self.screen["merchant"]["trader_xp"] += row["xp"]
            if self.fault == "timeout":
                raise TimeoutError("lost_reply")
            if self.fault != "uses":
                row["uses"] += 1
            return dict(slot=2, clicked=True, postcondition_verified=True, action_status="observed_complete",
                        before=before, after=dict(before, slots=deepcopy(slots)))
        raise AssertionError(route)


@pytest.fixture
def run(monkeypatch):
    bridge = Bridge()
    client = SimpleNamespace(transport=bridge)
    data = dict(base_location=list(HOME), pearl_scout=dict(empty_watches=1))
    events = []

    def checkpoint(counts):
        bridge.before.append(deepcopy(data[trading.KEY]))
        return "ok"

    def walk(client, x, z, **args):
        if bridge.fault == "return" and x < bridge.loc[0]:
            return False
        point = (float(x), 70., float(z))
        live = dict(bridge.dispatch("get_state", {}), block_position=pos(point))
        if not args["route_guard"](live):
            return False
        bridge.loc = (x, 70, z)
        return True

    state = SimpleNamespace(custom_data=data, save_checkpoint=checkpoint,
                            get_locations=lambda k: {k: [location(DEST)]})
    monkeypatch.setattr(trading, "_world", lambda *_: "world")
    monkeypatch.setattr(trading.pearl_shelter, "_safe", lambda *_: True)
    monkeypatch.setattr(trading.pearl_shelter, "movement_guard", lambda _: nullcontext())
    monkeypatch.setattr(trading.inventory, "equip_best_weapon", lambda _: True)
    monkeypatch.setattr(trading.pearl_armor_kit, "gaps", lambda _: {})
    monkeypatch.setattr(trading.navigation, "goto_xz", walk)
    monkeypatch.setattr(trading.pearl_supplies, "_sources", lambda *_: [])
    for module in (merchant, trading):
        monkeypatch.setattr(module, "emit_diagnostic", lambda event, **kw: events.append(dict(event=event, **kw)))
    return client, state, bridge, events


def test_round_trip_requires_verified_change_and_observed_pearl_receipts(run):
    client, state, bridge, events = run
    assert trading.attempt(client, state, 2)
    assert bridge.loc == HOME and not bridge.opened
    assert bridge.trades == bridge.counts[PEARL] == 2 and bridge.counts[GEM] == 2
    book = state.custom_data[trading.KEY]
    assert book["short_verified"] and "pending" not in book and "trip" not in book
    assert book["merchants"]["adult"]["sells_pearls"]
    assert events[-1]["returned"] and events[-1]["pearls"] == 2 and events[-1]["emeralds"] == -10
    assert sum(e["event"] == "villager_trade" for e in events) == 2
    assert not trading.attempt(client, state, 8)


@pytest.mark.parametrize("fault", ["timeout", "missing", "uses"])
def test_unknown_receipt_blocks_replay_even_after_restart(run, fault):
    client, state, bridge, events = run
    bridge.fault = fault
    assert trading.attempt(client, state, 4)
    assert events[-1]["pending"] and bridge.loc == HOME and not bridge.opened
    state.custom_data[trading.KEY] = dict(bridge.before[-1], retry_at=0, visits=[])
    assert not trading.attempt(client, state, 4)
    assert bridge.trades == 1 and not any(e["event"] == "villager_trade" for e in events)


def test_interrupted_return_resumes_only_home_leg(run):
    client, state, bridge, events = run
    bridge.fault = "return"
    with pytest.raises(PacingHoldRequired):
        trading.attempt(client, state, 1)
    assert "trip" in state.custom_data[trading.KEY] and bridge.loc != HOME
    bridge.fault = ""
    with pytest.raises(PacingHoldRequired):
        trading.resume(client, state)
    assert "trip" not in state.custom_data[trading.KEY] and bridge.loc == HOME and bridge.trades == 1


@pytest.mark.parametrize("fault", ["custom", "baby", "blind", "sold", "wrong_level", "changed", "occupied", "hotbar"])
def test_no_unsafe_payment(run, fault):
    client, state, bridge, events = run
    bridge.fault = fault
    if fault == "baby":
        bridge.entity["is_baby"] = True
    if fault == "blind":
        bridge.entity["can_see_player"] = False
    if fault == "sold":
        bridge.screen = menu(offer(uses=12))
    if fault == "wrong_level":
        bridge.entity["level"] = 2
    assert trading.attempt(client, state, 1)
    assert bridge.trades == 0 and not bridge.opened and "pending" not in state.custom_data[trading.KEY]


def test_skip_evening_old_bridge_world_change_and_no_shortage(run):
    client, state, bridge, events = run
    bridge.tick = 11000
    assert not trading.attempt(client, state, 1)
    bridge.tick = 1200
    bridge.fault = "old_bridge"
    assert not trading.attempt(client, state, 1)
    bridge.fault = ""
    state.custom_data[trading.KEY] = dict(world="different")
    assert not trading.attempt(client, state, 1)
    state.custom_data.pop(trading.KEY)
    assert not trading.attempt(client, state, 0)
    assert bridge.loc == HOME and not bridge.trades


def test_long_route_needs_short_success_and_time_to_return():
    far = (710, 75, 0)
    rows = [location(far), location((900, 70, 0)), dict(location(HOME), dimension="minecraft:the_nether")]
    book = dict(merchants={}, visits=[])
    assert not trading._destination(rows, HOME, book, Counter(), 100)
    book["short_verified"] = True
    assert trading._destination(rows, HOME, book, Counter(), 100) == far
    assert trading._day(dict(world_time=100, is_raining=False, is_thundering=False), 710, leaving=True)
    assert not trading._day(dict(world_time=4000, is_raining=False, is_thundering=False), 710, leaving=True)


def test_first_visit_earns_from_flesh_then_levels_cleric_on_next_visit(run, monkeypatch):
    client, state, bridge, events = run
    bridge.counts[GEM] = 0
    bridge.entity["level"] = 1
    bridge.screen = menu(offer(market.FLESH, 32, GEM), level=1, xp=0)
    chest = (2, 70, 1)

    def sources(state, home, here, counts, items):
        assert market.FLESH in items
        return [(chest, market.FLESH)]

    def withdraw(client, point, items, **args):
        assert point == chest and items == [market.FLESH] and args["target_total"] == 128
        assert args["require_plain_feed"] and not args["allow_recovery_access"] and args["open_attempts"] == 1
        bridge.counts[market.FLESH] = 64
        return 64

    monkeypatch.setattr(trading.pearl_supplies, "_sources", sources)
    monkeypatch.setattr(trading, "withdraw_bounded_items", withdraw)
    assert trading.attempt(client, state, 10)
    assert events[-1]["trades"] == 2 and events[-1]["emeralds"] == 2 and events[-1]["pearls"] == 0
    assert bridge.loc == HOME and bridge.counts[market.FLESH] == 0
    book = state.custom_data[trading.KEY]
    assert book["merchants"]["adult"]["buys"] == [market.FLESH]
    assert not trading._destination([location(DEST)], HOME, book, Counter(), trading.time.time() + 500)
    book.update(retry_at=0, visits=[])
    monkeypatch.setattr(trading.pearl_supplies, "_sources", lambda *_: [])
    bridge.screen = menu(offer(GEM, 1, "minecraft:redstone", quantity=2), level=1, xp=8)
    assert trading.attempt(client, state, 10)
    assert bridge.counts["minecraft:redstone"] == 2 and bridge.counts[GEM] == 1
    assert events[-1]["trades"] == 1 and book["merchants"]["adult"]["xp"] == 10
    assert any(e["event"] == "villager_level" and e["level"] == 2 for e in events)


def test_farmer_only_takes_surplus(run):
    client, state, bridge, events = run
    bridge.entity["profession"] = "minecraft:farmer"
    bridge.screen = menu(offer(CARROT, 10, GEM))
    bridge.counts[CARROT] = 64
    assert trading.attempt(client, state, 4)
    assert bridge.counts[CARROT] == 54 and bridge.trades == 1
    assert events[-1]["emeralds"] == 1 and events[-1]["pearls"] == 0


def test_unverified_home_withdrawal_stops_before_travel(run, monkeypatch):
    client, state, bridge, events = run
    monkeypatch.setattr(trading.pearl_supplies, "_sources", lambda *_: [(HOME, market.FLESH)])
    monkeypatch.setattr(trading, "withdraw_bounded_items", lambda *a, **kw: 64)
    assert trading.attempt(client, state, 1)
    assert bridge.loc == HOME and not bridge.trades and "get_entities" not in bridge.calls
    assert events[-1]["reason"] == "unverified_withdrawal"


def test_world_mismatch_never_moves_or_authorizes_payment_on_resume(run, monkeypatch):
    client, state, bridge, events = run
    state.custom_data[trading.KEY] = dict(world="old", trip=dict(home=list(HOME)))
    monkeypatch.setattr(trading.pearl_shelter, "movement_guard", lambda _: pytest.fail("foreign controls"))
    with pytest.raises(PacingHoldRequired):
        trading.resume(client, state)
    assert events[-1]["reason"] == "unverified_return_state" and not bridge.trades


def test_missing_checkpoint_blocks_payment_and_closes_menu(run):
    client, state, bridge, events = run
    save = state.save_checkpoint
    state.save_checkpoint = lambda counts: None if "pending" in state.custom_data[trading.KEY] else save(counts)
    assert trading.attempt(client, state, 2)
    assert not bridge.opened and not bridge.trades and events[-1]["reason"] == "checkpoint_failed"
    assert "pending" not in state.custom_data[trading.KEY]


def test_daylight_trading_gets_a_turn_while_night_hunting_stays_available(run, monkeypatch):
    from baritone_client.automator.phases import end_game
    from baritone_client.automator import pearl_armor

    client, state, bridge, events = run
    handler = end_game.WorldUnlockHandler()
    hunts = []
    monkeypatch.setattr(handler, "_continue_under_cover", lambda *_: True)
    monkeypatch.setattr(handler, "_ensure_combat_readiness", lambda *_: True)
    monkeypatch.setattr(handler, "_eye_material_needs", lambda *_: (
        SimpleNamespace(eyes_needed=12, rods_missing=0), bridge.counts[PEARL]))
    monkeypatch.setattr(pearl_armor, "prepare_home_armor", lambda *_: True)
    monkeypatch.setattr(end_game, "hunt_endermen", lambda *a, **kw: hunts.append(kw))
    with pytest.raises(PacingHoldRequired, match="verified village trades"):
        handler._craft_eyes(client, state, None)
    assert bridge.trades == 2 and not hunts
    bridge.tick = 17000
    assert not handler._craft_eyes(client, state, None)
    assert len(hunts) == 1 and bridge.trades == 2


def test_cleanup_banks_surplus_and_preserves_original_cargo_and_currency(monkeypatch):
    calls = []
    monkeypatch.setattr(trading.mining_storage, "bank_home_excess", lambda *args: calls.append(args))
    trip = dict(keeps={GEM: 0, PEARL: 0, CARROT: 60, market.FLESH: 2, "minecraft:redstone": 4})
    counts = Counter({GEM: 3, PEARL: 2, CARROT: 137, market.FLESH: 2, "minecraft:redstone": 9})
    trading._unload(None, None, HOME, trip, counts, 10)
    assert not calls
    trading._unload(None, None, HOME, trip, counts, 7)
    assert calls[0][-2] == {CARROT, "minecraft:redstone"}
    assert calls[0][-1] == {CARROT: 60, "minecraft:redstone": 4}


def test_short_run_without_merchant_evidence_does_not_unlock_long_trips(run):
    client, state, bridge, events = run
    bridge.entity["is_baby"] = True
    assert trading.attempt(client, state, 3)
    assert not state.custom_data[trading.KEY].get("short_verified")


def test_no_screen_close_with_changed_owner(run):
    client, state, bridge, events = run
    bridge.opened = True
    with pytest.raises(ValueError, match="foreign_screen"):
        merchant._close(client, 44)
    assert bridge.opened


def test_duplicate_merchant_scan_is_rejected(monkeypatch):
    duplicate = [villager(), villager()]
    monkeypatch.setattr(merchant, "_read", lambda *a, **kw: dict(
        radius=96, skipped_count=0, count=2, entities=duplicate))
    with pytest.raises(ValueError, match="duplicate"):
        merchant.nearby(None)


def test_low_food_prevents_even_a_pearl_trade():
    assert not market.choose(menu(offer()), "cleric", Counter({GEM: 12, CARROT: 53}), 1)


def test_route_stops_for_danger_or_late_day_but_allows_safe_return(run):
    client, state, bridge, events = run
    book = dict(world="world", trip=dict(home=HOME, destination=DEST))
    live = bridge.dispatch("get_state", {})
    assert trading._route(state, book, live, False)
    dusk = dict(live, world_time=11200)
    assert not trading._route(state, book, dusk, False)
    assert trading._route(state, book, dusk, True)
    for hazard in (dict(eyes_in_water=True), dict(health=10), dict(has_gui=True), dict(on_fire=True),
                   dict(block_position=pos((0, 14, 0)))):
        assert not trading._route(state, book, dict(live, **hazard), True)


def test_return_after_one_step_over_limit_cannot_extend_the_excursion(run):
    client, state, bridge, events = run
    book = dict(world="world", trip=dict(home=HOME, destination=DEST))
    bridge.loc = (100, HOME[1]+41, 0)
    live = bridge.dispatch("get_state", {})
    assert not trading._route(state, book, live, False)
    assert trading._stop(client, state, book, returning=True) == bridge.loc
    assert not trading._route(state, book, dict(live, block_position=pos((100, HOME[1]+42, 0))), True, bridge.loc)
    assert trading._walk(client, state, book, HOME, returning=True) == HOME


def test_verified_stops_saved_before_merchant_scan(run):
    client, state, bridge, events = run
    trading.attempt(client, state, 1)
    assert any(len(b.get("trip", {}).get("route", [])) == 2 and not b["merchants"] for b in bridge.before)


def test_return_preempts_scheduler_even_after_eating_below_reserve(run, monkeypatch):
    from baritone_client.automator import automator

    client, state, bridge, events = run
    bridge.fault = "return"
    with pytest.raises(PacingHoldRequired):
        trading.attempt(client, state, 1)
    bridge.fault = ""
    bridge.counts[CARROT] = 53
    bot = automator.EndGameAutomator(client)
    bot.state.custom_data.update(state.custom_data)
    bot.systems = []
    bot.resources.initialize_recipes = lambda: None
    bot.stop = lambda: None
    bot._handle_death_recovery = lambda: False
    bot._save_checkpoint = lambda: None
    bot.state.save_checkpoint = state.save_checkpoint
    bot.scheduler.next_step = lambda *_: pytest.fail("scheduled work before village return")
    monkeypatch.setattr(automator, "recover_survival_before_objective", lambda *_: True)
    monkeypatch.setattr(automator, "hold_between_turns", lambda *a, **kw: setattr(bot, "_running", False))
    bot.run(resume=False)
    assert bridge.loc == HOME and "trip" not in bot.state.custom_data[trading.KEY]


def test_wait_for_daybreak_and_choose_shorter_affordable_destination(run):
    client, state, bridge, events = run
    bridge.tick = 23750
    with pytest.raises(PacingHoldRequired, match="dawn"):
        trading.attempt(client, state, 1)
    assert trading.KEY not in state.custom_data
    bridge.tick = 4300
    far = (710, 70, 0)
    book = dict(merchants={"seller": dict(position=far, sells_pearls=True, buys=[], profession="cleric", level=4)},
                visits=[], short_verified=True)
    assert trading._destination([location(far), location(DEST)], HOME, book, bridge.counts, 1000,
                                bridge.dispatch("get_state", {})) == DEST


def test_first_purchase_vacates_hotbar_for_subsequent_swaps(run, monkeypatch):
    client, state, bridge, events = run
    slots = [dict(slot=j, id="minecraft:air", count=0) for j in range(46)]
    slots[37].update(id=GEM, count=1, plain_for_feed=True)
    calls = []

    def dispatch(client, route, **kw):
        calls.append((route, kw))
        return dict(type="InventoryMenu", sync_id=0, total_slots=46, cursor_empty=True, slots=slots)

    monkeypatch.setattr(merchant, "_read", dispatch)
    monkeypatch.setattr(merchant, "pack", lambda _: (Counter({GEM: 1}), 10, {}))
    merchant._stack_output(client, SimpleNamespace(result=GEM, quantity=1), 1, Counter({GEM: 1}))
    assert calls[-1] == ("inventory_click", dict(slot=37, type="QUICK_MOVE", button=0, sync_id=0))
