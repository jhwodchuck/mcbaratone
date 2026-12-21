"""A saved mine route always starts at the surface entrance, and the walk out
starts in daylight.

Placeholder coordinates only.
"""

from types import SimpleNamespace

import pytest

from baritone_client.automator import iron_stockpile
from baritone_client.automator.mining_checkpoint import checkpoint_progress
from baritone_client.common import tunnel_miner as tm
from baritone_client.common.tunnel_planner import Move
from tests.test_iron_stockpile import bot, state  # noqa: F401  (fixture)
from tests.test_tunnel_miner import ENTRANCE


def _line(n, start=(0, 70, 0)):
    x, y, z = start
    return [(x + i, y, z) for i in range(n)]


# -- what is kept between trips ----------------------------------------------
def test_a_long_route_keeps_its_entrance_and_drops_the_far_end():
    trail = _line(tm.MAX_TRAIL + 50)

    kept = tm.saved_route(trail)

    assert kept[0] == list(trail[0]) and len(kept) == tm.MAX_TRAIL
    assert kept[-1] == list(trail[tm.MAX_TRAIL - 1])


def test_the_mid_trip_checkpoint_keeps_the_entrance_too(monkeypatch):
    monkeypatch.setattr("baritone_client.common.inventory.get_inventory", lambda _c: {})
    record, trail = {}, _line(tm.MAX_TRAIL + 50)
    st = SimpleNamespace(save_checkpoint=lambda _inventory: None)
    save = checkpoint_progress(SimpleNamespace(), st, record, interval=0.0)

    save(trail)

    assert record["spine"][0] == list(trail[0]) and len(record["spine"]) == tm.MAX_TRAIL


def test_a_trip_never_trims_its_way_back_while_underground(bot, monkeypatch):  # noqa: F811
    trail = _line(tm.MAX_TRAIL, start=(-tm.MAX_TRAIL + 1, 70, 0))  # ends at the bot
    miner = tm.TunnelMiner(bot, surface_y=70, deadline=1e12, spine=trail, entrance=trail[0])
    for name in ("equip", "dig", "torch", "_note_progress"):
        monkeypatch.setattr(miner, name, lambda *_a, **_k: None)
    monkeypatch.setattr(miner, "step", lambda cell: setattr(bot, "pos", cell))

    miner.advance(Move(frm=ENTRANCE, to=(1, 70, 0), required=(), dig=()))

    assert miner.trail[0] == trail[0], "retreat needs the whole way back to the entrance"
    assert miner.trail[-1] == (1, 70, 0) and len(miner.trail) == tm.MAX_TRAIL + 1


# -- where a trip starts ------------------------------------------------------
def _stub_trip(bot, monkeypatch, floors=None):  # noqa: F811
    arrivals, walked = [], []

    def goto(client, x, y, z, **kwargs):
        arrivals.append((x, y, z))
        return bot.goto(client, x, y, z, **kwargs)

    if floors is not None:
        monkeypatch.setattr(iron_stockpile, "_block", lambda _c, x, y, z: floors.get((x, y, z), "minecraft:air"))
    monkeypatch.setattr("baritone_client.common.navigation.goto", goto)
    monkeypatch.setattr(iron_stockpile, "_at_cell", lambda _c, cell: tuple(cell) == arrivals[-1])
    monkeypatch.setattr(tm.TunnelMiner, "descend", lambda miner, route: walked.append(list(route)))
    monkeypatch.setattr(tm.TunnelMiner, "mine", lambda *_a: "no reachable iron")
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: True)
    return arrivals, walked


