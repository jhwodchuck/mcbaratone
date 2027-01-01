"""A village return that starts inside a cave must climb, never walk deeper or hold forever."""
from types import SimpleNamespace

import pytest

from baritone_client.automator import village_return as climb
from baritone_client.automator import village_trading as trading
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_village_trading import DEST, HOME, location, pos, run  # noqa: F401

CAVE = (20, HOME[1] - 49, 25)
GROUND = HOME[1] - 5


@pytest.fixture
def cave(run, monkeypatch):  # noqa: F811
    """The simulated trip with solid rock from y=GROUND down, and a player below it."""
    client, state, bridge, events = run
    bridge.loc, bridge.roof, bridge.legs = CAVE, True, []
    dispatch = bridge.dispatch

    def world(route, p, **kw):
        if route == "get_block":
            solid = bridge.roof and p["y"] < GROUND
            return dict(id="minecraft:stone" if solid else "minecraft:air", loaded=True)
        return dispatch(route, p, **kw)

    def leg(client, home, bounds):
        bridge.legs.append(bridge.loc)
        x, y, z = bridge.loc
        bridge.loc = (x, min(y + 5, GROUND), z)
        return bridge.loc[1] == GROUND

    bridge.dispatch = world
    monkeypatch.setattr(climb.pearl_egress, "recover_to_surface", leg)
    monkeypatch.setattr(climb, "wall_bounds", lambda _: (-9, -9, 9, 9, HOME[1]))
    monkeypatch.setattr(climb, "emit_diagnostic", lambda event, **kw: events.append(dict(event=event, **kw)))
    state.custom_data[trading.KEY] = dict(
        world="world", merchants={}, visits=[],
        trip=dict(home=list(HOME), destination=list(DEST), spent=0, trades=0, route=[], reconcile=False,
                  pearls=0, emeralds=12, cleanup_attempted=True))
    return client, state, bridge, events


def turn(client, state):
    with pytest.raises(PacingHoldRequired) as held:
        trading.resume(client, state)
    return str(held.value)


def test_return_from_below_the_old_limit_reaches_home(cave):
    client, state, bridge, events = cave
    for turns in range(1, 30):
        turn(client, state)
        if "trip" not in state.custom_data[trading.KEY]:
            break
    assert bridge.loc == HOME and turns < 15
    assert events[-1]["stage"] == "home" and events[-1]["returned"] is True
    # A small depth is not the surface: climb all the way to the landing.
    assert bridge.legs[-1][1] > HOME[1] - climb.DEEP


@pytest.mark.parametrize("roof", [True, False])
def test_only_a_confirmed_landing_ends_the_climb(cave, monkeypatch, roof):
    """A shaft can be open to the sky and still two blocks too deep to walk out of."""
    client, state, bridge, _ = cave
    monkeypatch.setattr(trading.navigation, "goto_xz", lambda *a, **kw: pytest.fail("walked out of a shaft"))
    monkeypatch.setattr(climb.pearl_egress, "recover_to_surface", lambda *a: bridge.legs.append(bridge.loc))
    turn(client, state)
    bridge.roof = roof
    for depth in (30, 6):
        bridge.loc = (45, HOME[1] - depth, 0)
        turn(client, state)
    assert len(bridge.legs) == 3


def test_refused_climb_gives_the_guarded_walk_a_turn(cave, monkeypatch):
    client, state, bridge, _ = cave
    walks = []

    def walk(client, x, z, route_guard, **kw):
        walks.append(len(bridge.legs))
        live = bridge.dispatch("get_state", {})
        px, py, pz = bridge.loc
        assert route_guard(live)
        assert not route_guard(dict(live, block_position=pos((px, py - 1, pz))))
        return False

    monkeypatch.setattr(trading.navigation, "goto_xz", walk)
    monkeypatch.setattr(climb.pearl_egress, "recover_to_surface", lambda *a: bridge.legs.append(1))
    for _ in range(2 * climb.REFUSALS + 2):
        turn(client, state)
    assert bridge.loc == CAVE and walks == [climb.REFUSALS, 2 * climb.REFUSALS]
    assert state.custom_data[trading.KEY]["trip"]["climbing"] is True


def test_open_order_keeps_its_village_available(cave):
    client, state, bridge, _ = cave
    book = state.custom_data[trading.KEY]
    book["pending"] = dict(villager="adult")
    turn(client, state)
    assert book["trip"]["climbing"] is True and book["visits"] == []


def test_unreadable_player_holds_the_return_instead_of_ending_the_run(cave):
    client, state, bridge, _ = cave

    def broken(route, p, **kw):
        raise RuntimeError("bridge timeout")

    bridge.dispatch = broken
    assert turn(client, state) == "village return pending"
    assert "tries" not in state.custom_data[trading.KEY]["trip"]


