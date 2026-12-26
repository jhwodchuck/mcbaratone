"""Exercise hall logistics through ordinary guarded trading and return trips."""
import pytest

from baritone_client.automator import trading_hall as hall, village_trading as trading
from baritone_client.common import pearl_market as market
from tests.test_village_trading import DEST, GEM, HOME, menu, offer, run


def _book():
    known = dict(profession="cleric", level=1, xp=0, sells_pearls=False, buys=[market.FLESH],
                 seen=trading.time.time(), position=list(DEST))
    return dict(world="world", merchants={"adult": known}, visits=[])


def test_hall_work_only_after_earning_and_verifying_menu_closed(run, monkeypatch):
    client, state, bridge, events = run
    state.custom_data[trading.KEY] = _book()
    bridge.counts[GEM] = 0
    bridge.entity["level"] = 1
    bridge.screen = menu(offer(market.FLESH, 32, GEM), level=1, xp=0)
    rows = [(HOME, item, False) for item in (trading.TORCH, trading.COBBLE, market.FLESH)]
    opened, builds = [], []

    def sources(state, home, here, counts, wanted, **kw):
        assert set(trading.HALL_LOAD).issubset(wanted)
        return rows

    def withdraw(client, pos, items, **kw):
        item, = items
        opened.append(item)
        assert kw["require_plain_feed"] and not kw["allow_recovery_access"]
        bridge.counts[item] = 32 if item == market.FLESH else kw["target_total"]
        return bridge.counts[item]

    def tend(client, state, book, villager, guard, save):
        assert guard() and not bridge.opened and "pending" not in book
        assert book["trip"]["trades"] == bridge.counts[GEM] == 1
        assert all(bridge.counts[k] == v for k, v in trading.HALL_LOAD.items())
        assert not guard(dict(bridge.dispatch("get_state", {}), is_raining=True))
        assert not guard(dict(bridge.dispatch("get_state", {}), health=16))
        book["halls"] = {villager["uuid"]: {"complete": True, "checked": trading.time.time()}}
        save()
        builds.append(villager["uuid"])
        return True

    monkeypatch.setattr(trading.pearl_supplies, "_sources", sources)
    monkeypatch.setattr(trading, "withdraw_bounded_items", withdraw)
    monkeypatch.setattr(hall, "tend", tend)
    assert trading.attempt(client, state, 2) == trading.PRODUCTIVE
    assert opened == [market.FLESH, trading.COBBLE, trading.TORCH]
    assert builds == ["adult"] and bridge.loc == HOME and events[-1]["returned"]
    assert bridge.before[-1]["halls"]["adult"]["complete"]


def test_only_one_construction_pass_per_trip(run, monkeypatch):
    client, state, bridge, _ = run
    book = _book()
    book["trip"] = dict(home=HOME, destination=DEST)
    bridge.loc = DEST
    builds = []

    def tend(*args):
        builds.append(args[3]["uuid"])
        return True

    monkeypatch.setattr(hall, "tend", tend)
    for uid in ("adult", "another"):
        book["merchants"][uid] = dict(book["merchants"]["adult"])
        trading._tend_hall(client, state, book, dict(bridge.entity, uuid=uid))
    assert builds == ["adult"]


@pytest.mark.parametrize("arrival", [True, False])
def test_designated_aisle_requires_exact_arrival_before_payment(run, monkeypatch, arrival):
    client, state, bridge, events = run
    stand = (DEST[0] + 1, 70, DEST[2])
    calls = []

    def approach(client, x, y, z, **kwargs):
        calls.append((x, y, z))
        assert kwargs["radius"] == 0 and kwargs["tolerance"] < 1
        assert kwargs["route_guard"](bridge.dispatch("get_state", {}))
        if arrival:
            bridge.loc = stand
        return True

    monkeypatch.setattr(hall, "aisle", lambda *_: stand)
    monkeypatch.setattr(trading.navigation, "goto", approach)
    assert trading.attempt(client, state, 1)
    assert calls == [stand] and bridge.loc == HOME and events[-1]["returned"]
    assert bridge.trades == int(arrival)
    assert ("entity_interact" in bridge.calls) is arrival


