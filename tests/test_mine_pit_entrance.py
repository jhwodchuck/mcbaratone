"""A fresh descent from an entrance left on the rim of an open pit starts on
the pit's floor, because the open pit below reads as a cave to the planner.

Live A1 2026-12-12: the ground around the mine entrance had been dug out into
a pit six blocks deep, open to the sky, leaving the entrance on a one-block
bridge. The fresh descent made no move: "no safe route". Placeholder
coordinates only.
"""

import pytest

from baritone_client.automator import iron_stockpile
from baritone_client.common import tunnel_miner as tm
from baritone_client.common import tunnel_planner as tp
from tests.test_iron_stockpile import bot, state, with_ore  # noqa: F401  (fixture)
from tests.test_tunnel_miner import ENTRANCE

COBBLE, STONE, WATER = "minecraft:cobblestone", "minecraft:stone", "minecraft:water"
PIT_FLOOR_Y = 63  # solid floor; the pit's feet cells are one above it


def _dig_pit(blocks, *, top=69, bottom=PIT_FLOOR_Y + 1, span=4):
    """Dig an open pit around the entrance, leaving it on a one-block bridge."""
    ex, _ey, ez = ENTRANCE
    for x in range(ex - span, ex + span + 1):
        for z in range(ez - span, ez + span + 1):
            for y in range(bottom, top + 1):
                blocks.pop((x, y, z), None)
    blocks[(ex, top, ez)] = COBBLE


def _flat(extent=12, surface=69, bottom=50):
    return {(x, y, z): STONE for x in range(-extent, extent + 1) for z in range(-extent, extent + 1)
            for y in range(bottom, surface + 1)}


def _view(blocks, center=ENTRANCE, radius=tp.PIT_VIEW_RADIUS):
    return tp.View(blocks, center, radius)


# -- finding the floor ---------------------------------------------------------
def test_the_floor_of_an_open_pit_beside_the_entrance_is_found():
    blocks = _flat()
    _dig_pit(blocks)

    floor = tp.pit_floor(_view(blocks), ENTRANCE)

    assert floor[1] == PIT_FLOOR_Y + 1, "the lowest open floor"
    # The cells next to the bridge have it over a neighbour, so the nearest
    # open floor is two steps away.
    assert abs(floor[0] - ENTRANCE[0]) + abs(floor[2] - ENTRANCE[2]) == 2, "then the nearest"


def test_a_one_wide_shaft_is_not_a_pit_floor():
    blocks = _flat()
    _dig_pit(blocks)
    for y in range(PIT_FLOOR_Y - 3, PIT_FLOOR_Y + 1):
        blocks.pop((-2, y, -2))  # an old stair hole sunk into the pit floor

    floor = tp.pit_floor(_view(blocks), ENTRANCE)

    assert floor[1] == PIT_FLOOR_Y + 1, "the open floor, not the bottom of the shaft"
    lone = _flat()
    for y in range(PIT_FLOOR_Y + 1, 70):
        lone.pop((2, y, 0))
    assert tp.pit_floor(_view(lone), ENTRANCE) is None


def test_plain_ground_has_no_pit():
    assert tp.pit_floor(_view(_flat()), ENTRANCE) is None


def test_a_cave_under_rock_is_not_a_pit():
    blocks = _flat()
    for x in range(-3, 4):
        for z in range(-3, 4):
            for y in range(PIT_FLOOR_Y + 1, 67):
                blocks.pop((x, y, z))  # a hollow sealed under three blocks of rock

    assert tp.pit_floor(_view(blocks), ENTRANCE) is None


def test_a_pit_floor_beside_water_is_skipped():
    blocks = _flat()
    _dig_pit(blocks)
    for x in range(-4, 5, 2):  # every other row of the floor itself is water
        for z in range(-4, 5):
            blocks[(x, PIT_FLOOR_Y, z)] = WATER

    assert tp.pit_floor(_view(blocks), ENTRANCE) is None, "every dry floor has water beside it"


def test_the_lowest_floor_wins_over_a_nearer_shelf():
    blocks = _flat()
    _dig_pit(blocks)
    for x in range(1, 5):  # the east half is a shelf two blocks higher
        for z in range(-4, 5):
            blocks[(x, PIT_FLOOR_Y + 1, z)] = blocks[(x, PIT_FLOOR_Y + 2, z)] = STONE

    floor = tp.pit_floor(_view(blocks), ENTRANCE)

    assert floor[1] == PIT_FLOOR_Y + 1 and floor[0] < 1


@pytest.mark.parametrize("depth", [6, tp.PIT_DEPTH])
def test_a_pit_down_to_the_limit_is_used(depth):
    blocks = _flat(bottom=40)
    _dig_pit(blocks, bottom=ENTRANCE[1] - depth)

    assert tp.pit_floor(_view(blocks), ENTRANCE)[1] == ENTRANCE[1] - depth