def test_village_behind_a_cave_is_left_alone(cave):
    client, state, bridge, _ = cave
    turn(client, state)
    turn(client, state)
    book = state.custom_data[trading.KEY]
    assert len(book["visits"]) == 1
    soon = climb.time.time() + 3600

    def pick(now):
        return trading._destination([location(DEST)], HOME, dict(book, merchants={}), bridge.counts, now)

    assert pick(soon) is None and pick(soon + climb.AVOID) == DEST


def test_climb_state_ends_at_home_or_out_of_reach(cave, monkeypatch):
    client, state, bridge, _ = cave
    monkeypatch.setattr(climb.pearl_egress, "recover_to_surface", lambda *a: pytest.fail("climb"))
    for spot in (HOME, (200, HOME[1] - 20, 0)):
        book = dict(visits=[], trip=dict(climbing=True, destination=DEST))
        bridge.loc = spot
        climb.climb_out(client, state, book, HOME)
        assert "climbing" not in book["trip"]


def test_far_cave_keeps_retracing_the_recorded_stops(cave, monkeypatch):
    client, state, bridge, _ = cave
    monkeypatch.setattr(climb.pearl_egress, "recover_to_surface", lambda *a: pytest.fail("climb"))
    state.custom_data[trading.KEY]["trip"].update(route=[[70, HOME[1], 0]], tries=climb.TRIES)
    bridge.loc = (150, HOME[1] - 20, 0)
    goals = []
    monkeypatch.setattr(trading.navigation, "goto_xz", lambda c, x, z, **kw: goals.append((x, z)))
    for _ in range(3):  # too far out for ordinary recovery, so never released here
        assert turn(client, state) == "village return pending"
    assert len(goals) == 3


def test_low_open_ground_is_walked_not_dug(cave):
    client, state, bridge, _ = cave
    bridge.roof = False
    bridge.loc = (100, HOME[1] - 18, 0)
    turn(client, state)
    assert bridge.loc == HOME and not bridge.legs


@pytest.mark.parametrize("block,buried", [
    ("oak_leaves", False), ("water", False), ("cobblestone", False), ("oak_planks", False),
    ("stone", True), ("andesite", True)])
def test_only_real_rock_overhead_is_a_cave(block, buried):
    def client(solid):
        ids = {True: f"minecraft:{block}", False: "minecraft:air"}
        return SimpleNamespace(transport=SimpleNamespace(
            dispatch=lambda route, p, **kw: dict(id=ids[solid(p["y"])])))

    assert climb.buried(client(lambda y: True), CAVE, HOME) is buried
    assert not climb.buried(client(lambda y: y == CAVE[1] + 4), CAVE, HOME)  # one bridge


def test_hopeless_return_releases_all_other_work(cave, monkeypatch):
    client, state, bridge, events = cave
    monkeypatch.setattr(climb.pearl_egress, "recover_to_surface", lambda *a: False)
    monkeypatch.setattr(trading.navigation, "goto_xz", lambda *a, **kw: False)
    book = state.custom_data[trading.KEY]
    book["pending"] = dict(villager="adult")
    for _ in range(climb.TRIES):
        assert turn(client, state) == "village return pending"
    assert turn(client, state) == "village return released"
    assert "trip" not in book and "pending" in book and book["retry_at"] > 0
    assert events[-1]["stage"] == "release" and events[-1]["returned"] is False
    trading.resume(client, state)  # nothing left to hold for


@pytest.mark.parametrize("home,dest,y,allowed", [
    (80, 84, 56, True), (80, 84, 55, False),  # sea level country: only caves lie lower
    (80, 48, 41, True), (80, 48, 39, False),  # a low village keeps the old limit
    (140, 140, 100, True), (140, 140, 99, False),  # so does mountain country
])
def test_outward_leg_stops_early_in_a_cave(run, home, dest, y, allowed):  # noqa: F811
    client, state, bridge, _ = run
    book = dict(world="world", trip=dict(home=(0, home, 0), destination=(160, dest, 0)))
    live = dict(bridge.dispatch("get_state", {}), block_position=pos((30, y, 0)))
    assert trading._route(state, book, live, False) is allowed
    assert trading._route(state, book, live, True, (0, home, 0)) is allowed
    assert trading._route(state, book, live, True, (30, y, 0))


@pytest.mark.parametrize("spot", [(30, HOME[1] - 60, 0), (900, HOME[1], 0)])
def test_return_is_never_refused_where_the_player_stands(run, spot):  # noqa: F811
    client, state, bridge, _ = run
    book = dict(world="world", trip=dict(home=HOME, destination=DEST))
    live = dict(bridge.dispatch("get_state", {}), block_position=pos(spot))
    assert trading._route(state, book, live, True, spot)
    deeper = dict(live, block_position=pos((spot[0] + 1, spot[1] - (spot[1] < HOME[1]), 0)))
    assert not trading._route(state, book, deeper, True, spot)