def test_a_route_that_starts_underground_is_replaced_by_a_fresh_descent(bot, monkeypatch, capsys):  # noqa: F811
    """Live A1 2026-12-12: the saved route began 12 blocks down and 37 m from
    the entrance; three trips walked overland at night and were driven back."""
    bot.torches = 12
    underground = [[5 + n, 58, 0] for n in range(30)]
    st = state({iron_stockpile.KEY: {"entrance": list(ENTRANCE), "spine": underground, "torch_retry": 9000}})
    arrivals, walked = _stub_trip(bot, monkeypatch)

    iron_stockpile.run_supply_trip(bot, st, now=1000)

    rec = st.custom_data[iron_stockpile.KEY]
    assert arrivals[0] == ENTRANCE and (5, 58, 0) not in arrivals
    assert walked == [[ENTRANCE]]
    assert rec["route_resets"] == 1 and rec["spine"][0] == list(ENTRANCE)
    assert "not the entrance" in capsys.readouterr().out


def test_a_route_from_the_entrance_is_walked_as_saved(bot, monkeypatch):  # noqa: F811
    bot.torches = 12
    route = [list(ENTRANCE)] + [[n, 70 - n, 0] for n in range(1, 8)]
    st = state({iron_stockpile.KEY: {"entrance": list(ENTRANCE), "spine": route, "torch_retry": 9000}})
    _arrivals, walked = _stub_trip(bot, monkeypatch, floors={
        (x, y - 1, z): "minecraft:stone" for x, y, z in route})

    iron_stockpile.run_supply_trip(bot, st, now=1000)

    assert walked == [[tuple(cell) for cell in route]]
    assert "route_resets" not in st.custom_data[iron_stockpile.KEY]


def test_skipping_a_broken_first_step_still_saves_the_route_from_the_entrance(bot, monkeypatch):  # noqa: F811
    bot.torches = 12
    spine = [[16 + n, 70, 0] for n in range(12)]
    floors = {(16 + n, 69, 0): "minecraft:stone" for n in range(12)}
    for lost in (1, 2, 3, 4):
        floors[(16 + lost, 69, 0)] = "minecraft:air"
    st = state({iron_stockpile.KEY: {"entrance": spine[0], "spine": spine, "torch_retry": 9000}})
    arrivals, walked = _stub_trip(bot, monkeypatch, floors=floors)
    protected = []
    original = tm.TunnelMiner.protect_floors

    def protect(miner, route):
        protected.extend(map(list, route))
        original(miner, route)

    monkeypatch.setattr(tm.TunnelMiner, "protect_floors", protect)
    iron_stockpile.run_supply_trip(bot, st, now=1000)

    assert protected == spine
    assert arrivals[0] == (21, 70, 0) and walked[0][0] == (21, 70, 0)
    assert st.custom_data[iron_stockpile.KEY]["spine"] == spine, "the skipped steps stay in the saved route"


# -- when a trip may leave ----------------------------------------------------
@pytest.mark.parametrize("clock,offered", [
    (None, True),                  # an unknown clock keeps the old behaviour
    (6000, True),                  # noon
    (11999, True),
    (12000, False),                # dusk: mobs start to spawn in the open
    (18000, False),                # midnight
    (24000 * 3 + 13000, False),    # a later night
    (24000 * 3 + 500, True),       # a later morning
    ("18000", True),               # a malformed clock is unknown, not night
])
def test_a_mining_trip_is_offered_only_in_daylight(bot, monkeypatch, clock, offered):  # noqa: F811
    if clock is not None:
        bot.state_extra = {"world_time": clock}
    signals = SimpleNamespace(health=20.0, nearby_hostiles=0)

    assert iron_stockpile.supply_due(bot, state(), signals, now=1000.0) is offered


def test_a_trip_offered_by_day_is_not_dispatched_after_dusk(bot):  # noqa: F811
    st = state()
    assert iron_stockpile.supply_due(bot, st, SimpleNamespace(health=20.0, nearby_hostiles=0), now=1000.0)
    bot.state_extra = {"world_time": 13000}

    ok, detail, *_ = iron_stockpile.run_mining_job(
        bot, st, iron_stockpile.OpportunityKind.IRON_REFILL, None)

    assert not ok and "unsafe or unverified" in detail
    assert bot.dug == [] and bot.pos == ENTRANCE
