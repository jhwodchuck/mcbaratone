"""Verify the stone-only escape kit when the iron pick reaches its reserve."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import goal_reservations, iron_stockpile, mining_departure, mining_gates, spent_gear
from baritone_client.automator.state_manager import Phase
from baritone_client.common import escape_kit as kit, mining_reserve
from tests.test_escape_kit import IRON, PLANK, stack
from tests.test_spent_gear import ChestWorld, opened, tool  # noqa: F401


class Home(ChestWorld):
    def dispatch(self, route, payload=None):
        if route == "get_state":
            return dict(block_position=dict(x=0, y=64, z=0), dimension="minecraft:overworld",
                        health=20, food_level=20, is_dead=False, world_time=100)
        if route == "get_entities":
            return dict(entities=[])
        if route == "get_inventory":
            return dict(inventory=[dict(self.pack.get(i, stack("minecraft:air", 0)), slot=i)
                                   for i in range(36)], selected_slot=1, snapshot_valid=True)
        return super().dispatch(route, payload)


@pytest.mark.parametrize("iron_uses", [31, 32])
def test_restock_and_bank_without_losing_either_stone_pick(monkeypatch, opened, iron_uses):
    # A full departure pack after banking excess blocks and copper.
    items = [stack(IRON, uses=iron_uses), stack(kit.STONE, uses=96), stack(kit.STICK, 4),
             stack(PLANK, 4), stack(kit.COBBLE, 64), stack(kit.TABLE), stack("minecraft:iron_ingot", 2),
             tool(7, "stone_sword", 40, 131)] + [stack("minecraft:stone", 64) for _ in range(18)]
    client = Home([dict(row, slot=i, plain_for_repair=True) for i, row in enumerate(items)], 27)
    home = (0, 64, 0)
    state = SimpleNamespace(custom_data=dict(base_location=home))
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    monkeypatch.setattr(iron_stockpile, "banked_iron", lambda *_: 0)
    monkeypatch.setattr(kit, "_home", lambda *_: True)
    monkeypatch.setattr(kit.crafting_workstation, "reuse_table", lambda _: True)

    def fetch(c, run, anchor, items, amount):
        assert anchor == home and PLANK in items and amount == 6
        c.pack[3]["count"] += 2
        return True

    def sticks(c, counts):
        c.pack[3]["count"] -= 2
        c.pack[2]["count"] += 4
        return True

    def craft(c, item):
        assert item == kit.STONE
        c.pack[2]["count"] -= 2
        c.pack[4]["count"] -= 3
        c.pack[26] = dict(stack(item, uses=131), slot=26, plain_for_repair=True)
        return True

    def deposit(c, run):
        assert kit._snapshot(c)["free"] == 9
        assert not spent_gear._spare_picks(list(c.pack.values()))
        assert spent_gear.bank_spent_gear(c, home, state=run) == 1
        assert c.chest[0]["id"] == IRON

    monkeypatch.setattr(kit, "_fetch", fetch)
    monkeypatch.setattr(kit.pearl_ascent, "_craft_recovery_sticks", sticks)
    monkeypatch.setattr(kit.crafting_grid, "craft_catalog_recipe", craft)
    monkeypatch.setattr("baritone_client.automator.pack_upkeep.make_pack_space", deposit)
    assert mining_gates.departure_stock(client, state, None) == (2, "")
    assert not kit.ready(client)
    assert mining_departure.prepare_reserve(client, state, "iron") == ""
    pack = kit._snapshot(client)
    assert (pack["picks"], pack["free"], pack["planks"], pack[kit.STICK], pack[kit.COBBLE]) == (2, 10, 4, 6, 61)
    assert not kit.ready(client, gold=True)
    monkeypatch.setattr(kit.inventory, "select_item", lambda c, item, *, slot, allow_swap: slot)
    assert mining_reserve._select_working(client, {kit.STONE}, False) == 26
    client.pack[26]["damage"] = 98
    assert mining_reserve._select_working(client, {kit.STONE}, False) == 26
    client.pack[26]["damage"] += 1
    with pytest.raises(mining_reserve.MineAbort, match="escape pickaxe reserve"):
        mining_reserve._select_working(client, {kit.STONE}, False)
