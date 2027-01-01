"""The standing iron job: when it runs, where it digs, and what it banks."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_upkeep, iron_stockpile
from baritone_client.common import tunnel_miner as tm
from tests.test_tunnel_miner import ENTRANCE, IRON, FakeWorld


class Bot(FakeWorld):
    """FakeWorld plus an inventory, a furnace and a chest."""

    def __init__(self):
        super().__init__()
        self.ingots = 0
        self.banked = 0
        self.deposits = []
        self.food = 20
        self.extra = []  # carried items beyond the pickaxe and dirt
        self.armed = True

    def dispatch(self, route, payload):
        data = super().dispatch(route, payload)
        if route == "get_state":
            data["food_level"] = self.food
        if route == "get_inventory":
            data["inventory"] = data["inventory"] + [dict(item, slot=30 + n) for n, item in enumerate(self.extra)]
            if self.armed:
                data["inventory"].append(dict(slot=35, id="minecraft:stone_sword", count=1, damage=0, max_damage=131))
            for slot, item, count in ((34, "minecraft:iron_ingot", self.ingots), (33, "minecraft:raw_iron", self.raw_iron)):
                if count:
                    data["inventory"].append(dict(slot=slot, id=item, count=count))
        return data


@pytest.fixture
def bot(monkeypatch):
    w = Bot()
    monkeypatch.setattr("baritone_client.automator.mining_departure.prepare_reserve", lambda *_: "")
    monkeypatch.setattr("baritone_client.common.mining_reserve._select_working", lambda *_: True)
    monkeypatch.setattr("baritone_client.common.mining_reserve.check_after_use", lambda *_: None)
    monkeypatch.setattr("baritone_client.common.storage_catalog.catalog_for",
                        lambda *_a: SimpleNamespace(list_containers=lambda: []))
    monkeypatch.setattr("baritone_client.common.navigation.goto", w.goto)
    monkeypatch.setattr("baritone_client.common.harness_ops.place_block_exact", w.place)
    monkeypatch.setattr("baritone_client.common.resources.equip_best_pickaxe", lambda _c, **_k: True)
    monkeypatch.setattr(tm.time, "sleep", lambda _s: None)
    counts = {
        "minecraft:torch": lambda: w.torches,
        "minecraft:raw_iron": lambda: w.raw_iron,
        "minecraft:raw_gold": lambda: getattr(w, "raw_gold", 0),
        "minecraft:gold_ingot": lambda: getattr(w, "gold_ingots", 0),
        "minecraft:iron_ingot": lambda: w.ingots,
    }
    monkeypatch.setattr(
        "baritone_client.common.inventory.count_item",
        lambda _c, item: counts.get(item, lambda: 0)(),
    )
    monkeypatch.setattr(iron_stockpile, "banked_iron", lambda _c, _s: w.banked)
    monkeypatch.setattr("baritone_client.automator.iron_preparation.prepare_iron_inventory", lambda *_a: "")

    def smelt(_client, _state, later=False):
        w.smelt_later = later
        made, w.raw_iron, w.ingots = w.raw_iron, 0, w.ingots + w.raw_iron
        return made

    monkeypatch.setattr("baritone_client.automator.armor_recovery._smelt_raw_iron", smelt)

    def deposit(_client, chest, deposit_items=None, retain_counts=None, **_k):
        if "minecraft:iron_ingot" not in (deposit_items or set()):  # a clutter run
            w.deposits.append((chest, "clutter", len(deposit_items or ())))
            w.used_slots = max(1, w.used_slots - 8)
            return 8
        keep = (retain_counts or {}).get("minecraft:iron_ingot", 0)
        moved = max(0, w.ingots - keep)
        w.ingots -= moved
        w.banked += moved
        w.deposits.append((chest, keep, moved))
        return 1

    monkeypatch.setattr("baritone_client.common.inventory.deposit_excess_to_chest", deposit)
    monkeypatch.setattr(
        "baritone_client.automator.weapon_upkeep.kit_gaps", lambda _c: []
    )
    return w


def state(extra=None):
    custom = {
        "base_location": [0, 70, 0],
        "structures": {"starter_house": {"origin": [-3, 70, -3], "supply_chest": [2, 70, 2]}},
    }
    custom.update(extra or {})
    return SimpleNamespace(custom_data=custom)


def with_ore(w, count=10, origin=(6, 52, 3)):
    """A compact deposit: 4x4 ore per layer, layers going down from ``origin``."""
    ox, oy, oz = origin
    for i in range(count):
        w.blocks[(ox + i % 4, oy - i // 16, oz + (i // 4) % 4)] = IRON


# -- when it runs -----------------------------------------------------------
def test_due_when_stock_is_low_and_the_bot_is_healthy(bot):
    signals = SimpleNamespace(health=20.0, nearby_hostiles=0)
    assert iron_stockpile.supply_due(bot, state(), signals, now=1000.0)


@pytest.mark.parametrize(
    "case",
    ["stock_ok_with_bank", "low_health", "hungry", "hostiles", "cooldown", "no_state", "kit_gap", "dead"],
)
def test_not_due_when_unsafe_or_unneeded(bot, monkeypatch, case):
    signals = SimpleNamespace(health=20.0, nearby_hostiles=0)
    st = state()
    if case == "stock_ok_with_bank":
        bot.banked, bot.ingots = 20, 14  # 34 held and banked
    elif case == "low_health":
        signals.health = 12.0
    elif case == "hungry":
        bot.food = 8
    elif case == "hostiles":
        signals.nearby_hostiles = 1
    elif case == "cooldown":
        st.custom_data[iron_stockpile.KEY] = {"next_trip": 5000.0}
    elif case == "no_state":
        st = None
    elif case == "kit_gap":
        bot.armed = False
    elif case == "dead":
        bot.health = 0.0
    assert not iron_stockpile.supply_due(bot, st, signals, now=1000.0)


def test_stock_counts_carried_raw_and_banked_iron(bot):
    bot.ingots, bot.raw_iron, bot.banked = 5, 7, 20
    assert iron_stockpile.iron_stock(bot, state()) == 32
    assert not iron_stockpile.supply_due(bot, state(), None, now=1.0)  # exactly LOW_STOCK


# -- where it digs ----------------------------------------------------------
def test_entrance_is_plain_ground_outside_the_built_zone(bot):
    x, y, z = iron_stockpile.choose_entrance(bot, state())
    assert y == 70 and bot.blocks[(x, 69, z)] == "minecraft:grass_block"
    assert max(abs(x), abs(z)) >= 8  # beyond the house/farm zone and its margin


def test_below_home_requires_exact_upward_recovery_before_inventory_work(bot, monkeypatch):
    bot.pos = (0, 64, 0)
    entrance = [16, 70, 0]
    st = state({iron_stockpile.KEY: {"entrance": entrance, "spine": [entrance], "failures": 18}})
    calls = []
    defended = []
    monkeypatch.setattr("baritone_client.common.combat.defend_or_flee",
                        lambda client, **kwargs: defended.append((client, kwargs)) or False)
    def blocked(_c, x, y, z, **kwargs):
        calls.append(((x, y, z), kwargs))
        assert kwargs["on_defense"]() is False
        return False
    monkeypatch.setattr("baritone_client.common.navigation.goto", blocked)
    monkeypatch.setattr("baritone_client.automator.iron_preparation.prepare_iron_inventory",
                        lambda *_a: pytest.fail("inventory preparation before upward recovery"))
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)
    assert not ok and "could not get home" in detail
    target, kwargs = calls[0]
    assert target == (0, 70, 0) and kwargs["tolerance"] == 2.0
    assert "radius" not in kwargs and callable(kwargs["on_defense"])
    assert defended == [(bot, {"allow_safe_recovery_movement": True})]
    assert st.custom_data[iron_stockpile.KEY]["spine"] == [entrance]
    assert st.custom_data[iron_stockpile.KEY]["next_trip"] == 1600


def test_a_bad_entrance_is_never_chosen_again(bot):
    first = iron_stockpile.choose_entrance(bot, state())
    st = state({iron_stockpile.KEY: {"bad_entrances": [list(first)]}})
    assert iron_stockpile.choose_entrance(bot, st) not in (None, first)


@pytest.mark.parametrize("arrived", [True, False])
def test_nearby_surface_position_must_reach_home_before_storage(bot, monkeypatch, arrived):
    bot.pos = (20, 70, 0)
    calls = []
    def go_home(_client, x, y, z, **_kwargs):
        calls.append("home")
        assert (x, y, z) == (0, 70, 0)
        if arrived:
            bot.pos = (0, 70, 0)
        return True  # a navigation acknowledgement alone is insufficient
    def prepare(*_args):
        calls.append("prepare")
        assert bot.pos == (0, 70, 0)
        return "preparation deferred"
    monkeypatch.setattr("baritone_client.common.navigation.goto", go_home)
    monkeypatch.setattr("baritone_client.automator.iron_preparation.prepare_iron_inventory", prepare)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000)
    assert not ok
    assert calls == (["home", "prepare"] if arrived else ["home"])
    assert ("preparation deferred" if arrived else "could not get home") in detail


@pytest.mark.parametrize("lit", [True, False])
def test_saved_route_travel_does_not_consume_mining_work_time(bot, monkeypatch, lit):
    clock = [100.0]
    monkeypatch.setattr(iron_stockpile.time, "monotonic", lambda: clock[0])
    bot.torches = 12 if lit else 1
    budget = iron_stockpile.TRIP_SECONDS if lit else iron_stockpile.DARK_TRIP_SECONDS
    spine = [[16 + n, 70, 0] for n in range(151)]
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine, "torch_retry": 9000}})
    def descend(miner, _spine):
        clock[0] += budget + 1
        miner.check()
    def mine(miner, _goal, _count):
        clock[0] += budget - 1
        miner.check()
        bot.raw_iron += 2
        return "quota"
    monkeypatch.setattr(tm.TunnelMiner, "descend", descend)
    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: True)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)
    assert ok and "mined 2" in detail and bot.ingots == 2
    assert st.custom_data[iron_stockpile.KEY]["spine"] == spine


def test_saved_route_travel_timeout_retraces_without_starting_work(bot, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(iron_stockpile.time, "monotonic", lambda: clock[0])
    spine = [[16 + n, 70, 0] for n in range(151)]
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine}})
    def descend(miner, _spine):
        clock[0] += 2401
        miner.check()
    retreated = []
    monkeypatch.setattr(tm.TunnelMiner, "descend", descend)
    monkeypatch.setattr(tm.TunnelMiner, "mine", lambda *_a: pytest.fail("expired travel must not start work"))
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: retreated.append(True) or True)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)
    assert not ok and "time" in detail and retreated == [True]
    assert st.custom_data[iron_stockpile.KEY]["spine"] == spine
    assert st.custom_data[iron_stockpile.KEY].get("dry_trips", 0) == 0


def test_interrupted_approaches_preserve_the_route_and_retry_without_four_hour_delay(bot, monkeypatch):
    entrance = [16, 70, 0]
    st = state({iron_stockpile.KEY: {"entrance": entrance, "spine": [entrance], "failures": 18}})
    monkeypatch.setattr("baritone_client.common.navigation.goto", lambda *_a, **_k: False)
    for attempt in range(3):
        ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000 + attempt)
        assert not ok and "could not reach" in detail
        assert st.custom_data[iron_stockpile.KEY]["next_trip"] == 1600 + attempt
    rec = st.custom_data[iron_stockpile.KEY]
    assert entrance not in rec.get("bad_entrances", [])
    assert rec["entrance"] == entrance and rec["spine"] == [entrance]
    assert not bot.dug


def test_transient_failure_on_a_proven_spine_does_not_blacklist_entrance_or_erase_route(bot, monkeypatch):
    entrance = (16, 70, 0)
    spine = [entrance, (17, 69, 0), (18, 68, 0)]
    st = state({
        iron_stockpile.KEY: {
            "entrance": list(entrance), "spine": [list(c) for c in spine],
            "dry_trips": 2,
        }
    })
    for frm, to in zip(spine, spine[1:]):
        for cell in tm.required_cells(frm, to):
            bot.blocks.pop(cell, None)
    calls = []

    def fail_recorded_waypoints(_client, x, y, z, **_kw):
        target = (x, y, z)
        calls.append(target)
        if target == entrance:
            bot.pos = entrance
            return True
        return False

    monkeypatch.setattr("baritone_client.common.navigation.goto", fail_recorded_waypoints)

    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000.0)

    rec = st.custom_data[iron_stockpile.KEY]
    assert not ok and "blocked while following the tunnel" in detail
    assert rec["entrance"] == list(entrance)
    assert rec["spine"] == [list(c) for c in spine]
    assert rec["dry_trips"] == 2
    assert rec["next_trip"] == 1600.0
    assert entrance not in rec.get("bad_entrances", [])
    assert calls.count(entrance) == 1  # no broad navigation fallback after retreat


def test_no_entrance_when_the_ground_is_water_or_trees(bot):
    for (x, y, z), block in list(bot.blocks.items()):
        if y == 69:
            bot.blocks[(x, y, z)] = "minecraft:water"
    assert iron_stockpile.choose_entrance(bot, state()) is None


# -- a whole trip -----------------------------------------------------------
def test_a_trip_mines_smelts_banks_the_surplus_and_remembers_the_tunnel(bot):
    with_ore(bot, 64)
    st = state()

    ok, detail, before, after = iron_stockpile.run_supply_trip(bot, st, now=1000.0)

    rec = st.custom_data[iron_stockpile.KEY]
    assert ok and before == 0 and after > before
    assert "mined" in detail and "smelted" in detail
    assert bot.smelt_later  # a furnace bank, when built, smelts the haul while the bot works
    # Only an armour set stays on the bot; the rest goes in the home chest.
    assert bot.ingots <= iron_stockpile.CARRY_RESERVE and bot.banked > 0
    assert bot.deposits and bot.deposits[0][0] == (2, 70, 2) and bot.deposits[0][1] == iron_stockpile.CARRY_RESERVE
    # The tunnel is remembered, and the bot is back at the surface.
    assert rec["entrance"] and len(rec["spine"]) > 10 and bot.pos[1] >= 68
    assert rec["next_trip"] == 1000.0 + iron_stockpile.SUCCESS_REST and rec["failures"] == 0


def test_failed_inventory_preparation_never_enters_the_mine(bot, monkeypatch):
    monkeypatch.setattr("baritone_client.automator.iron_preparation.prepare_iron_inventory", lambda *_a: "not enough verified inventory space for iron")
    with_ore(bot, 64)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000)
    assert not ok and "inventory space" in detail
    assert bot.dug == [] and bot.pos == ENTRANCE


def test_closed_saved_house_door_blocks_mining_until_departure_is_safe(bot, monkeypatch):
    with_ore(bot, 64)
    called = []
    monkeypatch.setattr(
        "baritone_client.common.house_door_travel.prepare_house_door_for_departure",
        lambda *_a: called.append(True) or False,
    )

    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000)

    assert not ok and "doorway" in detail
    assert called == [True] and bot.dug == []


def test_the_next_trip_walks_the_recorded_tunnel_instead_of_digging_it_again(bot):
    with_ore(bot, 64)
    st = state()
    iron_stockpile.run_supply_trip(bot, st, now=1000.0)
    first_digs = len(bot.dug)
    old_spine = [tuple(c) for c in st.custom_data[iron_stockpile.KEY]["spine"]]

    bot.pos = ENTRANCE
    bot.raw_iron = bot.ingots = bot.banked = 0
    with_ore(bot, 64, origin=(-9, 52, -6))  # fresh ore beyond the old workings
    ok, *_ = iron_stockpile.run_supply_trip(bot, st, now=5000.0)

    assert ok
    # The old staircase was walked, not dug again: every cell it implies was
    # already open, so none of them show up among the second trip's digs.
    old_cells = tm.own_cells_of(old_spine)
    assert not [cell for cell, _block in bot.dug[first_digs:] if cell in old_cells]
    assert len(bot.dug) > first_digs  # and the new deposit really was mined


def test_a_trip_that_finds_no_iron_backs_off_and_eventually_picks_a_new_entrance(bot):
    st = state()
    for n in range(3):
        ok, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000.0 * (n + 1))
        assert not ok
    rec = st.custom_data[iron_stockpile.KEY]
    assert rec["failures"] == 3
    assert rec["next_trip"] == 3000.0 + iron_stockpile.FAIL_BACKOFF[2]
    assert "entrance" not in rec and rec["bad_entrances"]  # rotated to a new mine


def test_a_trip_without_torches_runs_a_shorter_dark_trip_and_asks_for_torches_only_hourly(bot, monkeypatch):
    bot.torches = 1
    with_ore(bot, 64)
    asked = []
    monkeypatch.setattr(
        "baritone_client.automator.base_lighting.ensure_torches",
        lambda *_a, **_k: asked.append(1) or bot.torches,
    )
    st = state()

    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000.0)

    assert ok and asked == [1]
    assert len(bot.placed) <= 1  # it uses the one torch it has, and nothing more
    # A second trip within the hour does not try to craft torches again.
    bot.pos = ENTRANCE
    iron_stockpile.run_supply_trip(bot, st, now=2000.0)
    assert asked == [1]
    bot.pos = ENTRANCE
    iron_stockpile.run_supply_trip(bot, st, now=1000.0 + iron_stockpile.TORCH_RETRY_SECONDS + 1)
    assert asked == [1, 1]


def test_missing_torches_are_repaired_before_entering_a_deep_saved_mine(bot, monkeypatch):
    spine = [[16, 70, 0], [17, 69, 0], [18, 50, 0]]
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine}})
    bot.torches = 0
    asked = []
    monkeypatch.setattr("baritone_client.automator.base_lighting.ensure_torches", lambda *_a: asked.append(1) or 0)
    monkeypatch.setattr(tm.TunnelMiner, "descend", lambda *_a: pytest.fail("unlit deep route must not start"))
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=5000)
    assert not ok and "needs torches before descent" in detail
    assert asked == [1] and not bot.dug
    assert st.custom_data[iron_stockpile.KEY]["spine"] == spine
    assert st.custom_data[iron_stockpile.KEY].get("bad_entrances", []) == []
    assert st.custom_data[iron_stockpile.KEY]["next_trip"] == 5600
    assert st.custom_data[iron_stockpile.KEY]["torch_retry"] <= 5600


def test_clutter_is_banked_before_a_trip_when_the_pack_is_nearly_full(bot):
    with_ore(bot, 64)
    bot.used_slots = 33
    st = state()

    ok, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000.0)

    clutter_runs = [d for d in bot.deposits if d[1] == "clutter"]
    assert ok and len(clutter_runs) == 1 and bot.used_slots < 33
    assert "minecraft:iron_pickaxe" not in iron_stockpile.CLUTTER
    assert not any(n.endswith(("_sword", "_pickaxe", "torch", "ingot", "bread")) for n in iron_stockpile.CLUTTER)


def test_a_mob_during_the_trip_still_brings_the_bot_home_and_keeps_what_it_mined(bot):
    with_ore(bot, 64)
    bot.hostile_after_digs = 40
    st = state()

    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000.0)

    assert not ok and "hostile mob" in detail and "return route not verified" in detail
    assert bot.pos[1] < 68  # persistent threats block tunnel travel
    assert st.custom_data[iron_stockpile.KEY]["spine"]  # progress survives


# -- the scheduler hook -----------------------------------------------------
def test_iron_refill_is_independent_of_armour_work(bot, monkeypatch):
    monkeypatch.setattr(armor_upkeep, "equipped_pieces", lambda _c: 4)
    monkeypatch.setattr(armor_upkeep, "needs_freeze_boots", lambda _c: False)
    monkeypatch.setattr("baritone_client.automator.armor_upkeep.worn_out_pieces", lambda _c: [])
    signals = SimpleNamespace(health=20.0, nearby_hostiles=0)

    offer = iron_stockpile.select_mining_job(bot, state(), signals, 1000)
    assert offer is not None and offer.score == 185 and "iron stock 0" in offer.reason
    assert offer.kind is iron_stockpile.OpportunityKind.IRON_REFILL
    assert armor_upkeep.select_armor_opportunity(bot, signals, True, state()) is None

    ran = []
    monkeypatch.setattr(
        iron_stockpile, "run_supply_trip", lambda _c, _s, **kw: ran.append(kw["expected"]) or (True, "mined 9", 0, 9)
    )
    monkeypatch.setattr(armor_upkeep, "_run_armor", lambda *_: (False, "unchanged", 4, 4))
    assert not armor_upkeep.run_armor_upkeep(bot, state())[0]
    assert not ran
    assert iron_stockpile.run_mining_job(bot, state(), offer.kind, lambda *_: True) == (True, "mined 9", 0, 9)
    assert ran == [offer.kind]


def _house_loads_with_a_crafting_table_in_the_anchor(w):
    w.blocks[(0, 69, 0)] = "minecraft:cobblestone"
    w.blocks[(0, 70, 0)] = "minecraft:air"
    w.blocks[(0, 71, 0)] = "minecraft:crafting_table"


def _walk_and_prepare(monkeypatch, go_home):
    calls = []

    def prepare(*_args):
        calls.append("prepare")
        return "preparation deferred"

    def goto(client, x, y, z, **kwargs):
        assert (x, y, z) == (0, 70, 0) and callable(kwargs.pop("on_defense"))
        calls.append(kwargs)
        return go_home(client, kwargs)

    monkeypatch.setattr("baritone_client.common.navigation.goto", goto)
    monkeypatch.setattr("baritone_client.automator.iron_preparation.prepare_iron_inventory", prepare)
    return calls


@pytest.mark.parametrize("blocked", ["head", "floor"])
def test_a_home_cell_no_player_fits_in_is_reached_at_any_stand_nearby(bot, monkeypatch, blocked):
    if blocked == "head":  # live A1: the anchor ended up under a crafting table
        _house_loads_with_a_crafting_table_in_the_anchor(bot)
    else:  # a spill turned the floor into water
        bot.blocks[(0, 69, 0)] = "minecraft:water"
    bot.pos = (20, 70, 0)

    def go_home(_client, _goal):
        bot.pos = (3, 71, 0)  # a stand beside the house
        return True

    calls = _walk_and_prepare(monkeypatch, go_home)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000)
    assert calls == [{"timeout": 300, "tolerance": 4.0, "radius": 4}, "prepare"]
    assert not ok and "preparation deferred" in detail


def test_an_unreadable_home_cell_is_tried_exactly_then_at_a_nearby_stand(bot, monkeypatch):
    for dy in (-1, 0, 1):
        bot.blocks[(0, 70 + dy, 0)] = "minecraft:void_air"  # far away, not loaded
    bot.pos = (500, 70, 500)

    def go_home(_client, goal):
        if "radius" not in goal:
            bot.pos = (4, 70, 3)  # stalled outside; the house is loaded now
            _house_loads_with_a_crafting_table_in_the_anchor(bot)
            return False
        bot.pos = (3, 71, 0)
        return True

    calls = _walk_and_prepare(monkeypatch, go_home)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000)
    assert calls == [
        {"timeout": 300, "tolerance": 2.0},
        {"timeout": 300, "tolerance": 4.0, "radius": 4},
        "prepare",
    ]
    assert not ok and "preparation deferred" in detail


@pytest.mark.parametrize("survival_abort", [True, False])
def test_no_nearby_stand_after_a_survival_abort_or_while_the_cell_still_fits(bot, monkeypatch, survival_abort):
    for dy in (-1, 0, 1):
        bot.blocks[(0, 70 + dy, 0)] = "minecraft:void_air"
    bot.pos = (500, 70, 500)

    def go_home(client, _goal):
        client._last_navigation_survival_abort = survival_abort
        if survival_abort:
            _house_loads_with_a_crafting_table_in_the_anchor(bot)
        else:  # loaded and open: an exact goal that fails is not a blocked cell
            for dy, block in ((-1, "minecraft:cobblestone"), (0, "minecraft:air"), (1, "minecraft:air")):
                bot.blocks[(0, 70 + dy, 0)] = block
        return False

    calls = _walk_and_prepare(monkeypatch, go_home)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000)
    assert calls == [{"timeout": 300, "tolerance": 2.0}]
    assert not ok and "could not get home" in detail


def test_a_nearby_stand_still_has_to_be_within_home_range(bot, monkeypatch):
    _house_loads_with_a_crafting_table_in_the_anchor(bot)
    bot.pos = (20, 70, 0)

    def go_home(_client, _goal):
        bot.pos = (1, 73, 0)  # on the roof: inside the goal radius, too high for home
        return True

    calls = _walk_and_prepare(monkeypatch, go_home)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000)
    assert calls == [{"timeout": 300, "tolerance": 4.0, "radius": 4}]
    assert not ok and "could not get home" in detail


def test_the_walk_home_routes_around_water_and_restores_it(bot, monkeypatch):
    bot.pos = (20, 70, 0)
    chat, routing = [], []
    real = bot.dispatch

    def dispatch(route, payload):
        if route == "chat":
            chat.append(payload["message"])
        return real(route, payload)

    bot.transport = SimpleNamespace(dispatch=dispatch)

    def go_home(client, _goal):
        routing.append(getattr(client, "_avoiding_water", False))
        bot.pos = (0, 70, 0)
        return True

    calls = _walk_and_prepare(monkeypatch, go_home)
    iron_stockpile.run_supply_trip(bot, state(), now=1000)
    assert calls[-1] == "prepare" and routing == [True]
    assert chat[0].startswith("#set blocksToAvoid ") and "minecraft:water" in chat[0]
    assert chat[-1] == "#set reset blocksToAvoid" and bot._avoiding_water is False


def test_a_trip_starts_by_walking_home_when_the_bot_is_far_away(bot):
    with_ore(bot, 64)
    bot.pos = (500, 70, 500)  # nowhere near the base, so its chunks are unreadable
    visited = []
    real_goto = bot.goto

    def spy(client, x, y, z, **kw):
        visited.append((x, y, z))
        if (x, y, z) == (0, 70, 0):  # the base anchor itself is a house tile
            bot.pos = (x, y, z)
            return True
        return real_goto(client, x, y, z, **kw)

    import baritone_client.common.navigation as nav

    nav.goto = spy
    try:
        ok, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000.0)
    finally:
        nav.goto = real_goto
    assert ok and visited[0] == (0, 70, 0)



def test_a_route_that_lost_its_first_steps_is_entered_at_the_first_intact_step(bot, monkeypatch):
    """Live A1 2026-10-16..20: a pit took the floor from the first four steps
    of a 283-step tunnel; 63 trips refused step 1 and mined nothing."""
    bot.torches = 12
    spine = [[16 + n, 70, 0] for n in range(12)]
    floors = {(16 + n, 69, 0): "minecraft:stone" for n in range(12)}
    for lost in (1, 2, 3, 4):
        floors[(16 + lost, 69, 0)] = "minecraft:air"
    monkeypatch.setattr(iron_stockpile, "_block", lambda _c, x, y, z: floors.get((x, y, z), "minecraft:air"))
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine, "torch_retry": 9000}})
    arrivals, walked = [], []
    def goto(client, x, y, z, **kwargs):
        arrivals.append((x, y, z))
        return bot.goto(client, x, y, z, **kwargs)

    monkeypatch.setattr("baritone_client.common.navigation.goto", goto)
    monkeypatch.setattr(iron_stockpile, "_at_cell", lambda _c, cell: tuple(cell) == arrivals[-1])
    monkeypatch.setattr(tm.TunnelMiner, "descend", lambda miner, route: walked.append(list(route)))
    monkeypatch.setattr(tm.TunnelMiner, "mine", lambda *_a: "no reachable iron")
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: True)
    iron_stockpile.run_supply_trip(bot, st, now=1000)
    assert (21, 70, 0) in arrivals and (16, 70, 0) not in arrivals, "walk to step 5, the first supported step"
    assert walked[0][0] == (21, 70, 0) and len(walked[0]) == 7
    assert st.custom_data[iron_stockpile.KEY]["entrance"] == spine[0], "the surface entrance still anchors the miner"


def test_amethyst_is_banked_as_clutter_before_a_trip():
    """No phase uses amethyst; on A1 2026-12-07 it held 2 of 27 used slots."""
    assert {"minecraft:amethyst_shard", "minecraft:amethyst_block"} <= iron_stockpile.CLUTTER


@pytest.mark.parametrize("wanted, pickaxe, digs", [
    (True, "minecraft:iron_pickaxe", True),
    (False, "minecraft:iron_pickaxe", False),
    (True, "minecraft:stone_pickaxe", False),  # stone gets nothing from gold ore
])
def test_a_trip_digs_gold_for_the_piglin_ward_only_while_it_is_short(bot, monkeypatch, wanted, pickaxe, digs):
    from baritone_client.common import piglin_ward

    bot.pick_id = pickaxe
    spine = [[16 + n, 70, 0] for n in range(3)]
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine}})
    seen = []

    def mine(miner, _goal, _count):
        seen.append(miner.ores)
        if piglin_ward.GOLD_ORES <= miner.ores:
            miner.stats.extra_ores = 2
        bot.raw_iron += 2
        return "quota"

    monkeypatch.setattr(tm.TunnelMiner, "descend", lambda _miner, _spine: None)
    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: True)
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda _c, _s: wanted)
    monkeypatch.setattr(piglin_ward, "stock_ward",
                        lambda _c, _s: "smelted 2 gold" if wanted else "")
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)
    assert ok
    assert (piglin_ward.GOLD_ORES <= seen[0]) is digs
    assert ("dug 2 gold ore" in detail) is digs


# --- an iron pickaxe for the trip (live A1 2026-12-11) --------------------------------
# Only stone pickaxes were ever made. Five of six productive trips ended on the
# pickaxe return reserve after about 40 moves, and gold ore mined with stone
# drops nothing.
PLANKS = {"id": "minecraft:oak_planks", "count": 8}


@pytest.fixture
def crafted(bot, monkeypatch):
    made = []

    def craft(_client, item, count):
        made.append((item, count))
        bot.ingots -= 3
        bot.pick_id, bot.pick_damage = "minecraft:iron_pickaxe", 0  # the fake carries one pickaxe
        return True

    monkeypatch.setattr("baritone_client.common.inventory.craft", craft)
    return made


@pytest.fixture
def home(bot, monkeypatch):
    """Home chests: ``home.planks`` oak planks; banked ingots are ``bot.banked``."""
    fetched = []
    stock = SimpleNamespace(planks=0, fetched=fetched)

    def withdraw(_client, _state, item, wanted, **_k):
        fetched.append(item)
        if item == "minecraft:iron_ingot":
            moved = min(bot.banked, max(0, wanted - bot.ingots))
            bot.banked -= moved
            bot.ingots += moved
        elif item == "minecraft:oak_planks" and stock.planks:
            moved = min(stock.planks, wanted)
            stock.planks -= moved
            bot.extra = bot.extra + [{"id": item, "count": moved}]

    monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers", withdraw)
    return stock


def test_an_iron_pickaxe_is_crafted_when_iron_and_sticks_allow(bot, crafted, home):
    bot.ingots, bot.extra = 7, [PLANKS]
    assert iron_stockpile._ensure_iron_pickaxe(bot, state()) == "crafted an iron pickaxe"
    assert crafted == [("minecraft:iron_pickaxe", 1)] and bot.ingots == 4  # four kept for armour
    assert home.fetched == []


@pytest.mark.parametrize("case", ["six ingots", "no wood anywhere", "already iron"])
def test_no_iron_pickaxe_is_crafted_without_need_or_means(bot, crafted, home, case):
    bot.ingots, bot.extra = 7, [PLANKS]
    if case == "six ingots":
        bot.ingots = 6
    if case == "no wood anywhere":
        bot.extra = []  # crafting would go out to gather wood first
    if case == "already iron":
        bot.pick_id = "minecraft:iron_pickaxe"
    assert iron_stockpile._ensure_iron_pickaxe(bot, state()) == ""
    assert crafted == []


def test_a_spent_iron_pickaxe_is_replaced(bot, crafted, home):
    bot.ingots, bot.extra = 9, [{"id": "minecraft:stick", "count": 2}]
    bot.pick_id, bot.pick_damage = "minecraft:iron_pickaxe", 230  # 20 uses: below the return reserve
    assert iron_stockpile._ensure_iron_pickaxe(bot, state()) == "crafted an iron pickaxe"


# Live A1 2026-12-11: trips set out with 2 ingots, 8-15 raw iron, one stick
# and no planks, while the home chests held about 380 planks.
def test_carried_raw_iron_is_smelted_and_planks_fetched_for_the_pickaxe(bot, crafted, home):
    bot.ingots, bot.raw_iron, bot.extra = 2, 15, [{"id": "minecraft:stick", "count": 1}]
    home.planks = 380
    assert iron_stockpile._ensure_iron_pickaxe(bot, state()) == "crafted an iron pickaxe"
    assert bot.raw_iron == 0 and bot.ingots == 14
    assert home.fetched == ["minecraft:oak_planks"]


def test_banked_ingots_are_fetched_for_the_pickaxe(bot, crafted, home):
    bot.ingots, bot.banked, bot.extra = 3, 10, [PLANKS]
    assert iron_stockpile._ensure_iron_pickaxe(bot, state()) == "crafted an iron pickaxe"
    assert home.fetched == ["minecraft:iron_ingot"]


def test_nothing_is_fetched_when_iron_is_short_everywhere(bot, crafted, home):
    bot.ingots, bot.raw_iron, bot.banked = 2, 3, 1  # 6 in all
    home.planks = 380
    assert iron_stockpile._ensure_iron_pickaxe(bot, state()) == ""
    assert bot.raw_iron == 3  # no furnace visit for a pickaxe it cannot make
    assert home.fetched == [] and crafted == []


def test_the_trip_crafts_the_pickaxe_before_it_sets_out(bot, crafted, home, monkeypatch):
    bot.ingots, bot.extra = 10, [PLANKS]
    spine = [[16 + n, 70, 0] for n in range(3)]
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine}})
    carried = []

    def mine(miner, _goal, _count):
        carried.append(bot.pick_id)
        bot.raw_iron += 2
        return "quota"

    monkeypatch.setattr(tm.TunnelMiner, "descend", lambda _miner, _spine: None)
    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: True)
    ok, _detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)
    assert ok and carried == ["minecraft:iron_pickaxe"]


# --- gold trips (live A1 2026-12-12) -------------------------------------------------
# Gold was dug only on iron trips, which run below LOW_STOCK. The first
# iron-pickaxe trip lifted stock from 26 to 61, and no trip ran again.
@pytest.fixture
def gold(bot, monkeypatch):
    from baritone_client.common import piglin_ward

    bot.pick_id = "minecraft:iron_pickaxe"
    bot.banked, bot.ingots = 40, 21  # iron well stocked
    wanted = SimpleNamespace(gold=True)
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda _c, _s: wanted.gold)
    monkeypatch.setattr(piglin_ward, "stock_ward", lambda _c, _s: "")
    return wanted


def test_a_gold_trip_is_due_with_iron_stocked(bot, gold):
    signals = SimpleNamespace(health=20.0, nearby_hostiles=0)
    assert iron_stockpile.supply_due(bot, state(), signals, now=1000.0)


@pytest.mark.parametrize("case", ["ward not short", "stone pickaxe", "resting", "unsafe"])
def test_no_gold_trip_without_need_means_or_rest(bot, gold, case):
    signals = SimpleNamespace(health=20.0, nearby_hostiles=0)
    st = state()
    if case == "ward not short":
        gold.gold = False
    elif case == "stone pickaxe":
        bot.pick_id = "minecraft:stone_pickaxe"  # gold ore drops nothing to stone
    elif case == "resting":
        st.custom_data[iron_stockpile.KEY] = {"gold_next": 1000.0 + 1.0}
    elif case == "unsafe":
        signals.nearby_hostiles = 1
    assert not iron_stockpile.supply_due(bot, st, signals, now=1000.0)


def _gold_trip(bot, monkeypatch, dug_gold, mined_iron):
    spine = [[16 + n, 70, 0] for n in range(3)]
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine}})
    goals = []

    def mine(miner, goal, _count):
        goals.append(goal)
        miner.stats.extra_ores = dug_gold
        bot.raw_gold = getattr(bot, "raw_gold", 0) + dug_gold
        bot.raw_iron += mined_iron
        if bot.banked >= iron_stockpile.LOW_STOCK:
            assert miner.ores == tm.GOLD_ORES
            assert _count() == bot.raw_gold
        return "deadline"

    monkeypatch.setattr(tm.TunnelMiner, "descend", lambda _miner, _spine: None)
    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: True)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)
    return ok, detail, goals, st.custom_data[iron_stockpile.KEY]


def test_a_gold_trip_targets_only_the_missing_ward_gold_and_then_rests(bot, gold, monkeypatch):
    bot.gold_ingots, bot.raw_gold = 1, 1
    ok, detail, goals, rec = _gold_trip(bot, monkeypatch, dug_gold=8, mined_iron=0)
    assert goals == [9]  # a helmet and a spare, less the carried ingot
    assert "raw gold 1->9 (goal 9)" in detail
    assert ok and "dug 8 gold ore" in detail  # gold alone is a successful trip
    assert rec["gold_next"] == 1000 + iron_stockpile.GOLD_TRIP_REST


def test_a_crafted_helmet_skips_the_long_gold_rest(bot, gold, monkeypatch):
    """Live A1 2026-12-16: a helmet worn out in the Nether waited 95 min for a gold trip."""
    from baritone_client.common import piglin_ward

    monkeypatch.setattr(piglin_ward, "stock_ward",
                        lambda _c, _s: "smelted 9 gold; crafted a golden helmet for piglins")
    bot.gold_ingots, bot.raw_gold = 1, 1
    ok, detail, goals, rec = _gold_trip(bot, monkeypatch, dug_gold=8, mined_iron=0)
    assert ok and goals == [9] and "crafted a golden helmet" in detail
    assert "gold_next" not in rec
    assert rec["gold_retry"] == 1000 + iron_stockpile.SUCCESS_REST


def test_a_gold_trip_that_finds_nothing_is_not_a_success(bot, gold, monkeypatch):
    ok, _detail, _goals, rec = _gold_trip(bot, monkeypatch, dug_gold=0, mined_iron=0)
    assert not ok and "gold_next" not in rec and rec["gold_retry"] == 1600


def test_resume_failed_descent_retries_after_ten_minutes(bot, gold, monkeypatch):
    start = 1000.5
    rec = dict(last_attempt=start, gold_failures=7, gold_retry=start + 600,
               gold_next=start + iron_stockpile.GOLD_TRIP_REST, entrance=[16, 70, 0])
    st = state({iron_stockpile.KEY: rec})
    for now, expected in [(start + 599, False), (start + 600, True)]:
        assert iron_stockpile.gold_trip_due(bot, st, now=now) is expected
        assert iron_stockpile.supply_due(bot, st, now=now) is expected
    assert "gold_next" in rec  # Eligibility checks are read-only.

    clock = SimpleNamespace(time=lambda: start + 600, monotonic=iron_stockpile.time.monotonic)
    monkeypatch.setattr(iron_stockpile, "time", clock)

    def blocked(*_):
        clock.time = lambda: start + 660
        raise tm.MineAbort("blocked while following the tunnel")

    monkeypatch.setattr(tm.TunnelMiner, "descend", blocked)
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _: False)
    ok, _, *_ = iron_stockpile.run_mining_job(bot, st, iron_stockpile.OpportunityKind.GOLD_TRIP, lambda *_: True)
    assert not ok and rec["gold_failures"] == 8
    assert "gold_next" not in rec and rec["gold_retry"] == start + 1260
    assert iron_stockpile.supply_due(bot, st, now=start + 1260)


@pytest.mark.parametrize("changed", [
    {"gold_failures": 0}, {"gold_retry": 1300}, {"last_attempt": 999}, {"last_attempt": None},
])
def test_resume_preserves_unrelated_gold_rest(bot, gold, changed):
    rec = dict(last_attempt=1000, gold_failures=2, gold_retry=1600,
               gold_next=1000 + iron_stockpile.GOLD_TRIP_REST)
    rec.update(changed)
    st = state({iron_stockpile.KEY: rec})
    assert not iron_stockpile.gold_trip_due(bot, st, now=2000)
    assert not iron_stockpile.supply_due(bot, st, now=2000)


def piglin_ward_gold():
    from baritone_client.common.piglin_ward import WARD_GOLD

    return WARD_GOLD


def test_gold_quota_accounts_for_ingots_near_home(bot, gold, monkeypatch):
    monkeypatch.setattr("baritone_client.common.piglin_ward._banked_near_home", lambda *_: 3)
    ok, _, goals, _ = _gold_trip(bot, monkeypatch, dug_gold=2, mined_iron=0)
    assert ok and goals == [2 * piglin_ward_gold() - 3]


def test_an_iron_refill_keeps_its_target_and_sets_no_gold_rest(bot, gold, monkeypatch):
    bot.banked, bot.ingots = 0, 10
    _ok, _detail, goals, rec = _gold_trip(bot, monkeypatch, dug_gold=0, mined_iron=4)
    assert goals == [min(iron_stockpile.MAX_RAW_PER_TRIP, iron_stockpile.TARGET_STOCK - 10)]
    assert "gold_next" not in rec


def test_the_gold_trip_ranks_below_an_iron_refill_and_food(bot, gold):
    signals = SimpleNamespace(health=20.0, nearby_hostiles=0)
    opportunity = iron_stockpile.select_mining_job(bot, state(), signals, 1000)
    assert opportunity is not None and opportunity.score == 175
    assert "golden armour" in opportunity.reason
    assert opportunity.kind is iron_stockpile.OpportunityKind.GOLD_TRIP


def test_iron_does_not_count_as_gold(bot, gold, monkeypatch):
    ok, _, _, rec = _gold_trip(bot, monkeypatch, dug_gold=0, mined_iron=5)
    assert not ok and rec["gold_failures"] == 1 and "next_trip" not in rec


def test_dispatch_refuses_switching_jobs_or_ignoring_rest(bot, gold, monkeypatch):
    monkeypatch.setattr(iron_stockpile, "run_supply_trip", lambda *_a, **_kw: pytest.fail("wrong trip"))
    kind = iron_stockpile.OpportunityKind
    assert not iron_stockpile.run_mining_job(bot, state(), kind.IRON_REFILL, lambda *_: True)[0]
    assert not iron_stockpile.run_mining_job(bot, state(), kind.GOLD_TRIP, lambda *_: False)[0]
    bot.health = 8
    assert not iron_stockpile.run_mining_job(bot, state(), kind.GOLD_TRIP, lambda *_: True)[0]


def test_armor_and_iron_clocks_do_not_block_gold(bot, gold):
    from baritone_client.automator.adaptive_scheduler import AdaptiveScheduler, GameSignals

    st = state({iron_stockpile.KEY: {"next_trip": 2000},
                "adaptive_scheduler": {"opportunities": {"armor_upkeep": {"last_attempt": 995},
                                                         "iron_refill": {"last_attempt": 995}}}})
    scheduler = AdaptiveScheduler(bot, None, st)
    signals = GameSignals(observed=True, entities_observed=True, health=20, food=20, dimension="minecraft:overworld")
    offer = iron_stockpile.select_mining_job(bot, st, signals, 1000, scheduler._cooldown_ready)
    assert offer.kind is iron_stockpile.OpportunityKind.GOLD_TRIP


@pytest.mark.parametrize("problem", ["hostile", "missing_entities", "bad_entities", "rejected_inventory",
                                     "no_weapon", "worn_pickaxe", "unknown_durability"])
def test_dispatch_rechecks_departure_evidence(bot, monkeypatch, problem):
    kind = iron_stockpile.OpportunityKind.IRON_REFILL
    monkeypatch.setattr(iron_stockpile, "run_supply_trip", lambda *_a, **_kw: pytest.fail("unsafe departure"))
    if problem == "hostile":
        bot.entities = [{"type": "minecraft:zombie", "distance": 4.0}]
    elif problem == "missing_entities":
        bot.entity_error = True
    elif problem == "bad_entities":
        bot.entity_response = {"success": False, "entities": []}
    elif problem == "rejected_inventory":
        bot.transport.dispatch = lambda r, p: dict(bot.dispatch(r, p), success=False) if r == "get_inventory" else bot.dispatch(r, p)
    elif problem == "no_weapon":
        bot.armed = False
    else:
        bot.pick_damage = 130 if problem == "worn_pickaxe" else None
    assert not iron_stockpile.run_mining_job(bot, state(), kind, lambda *_: True)[0]


def test_supply_chest_banking_respects_player_allocation(bot, monkeypatch):
    rows = [dict(x=2, y=70, z=2, dimension="minecraft:overworld", metadata_json={"player_owned": True})]
    monkeypatch.setattr("baritone_client.common.storage_catalog.catalog_for",
                        lambda *_a: SimpleNamespace(list_containers=lambda: rows))
    bot.ingots, bot.used_slots = 50, 29
    assert iron_stockpile._bank(bot, state()) == iron_stockpile._make_room(bot, state()) == 0
    assert not bot.deposits



@pytest.fixture(autouse=True)
def no_incidental_ores(monkeypatch):
    """Trips here are about iron and gold; incidental ore is opted into per test."""
    from baritone_client.common import incidental_ores

    monkeypatch.setattr(incidental_ores, "wanted_ores", lambda _c, _s, iron_tier: frozenset())


@pytest.mark.parametrize("pickaxe", ["minecraft:iron_pickaxe", "minecraft:stone_pickaxe"])
def test_a_trip_digs_wanted_ore_it_passes_and_says_so(bot, monkeypatch, pickaxe):
    """Live A1 2026-12-13: no lapis anywhere, so no enchanting-table roll was possible."""
    from baritone_client.common import incidental_ores, piglin_ward

    bot.pick_id = pickaxe
    spine = [[16 + n, 70, 0] for n in range(3)]
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine}})
    seen, asked = [], []
    lapis = incidental_ores.WANTS["lapis"].ores

    def mine(miner, _goal, _count):
        seen.append(miner.ores)
        if lapis <= miner.ores:
            miner.stats.ores_dug["minecraft:lapis_ore"] = 3
        bot.raw_iron += 2
        return "quota"

    monkeypatch.setattr(tm.TunnelMiner, "descend", lambda _miner, _spine: None)
    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: True)
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda _c, _s: False)
    monkeypatch.setattr(incidental_ores, "wanted_ores",
                        lambda _c, _s, iron_tier: asked.append(iron_tier) or lapis)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)
    assert ok and lapis <= seen[0] and "dug 3 lapis ore" in detail
    assert asked == [pickaxe == "minecraft:iron_pickaxe"], "diamond/emerald only with an iron-tier pickaxe"
    assert not piglin_ward.GOLD_ORES & seen[0]

@pytest.mark.parametrize("start", [6, 11, 12])
def test_mining_tops_up_below_target_and_rechecks_next_trip(bot, monkeypatch, start):
    bot.torches = start
    requests, events = [], []

    def refill(client, state, wanted, anchor):
        requests.append(wanted)
        client.torches = wanted

    monkeypatch.setattr("baritone_client.automator.base_lighting.ensure_torches", refill)
    monkeypatch.setattr("baritone_client.observability.emit_diagnostic",
                        lambda event, **fields: events.append(fields) if event == "mining_torches" else None)
    st = state()
    iron_stockpile.run_supply_trip(bot, st, now=1000.0)
    assert events[0]["before"] == start and events[0]["after"] == 12
    assert events[0]["attempted"] == (start < 12)
    assert events[0]["retry_at"] is None
    bot.pos, bot.torches = ENTRANCE, 6
    iron_stockpile.run_supply_trip(bot, st, now=2000.0)
    assert requests == ([12, 12] if start < 12 else [12])


def test_a_defence_abort_on_the_entrance_approach_walks_again(bot, monkeypatch):
    """Live A1 2026-12-15: every 'could not reach the mine entrance' followed a DEFENSE line."""
    with_ore(bot, 64)
    real_goto, approaches = bot.goto, []
    monkeypatch.setattr("baritone_client.common.defence_walks._settle", lambda *_a: True)

    def interrupted(client, x, y, z, **kwargs):
        if kwargs.get("tolerance") == 0.8 and not approaches:
            approaches.append((x, y, z))
            client._last_navigation_outcome = "defense_abort"
            return False
        return real_goto(client, x, y, z, **kwargs)

    monkeypatch.setattr("baritone_client.common.navigation.goto", interrupted)
    ok, detail, *_ = iron_stockpile.run_supply_trip(bot, state(), now=1000.0)
    assert approaches and ok and "mined" in detail


def test_long_productive_trip_starts_rest_after_return(bot, monkeypatch):
    with_ore(bot, 64)
    st = state()
    monkeypatch.setattr(iron_stockpile.time, "time", lambda: 4000 if getattr(bot, "smelt_later", False) else 1000)
    assert iron_stockpile.run_supply_trip(bot, st)[0]
    rec = st.custom_data[iron_stockpile.KEY]
    assert rec["last_attempt"] == 1000
    assert rec["next_trip"] == 4000 + iron_stockpile.SUCCESS_REST
