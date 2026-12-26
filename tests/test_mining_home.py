"""A spherical home goal must not strand the next mining trip on a roof."""

import pytest

from baritone_client.automator import iron_stockpile as mine, mining_home
from tests.test_iron_stockpile import bot, state


@pytest.fixture
def roof(bot, monkeypatch):
    bot.pos = (0, 74, 0)
    bot.state_extra.update(is_on_ground=True, path_calculating=False)
    bot.blocks[(0, 71, 0)] = "minecraft:crafting_table"
    bot.blocks[(0, 73, 0)] = "minecraft:oak_planks"
    bot.walks = []

    def walk(client, x, y, z, **kwargs):
        target = (x, y, z)
        bot.walks.append(target)
        assert client._avoiding_water
        if "radius" in kwargs:
            assert target == (0, 70, 0)
            return True  # The existing roof already satisfies GoalNear.
        assert kwargs["tolerance"] < 1 and callable(kwargs["route_guard"])
        assert client._protected_surface_work and client._below_home_egress_after == float("inf")
        return bot.goto(client, *target)

    monkeypatch.setattr("baritone_client.common.navigation.goto", walk)
    return bot


def test_prepare_after_exact_ground_arrival(roof, monkeypatch):
    positions = []
    monkeypatch.setattr("baritone_client.automator.iron_preparation.prepare_iron_inventory",
                        lambda client, st: positions.append(client.pos) or "verified preparation")
    _, detail, *_ = mine.run_supply_trip(roof, state(), now=123)
    assert detail == "verified preparation"
    assert positions == [(0, 70, 4)] and roof.walks == [(0, 70, 0), (0, 70, 4)]
    assert not roof._avoiding_water and not roof.dug
    assert roof._protected_surface_work is None and roof._below_home_egress_after == 0


def test_blocked_or_unsafe_ground_skipped(roof):
    roof.blocks[(0, 69, 4)] = "minecraft:powder_snow"
    roof.blocks[(0, 70, -4)] = "minecraft:void_air"
    roof.blocks[(4, 71, 0)] = "minecraft:oak_planks"
    roof.blocks[(-4, 69, 0)] = "minecraft:water"
    assert mine._walk_home(roof, (0, 70, 0))
    assert roof.walks == [(0, 70, 0), (0, 70, 1)]


@pytest.mark.parametrize("case", ["survival", "unobserved", "below", "moving", "danger", "not_grounded"])
def test_unsafe_positions_never_start_an_extra_walk(roof, case):
    if case == "survival":
        roof._last_navigation_survival_abort = True
    if case == "unobserved":
        roof.state_error = True
    if case == "below":
        roof.pos = (0, 66, 0)
    if case == "moving":
        roof.pathing = True
    if case == "danger":
        roof.health = 4
    if case == "not_grounded":
        roof.state_extra["is_on_ground"] = False
    assert not mine._walk_home(roof, (0, 70, 0))
    assert roof.walks == [(0, 70, 0)]


@pytest.mark.parametrize("case", ["stalled", "defense_abort", "false_success", "changed_floor"])
def test_floor_attempts_are_bounded_and_checked(roof, monkeypatch, case):
    def attempt(client, target, distance):
        roof.walks.append(target)
        client._last_navigation_outcome = case
        if case == "changed_floor":
            client.pos = target
            x, y, z = target
            client.blocks[x, y - 1, z] = "minecraft:air"
        return case in ("false_success", "changed_floor")

    monkeypatch.setattr(mining_home, "_walk_to_stand", attempt)
    assert not mine._walk_home(roof, (0, 70, 0))
    assert len(roof.walks) == (3 if case == "stalled" else 2)


@pytest.mark.parametrize("count", [mine.MIN_TORCHES, mine.MIN_TORCHES + 1, mine.WANT_TORCHES])
def test_restock_at_path_lighting_reserve_once_per_retry(bot, monkeypatch, count):
    bot.torches = count
    calls = []
    monkeypatch.setattr("baritone_client.automator.base_lighting.ensure_torches",
                        lambda c, st, amount, origin: calls.append(amount))
    monkeypatch.setattr(mine, "choose_entrance", lambda *_: None)
    st = state()
    for now in (1000, 1100):
        mine.run_supply_trip(bot, st, now=now)
    assert calls == ([mine.WANT_TORCHES] if count < mine.WANT_TORCHES else [])
