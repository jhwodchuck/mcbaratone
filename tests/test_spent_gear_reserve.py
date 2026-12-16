"""Expedition cleanup keeps serviceable gear while recovering worn tools."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import gear_recycling as gear, goal_reservations, spent_gear
from baritone_client.automator.state_manager import Phase
from baritone_client.common import combat_loadout, container_reads
from tests.test_gear_recycling import HOME, Menu, piece
from tests.test_goal_reservations import Chest

IRON = "minecraft:iron_pickaxe"


def expedition():
    state = SimpleNamespace(custom_data={"base_location": HOME})
    goal_reservations.set_goal(state, Phase.NETHER_AND_BLAZE)
    return state


def test_combine_two_retired_picks_without_a_third_pick(monkeypatch):
    bot = Menu()
    bot.slots[10:12] = [piece(10, 231, IRON), piece(11, 236, IRON)]
    monkeypatch.setattr(gear.time, "sleep", lambda _: None)
    assert gear.run_gear_recycling(bot, expedition())[0]
    assert bot.slots[12]["id"] == IRON
    assert bot.slots[12]["damage"] < 218


@pytest.mark.parametrize("wear,selected,plain", [(217, 36, True), (240, 36, True),
                                                (230, 11, True), (230, 36, False)])
def test_skip_working_selected_custom_or_insufficient_picks(wear, selected, plain):
    bot = Menu()
    bot.slots[10:12] = [piece(10, 240, IRON), dict(piece(11, wear, IRON), plain_for_repair=plain)]
    assert gear._candidate(bot.slots, selected, expedition()) is None


@pytest.mark.parametrize("tool,uses", [("pickaxe", 32), ("sword", 10)])
def test_bank_only_retired_iron_tool_beside_working_stone_tool(monkeypatch, tmp_path, tool, uses):
    state = expedition()
    state.checkpoint_dir = tmp_path
    iron = dict(id="minecraft:iron_" + tool, slot=0, damage=250 - uses, max_damage=250,
                count=1, plain_for_repair=True)
    stone = dict(id="minecraft:stone_" + tool, slot=1, damage=20, max_damage=131, count=1)
    assert not spent_gear.spent_gear([iron])
    assert not spent_gear.spent_gear([dict(iron, damage=210), stone])
    bot = Chest([iron, stone])
    monkeypatch.setattr(container_reads, "open_verified_container", lambda *_a, **_k: bot.dispatch("get_screen", {}))
    assert spent_gear.bank_spent_gear(bot, (1, 64, 0), state=state) == 1
    assert bot.clicks == [0] and bot.pack[1] == stone


def test_weapon_preference_and_emergency_fallback():
    iron = dict(id="minecraft:iron_sword", damage=240, max_damage=250, count=1)
    stone = dict(id="minecraft:stone_sword", damage=20, max_damage=131, count=1)
    assert combat_loadout.choose_best_weapon([iron, stone]) is stone
    assert combat_loadout.choose_best_weapon([iron]) is iron
    assert combat_loadout.choose_best_weapon([dict(iron, damage=247)]) is None


@pytest.mark.parametrize("piece,damage,expected", [("pickaxe", 220, {1}), ("sword", 240, {1}),
                                                   ("pickaxe", 200, {0}), ("sword", 200, {0})])
def test_expedition_reserves_one_ready_tool_by_slot_not_by_tier(piece, damage, expected):
    state = expedition()
    pack = [dict(id="minecraft:iron_" + piece, slot=0, damage=damage, max_damage=250, count=1),
            dict(id="minecraft:stone_" + piece, slot=1, damage=5, max_damage=131, count=1)]
    assert goal_reservations.protected_gear_slots(state, pack) == expected
    assert pack[0]["id"] not in goal_reservations.retain_counts(state)
    assert goal_reservations.protected_gear_slots(state, pack[:1]) == {0}