@pytest.mark.parametrize("changed", [False, True])
def test_distant_hall_rechecks_same_villager_before_using_aisle(run, monkeypatch, changed):
    client, state, bridge, _ = run
    book = _book()
    book["halls"] = {"adult": {"complete": True}}
    distant = dict(bridge.entity, distance=40)
    calls = []

    def walk(client, state, book, point, **kwargs):
        calls.append((point, kwargs))
        if changed:
            bridge.entity["id"] += 1

    monkeypatch.setattr(trading, "_walk", walk)
    monkeypatch.setattr(hall, "aisle", lambda _, book, villager: DEST if villager["distance"] == 1 else None)
    if changed:
        with pytest.raises(ValueError, match="approach_blocked"):
            trading._approach(client, state, book, distant, DEST)
        assert calls == [(DEST, {})]
    else:
        trading._approach(client, state, book, distant, DEST)
        assert calls == [(DEST, {}), (DEST, dict(approach=True, aisle=True))]


@pytest.mark.parametrize("fault", ["timeout", "blind", "target", "shortage", "late_day", "cooldown"])
def test_no_construction_on_uncertain_or_ineligible_visit(run, monkeypatch, fault):
    client, state, bridge, events = run
    book = state.custom_data[trading.KEY] = _book()
    if fault == "timeout":
        bridge.fault = "timeout"
    elif fault == "blind":
        bridge.entity["can_see_player"] = False
    elif fault == "shortage":
        state.custom_data["pearl_build_shortage"] = True
    elif fault == "late_day":
        original = trading.merchant.transact

        def exchange(*args):
            order = original(*args)
            if order is None:
                bridge.tick = 9000  # enough for the return, no extra minute to build
            return order

        monkeypatch.setattr(trading.merchant, "transact", exchange)
    elif fault == "cooldown":
        book["halls"] = {"adult": dict(complete=True, checked=trading.time.time())}
        monkeypatch.setattr(hall, "aisle", lambda *_: None)
    monkeypatch.setattr(hall, "tend", lambda *_: pytest.fail("unauthorized work"))
    assert trading.attempt(client, state, 1 if fault == "target" else 4)
    assert bridge.loc == HOME and events[-1]["returned"]
    assert ("pending" in book) is (fault == "timeout")


@pytest.mark.parametrize("blocked", ["no_goods", "no_slots", "overflow", "no_due"])
def test_no_optional_withdrawal_without_spare_capacity_and_trade_goods(run, monkeypatch, blocked):
    client, state, bridge, _ = run
    book = _book()
    book["trip"] = dict(home=HOME, destination=DEST)
    if blocked == "no_goods":
        bridge.counts[GEM] = 0
    if blocked == "no_slots":
        monkeypatch.setattr(trading.merchant, "pack", lambda _: (bridge.counts, 6, {}))
    if blocked == "no_due":
        book["halls"] = {"adult": dict(complete=True, checked=trading.time.time())}
    rows = [(HOME, trading.COBBLE, blocked == "overflow")]
    monkeypatch.setattr(trading.pearl_supplies, "_sources", lambda *a, **kw: rows)
    monkeypatch.setattr(trading, "withdraw_bounded_items", lambda *a, **kw: pytest.fail("withdrawal"))
    if blocked == "no_goods":
        with pytest.raises(ValueError, match="no_trade_goods"):
            trading._load(client, state, book)
    else:
        assert trading._load(client, state, book)[GEM] == 12


@pytest.mark.parametrize("fault", ["", "missing", "fletcher", "custom", "last_fuel"])
def test_one_torch_batch_only_from_spare_ordinary_inputs(run, monkeypatch, fault):
    client, state, bridge, events = run
    stick, coal = "minecraft:stick", "minecraft:coal"
    book = _book()
    book["trip"] = dict(home=HOME, destination=DEST)
    bridge.counts.update({stick: 6, coal: 4 if fault == "last_fuel" else 5,
                          trading.COBBLE: trading.HALL_LOAD[trading.COBBLE], trading.TORCH: 4})
    if fault == "custom":
        bridge.fault = fault
    if fault == "fletcher":
        book["merchants"]["adult"]["buys"].append(stick)
    calls = []

    def ensure(client, item, quantity, *, reserves):
        assert item == trading.TORCH and quantity == 8 and reserves[coal] == reserves[stick] == 4
        calls.append(item)
        if fault != "missing":
            bridge.counts[item] = quantity
            bridge.counts[coal] -= 1
            bridge.counts[stick] -= 1
        return True

    monkeypatch.setattr(trading.crafting, "ensure", ensure)
    if fault == "missing":
        with pytest.raises(ValueError, match="hall_craft_unverified"):
            trading._load(client, state, book)
    else:
        assert trading._load(client, state, book)[trading.TORCH] == (4 if fault else 8)
    assert len(calls) == int(fault in ("", "missing"))
