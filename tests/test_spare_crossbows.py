"""Nothing here shoots a crossbow or mends an elytra, so both are banked at home."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import gear_recycling, goal_reservations, pack_upkeep
from baritone_client.automator import spent_gear as sg
from baritone_client.automator.state_manager import Phase
from tests.test_spent_gear import Catalog, ChestWorld, HOME, HomeWorld, home, opened, row, tool  # noqa: F401

CHEST = (2, 70, 3)


def crossbow(slot, damage, **extra):
    # A pillager's crossbow reports no component, yet is not plain.
    return dict(tool(slot, "crossbow", damage, 465), plain_for_repair=False, **extra)


def a1_pack():
    """The tools A1 carried on 2026-12-31, and filler: 9 free slots, and 10 were wanted."""
    filled = (0, 3, 4, 5, 6, 7, 10, 11, 12, 14, 15, 16, 17, 18, 20, 21, 22, 30)
    stuff = [tool(n, "carrot", 0, 0, count=8) for n in filled]
    return stuff + [
        dict(tool(1, "bow", 112, 384), plain_for_repair=True),
        dict(tool(2, "stone_pickaxe", 64, 131), plain_for_repair=True),
        dict(tool(8, "stone_sword", 5, 131), plain_for_repair=True),
        crossbow(9, 255), crossbow(13, 424),
        dict(tool(19, "flint_and_steel", 0, 64), plain_for_repair=True),
        dict(tool(27, "stone_pickaxe", 0, 131), plain_for_repair=True),
        dict(tool(29, "iron_shovel", 50, 250), plain_for_repair=True),
        dict(tool(35, "wooden_hoe", 50, 59), plain_for_repair=True),
    ]


def world_unlock():
    state = SimpleNamespace(custom_data={}, current_phase=Phase.WORLD_UNLOCK)
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    return state


@pytest.mark.parametrize("damage", [0, 255, 424, 464])
def test_a_crossbow_is_spent_at_any_wear_even_as_the_only_weapon(damage):
    pack = [crossbow(0, damage), tool(1, "arrow", 0, 0, count=20)]
    assert sg.spent_gear(pack) == {(sg.CROSSBOW, damage)}


def test_unknown_wear_still_never_counts():
    assert sg.spent_gear([dict(crossbow(0, 0), damage=None), {"slot": 1, "id": sg.CROSSBOW, "count": 1, "damage": 3}]) == set()


def test_the_a1_crossbows_are_banked_and_every_working_tool_stays(opened):  # noqa: F811
    pack = a1_pack()
    world = ChestWorld(pack, free_chest_slots=27)
    assert 36 - len(pack) == 9

    assert sg.bank_spent_gear(world, CHEST, state=world_unlock()) == 2
    assert [item["id"] for item in world.chest.values()] == [sg.CROSSBOW] * 2
    assert sorted(world.pack) == sorted(item["slot"] for item in pack if item["id"] != sg.CROSSBOW)
    assert 36 - len(world.pack) == 11


def test_twins_with_the_same_wear_both_go(opened):  # noqa: F811
    world = ChestWorld([crossbow(3, 200), crossbow(30, 200)], free_chest_slots=27)
    assert sg.bank_spent_gear(world, CHEST) == 2 and not world.pack


def test_the_home_tidy_finds_a_chest_for_them(home):  # noqa: F811
    world = HomeWorld(a1_pack(), {(1, 64, -2): 10}, worn=[])
    home.catalog = Catalog([row(1, 64, -2, 27, 17)])
    assert sg.bank_spent_gear_at_home(world, world_unlock(), HOME) == 2


def test_recycling_never_merges_two_crossbows():
    """Merging removes enchantments and charge, and the bridge calls these custom."""
    pack = [dict(crossbow(slot, 255 + slot), max_count=1, name=sg.CROSSBOW, display_name="Crossbow",
                 components={}, enchantments=[], stored_enchantments=[]) for slot in (9, 13)]
    assert gear_recycling._pair(pack, sg.spent_gear(pack), None) is None


def test_phantom_membrane_is_a_bankable_pickup():
    raw = {"snapshot_valid": True, "inventory": [tool(0, "phantom_membrane", 0, 0, count=3)]}
    assert "minecraft:phantom_membrane" in pack_upkeep._room_items(raw)
