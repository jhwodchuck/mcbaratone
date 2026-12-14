"""Surplus pickaxes free slots under pressure without being marked for recycling."""

import pytest

from baritone_client.automator import spent_gear as sg
from tests.test_spent_gear import Catalog, ChestWorld, HOME, HomeWorld, home, opened, row, tool


def pack(free=4):
    picks = [dict(tool(slot, "stone_pickaxe", damage, 131), plain_for_repair=True)
             for slot, damage in zip((0, 1, 2, 3, 9, 10, 11), (0, 0, 0, 0, 87, 44, 0))]
    picks.append(tool(4, "iron_pickaxe", 40, 250))
    used = {item["slot"] for item in picks}
    return picks + [tool(i, "dirt", 0, 0) for i in range(36 - free) if i not in used]


@pytest.mark.parametrize("free", [4, 5, 9, 10])
def test_bank_only_enough_plain_twins_to_meet_space_target(home, free):
    chests = {(1, 64, 0): 4, (3, 64, 0): 3}
    world = HomeWorld(pack(free), chests)
    home.catalog = Catalog([row(*pos, 27, 27 - room) for pos, room in chests.items()])
    assert not sg.spent_gear(pack(free))
    assert sg.bank_spent_gear_at_home(world, None, HOME) == 10 - free
    assert 36 - len(world.pack) == 10
    assert world.pack[4]["id"] == "minecraft:iron_pickaxe"
    assert any(s["id"] == "minecraft:stone_pickaxe" and s["damage"] == 0 for s in world.pack.values())
    if free < 6:
        assert any(slot >= world.screen_slot(0) for slot in world.clicks)
        assert len(home.calls.opened) == 2
    if free == 9:
        assert world.clicks == [world.screen_slot(9)]


@pytest.mark.parametrize("change", ["missing_iron", "spent_iron", "special", "unknown", "missing_backup"])
def test_keep_backup_and_protect_special_items(opened, change):
    world = ChestWorld(pack(), 27)
    if change == "missing_iron":
        del world.pack[4]
    elif change == "spent_iron":
        # Retired iron may still go to storage under the existing wear policy.
        world.pack[4]["damage"] = 218
    elif change == "special":
        world.pack[1]["plain_for_repair"] = False
    elif change == "unknown":
        del world.pack[1]["plain_for_repair"]
    else:
        for slot in (1, 2, 3, 9, 10, 11):
            world.pack[slot] = tool(slot, "dirt", 0, 0)
    sg.bank_spent_gear(world, HOME)
    if change in ("special", "unknown"):
        assert len(world.clicks) == 5 and 1 in world.pack
    else:
        assert all(e["id"] != "minecraft:stone_pickaxe" for e in world.chest.values())


@pytest.mark.parametrize("changed", ["iron", "source", "pressure"])
def test_recheck_before_click(opened, changed):
    world = ChestWorld(pack(), 27)
    reads = []
    def dispatch(route, payload):
        data = world.dispatch(route, payload)
        if route == "get_screen":
            reads.append(1)
            if len(reads) > 1:
                slots = data["slots"]
                if changed == "iron":
                    slots[world.screen_slot(4)]["damage"] = 220
                elif changed == "source":
                    slots[world.screen_slot(9)]["plain_for_repair"] = False
                else:
                    for i in range(12, 18):
                        slots[world.screen_slot(i)].update(id="minecraft:air", count=0)
        return data
    world.transport.dispatch = dispatch
    assert not sg.bank_spent_gear(world, HOME)
    assert not world.clicks


def test_retired_stone_pick_replaced_by_custom_twin_is_not_clicked(opened):
    world = ChestWorld([dict(tool(0, "stone_pickaxe", 110, 131), plain_for_repair=True),
                        tool(1, "iron_pickaxe", 0, 250)], 27)
    reads = []

    def dispatch(route, payload):
        data = world.dispatch(route, payload)
        if route == "get_screen":
            reads.append(1)
            if len(reads) > 1:
                data["slots"][world.screen_slot(0)]["plain_for_repair"] = False
        return data

    world.transport.dispatch = dispatch
    assert not sg.bank_spent_gear(world, HOME)
    assert not world.clicks