def test_a_pit_deeper_than_the_limit_is_left_alone():
    blocks = _flat(bottom=40)
    _dig_pit(blocks, bottom=ENTRANCE[1] - tp.PIT_DEPTH - 1)

    assert tp.pit_floor(_view(blocks), ENTRANCE) is None


def test_the_planner_refuses_every_way_down_from_the_rim_but_plans_from_the_floor():
    blocks = _flat(bottom=40)
    _dig_pit(blocks)
    target = (8, 50, 6)

    def first_plan(start):
        own, surface = tm.own_cells_of([start]), start[1]
        for steps, prefer_z in ((tm.PLAN_MOVES, False), (tm.PLAN_MOVES, True), (3, False)):
            waypoint = tp.coarse_waypoint(start, target, steps, prefer_z=prefer_z)
            path = tp.plan(_view(blocks, start, tm.VIEW_RADIUS), start, {waypoint}, own, surface)
            if path:
                return path
        return None

    assert first_plan(ENTRANCE) is None, "the open pit reads as a cave from the rim"
    floor = tp.pit_floor(_view(blocks), ENTRANCE)
    path = first_plan(floor)
    assert path and path[-1].to[1] < floor[1]


# -- the trip ------------------------------------------------------------------
def test_a_fresh_descent_moves_its_entrance_onto_the_pit_floor_and_mines(bot, capsys):  # noqa: F811
    bot.torches = 12
    _dig_pit(bot.blocks)
    with_ore(bot, 16, origin=(6, 50, 3))
    st = state({iron_stockpile.KEY: {"entrance": list(ENTRANCE), "spine": [list(ENTRANCE)],
                                     "torch_retry": 9000}})

    _ok, detail, *_ = iron_stockpile.run_supply_trip(bot, st, now=1000)

    rec = st.custom_data[iron_stockpile.KEY]
    floor = tuple(rec["entrance"])
    assert floor[1] == PIT_FLOOR_Y + 1 and rec["entrance_moves"] == 1
    assert rec["spine"][0] == list(floor), "the saved route starts on the pit floor"
    assert "no safe route" not in detail and "0 tunnel moves" not in detail
    assert bot.raw_iron + bot.ingots + bot.banked > 0
    assert "rim of an open pit" in capsys.readouterr().out


def _stub_descent(bot, monkeypatch, goto_ok=True):  # noqa: F811
    seen = {}

    def goto(_client, x, y, z, **kwargs):
        if (x, y, z) != ENTRANCE and not goto_ok:
            return False
        return bot.goto(_client, x, y, z, **kwargs)

    def descend(miner, route):
        seen.update(route=list(route), surface=miner.surface_y)

    monkeypatch.setattr("baritone_client.common.navigation.goto", goto)
    monkeypatch.setattr(tm.TunnelMiner, "descend", descend)
    monkeypatch.setattr(tm.TunnelMiner, "mine", lambda *_a: "no reachable iron")
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda _miner: True)
    return seen


def test_the_miner_is_anchored_at_the_pit_floor(bot, monkeypatch):  # noqa: F811
    bot.torches = 12
    _dig_pit(bot.blocks)
    st = state({iron_stockpile.KEY: {"entrance": list(ENTRANCE), "spine": [list(ENTRANCE)],
                                     "torch_retry": 9000}})
    seen = _stub_descent(bot, monkeypatch)

    iron_stockpile.run_supply_trip(bot, st, now=1000)

    floor = tuple(st.custom_data[iron_stockpile.KEY]["entrance"])
    assert seen == {"route": [floor], "surface": floor[1]}


def test_when_the_floor_cannot_be_reached_the_entrance_stays(bot, monkeypatch):  # noqa: F811
    bot.torches = 12
    _dig_pit(bot.blocks)
    st = state({iron_stockpile.KEY: {"entrance": list(ENTRANCE), "spine": [list(ENTRANCE)],
                                     "torch_retry": 9000}})
    seen = _stub_descent(bot, monkeypatch, goto_ok=False)

    iron_stockpile.run_supply_trip(bot, st, now=1000)

    rec = st.custom_data[iron_stockpile.KEY]
    assert rec["entrance"] == list(ENTRANCE) and "entrance_moves" not in rec
    assert seen["route"] == [ENTRANCE]


@pytest.mark.parametrize("pit", [False, True])
def test_a_saved_route_from_the_entrance_is_never_moved(bot, monkeypatch, pit):  # noqa: F811
    bot.torches = 12
    if pit:
        _dig_pit(bot.blocks)
    route = [list(ENTRANCE), [1, 70, 0], [2, 70, 0]]
    st = state({iron_stockpile.KEY: {"entrance": list(ENTRANCE), "spine": route, "torch_retry": 9000}})
    monkeypatch.setattr(iron_stockpile, "_block", lambda _c, x, y, z: STONE if y < 70 else "minecraft:air")
    seen = _stub_descent(bot, monkeypatch)

    iron_stockpile.run_supply_trip(bot, st, now=1000)

    assert st.custom_data[iron_stockpile.KEY]["entrance"] == list(ENTRANCE)
    assert seen["route"][0] == ENTRANCE
