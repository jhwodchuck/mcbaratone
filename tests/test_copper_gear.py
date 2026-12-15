"""Exercise the same copper policy across pack, equipment and recovery."""

from collections import Counter
from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_recovery, armor_upkeep, copper_supply, pack_upkeep, weapon_upkeep
from baritone_client.automator.resource_manager import ResourceManager
from baritone_client.common import combat_loadout, harness_ops, inventory, resources, tunnel_miner
from baritone_client.common.copper import COPPER, IRON, RAW_COPPER
from baritone_client.common.crafting_engine import manual_spec

STICK = "minecraft:stick"
SWORD = "minecraft:copper_sword"
PICK = "minecraft:copper_pickaxe"
SLOTS = ("boots", "helmet", "leggings", "chestplate")


class Bot:
    def __init__(self, copper=0, iron=0, sticks=0, *, worn=()):
        self.stock = Counter({COPPER: copper, IRON: iron, STICK: sticks})
        self.worn = {item.rsplit("_", 1)[-1]: item for item in worn}
        self.made = []
        self.transport = self
        self.live = dict(dimension="minecraft:overworld", block_position=dict(x=0, y=64, z=0),
                         health=20, food_level=18, is_dead=False, is_on_ground=True, is_pathing=False)

    def dispatch(self, route, _payload):
        if route == "get_state":
            return self.live
        if route == "set_fast_break":
            return {"success": True}
        assert route == "get_inventory"
        items = [dict(id=item, count=n, slot=i) for i, (item, n) in enumerate(self.stock.items()) if n]
        return {"data": {"inventory": items, "armor": [dict(id=i, count=1) for i in self.worn.values()]}}

    def craft(self, item, count):
        assert count == 1
        cost = Counter(i for i, _ in manual_spec(item, self.stock)["placements"])
        assert cost <= self.stock
        self.stock.subtract(cost)
        self.stock[item] += 1
        self.made.append(item)
        return True

    def equip(self):
        for item in list(self.stock):
            slot = item.rsplit("_", 1)[-1]
            if self.stock[item] and slot in SLOTS and slot not in self.worn:
                self.worn[slot] = item
                self.stock[item] -= 1
        return len(self.worn)


@pytest.fixture
def simulate(monkeypatch):
    monkeypatch.setattr(armor_upkeep, "craft", Bot.craft)
    monkeypatch.setattr(inventory, "craft", Bot.craft)
    monkeypatch.setattr(inventory, "equip_best_armor", Bot.equip)


def _normalize_slots(placements):
    cells = [((slot - 1) % 3, (slot - 1) // 3, ingredient) for ingredient, slot in placements]
    left = min(x for x, _, _ in cells)
    top = min(y for _, y, _ in cells)
    return {(x - left, y - top, ingredient) for x, y, ingredient in cells}


@pytest.mark.parametrize("name, metal, sticks", [
    ("helmet", (1, 2, 3, 4, 6), ()), ("chestplate", (1, 3, 4, 5, 6, 7, 8, 9), ()),
    ("leggings", (1, 2, 3, 4, 6, 7, 9), ()), ("boots", (4, 6, 7, 9), ()),
    ("pickaxe", (1, 2, 3), (5, 8)), ("sword", (2, 5), (8,)), ("axe", (1, 2, 4), (5, 8)),
    ("shovel", (2,), (5, 8)), ("hoe", (1, 2), (5, 8)),
])
def test_planner_and_table_agree_on_copper_recipes(monkeypatch, name, metal, sticks):
    item = "minecraft:copper_" + name
    slots = [(COPPER, i) for i in metal] + [(STICK, i) for i in sticks]
    spec = manual_spec(item, {COPPER: 8, STICK: 2})
    assert spec["output"] == 1
    assert _normalize_slots(spec["placements"]) == _normalize_slots(slots)
    assert dict(ResourceManager.DEFAULT_RECIPES[item]["ingredients"]) == Counter(i for i, _ in slots)
    parser = harness_ops.parse_tool_id if sticks else harness_ops.parse_armor_id
    assert parser(item) == (COPPER, name)
    calls = []
    monkeypatch.setattr(resources, "_craft_shortfall_with_table", lambda *args: calls.append(args) or True)
    assert resources.DEFAULT_REQUIREMENT_STRATEGIES[item](None, 1)
    assert calls == [(None, item, 1)]


def test_kit_then_armor_uses_exactly_one_set_and_leaves_iron(simulate):
    bot = Bot(29, 2, 3)
    ok, detail, before, after = armor_upkeep.run_armor_upkeep(bot, None)
    assert ok and (before, after) == (0, 4) and "copper_sword" in detail
    assert bot.made == [SWORD, PICK] + ["minecraft:copper_" + slot for slot in SLOTS]
    assert bot.stock[IRON] == 2 and bot.stock[COPPER] == bot.stock[STICK] == 0
    assert inventory.has_durable_full_armor(bot, "copper")
    assert not inventory.has_durable_full_armor(bot, "iron")
    assert not weapon_upkeep.sword_upgrade_ready(bot)
    assert not armor_upkeep.select_armor_opportunity(bot, SimpleNamespace(health=20), True)


def test_fresh_iron_is_never_replaced_by_copper(simulate):
    bot = Bot(64, 2, 3, worn=["minecraft:diamond_helmet", "minecraft:iron_leggings"])
    bot.stock.update({"minecraft:iron_sword": 1, "minecraft:iron_pickaxe": 1})
    assert armor_upkeep.run_armor_upkeep(bot, None)[0]
    assert bot.made == ["minecraft:copper_boots", "minecraft:copper_chestplate"]
    assert bot.worn["helmet"] == "minecraft:diamond_helmet"
    assert bot.stock[IRON] == 2


def test_armour_costs_are_reserved_and_ties_keep_iron():
    bot = Bot(9, 5)
    assert armor_upkeep.armor_recipes(bot, armor_upkeep.ARMOR_PLAN) == [
        ("minecraft:copper_boots", 4), ("minecraft:iron_helmet", 5)]
    bot.stock[COPPER] = 0
    bot.stock[RAW_COPPER] = 64
    assert armor_upkeep.armor_recipes(bot, armor_upkeep.ARMOR_PLAN) == [("minecraft:iron_boots", 4)]


def test_kit_reserves_sticks_and_copper_and_preserves_the_fallback():
    bot = Bot(4, 1, 3)
    assert weapon_upkeep.kit_gaps(bot) == [SWORD]
    bot.stock["minecraft:cobblestone"] = 3
    assert weapon_upkeep.kit_gaps(bot) == [SWORD, "minecraft:stone_pickaxe"]
    bot.stock[IRON] = 4
    assert weapon_upkeep.kit_gaps(bot) == ["minecraft:stone_sword"]
    bot.stock = Counter({COPPER: 12, STICK: 1})
    assert weapon_upkeep.kit_gaps(bot) == [SWORD]
    bot.stock["minecraft:oak_planks"] = 2
    assert weapon_upkeep.kit_gaps(bot) == [SWORD, PICK]


def test_copper_sword_upgrade_is_verified_and_not_repeated(simulate):
    bot = Bot(12, 11, 4)
    bot.stock["minecraft:stone_sword"] = 1
    assert weapon_upkeep.upgrade_sword(bot) == "copper_sword"
    assert weapon_upkeep.upgrade_sword(bot) == ""
    assert bot.stock[IRON] == 11 and bot.stock[COPPER] == 10
    assert combat_loadout.weapon_score({"id": SWORD}) < combat_loadout.weapon_score({"id": "minecraft:iron_sword"})
    assert combat_loadout.weapon_score({"id": SWORD, "max_damage": 190, "damage": 188}) == float("-inf")


def test_copper_sword_requires_observed_item_and_consumption(monkeypatch):
    bot = Bot(8, 1, 4)
    monkeypatch.setattr(inventory, "craft", lambda *_: True)
    assert weapon_upkeep.upgrade_sword(bot) == ""
    assert weapon_upkeep.restore_kit(bot) == []
    monkeypatch.setattr(inventory, "craft", lambda *_: bot.stock.update({SWORD: 1}) or True)
    assert weapon_upkeep.upgrade_sword(bot) == ""


@pytest.mark.parametrize("invalid", [{"snapshot_valid": False}, {"success": False}, {"error": "lost"}])
def test_invalid_snapshot_cannot_authorize_a_copper_craft(invalid):
    bot = Bot(8, 0, 3)
    data = bot.dispatch("get_inventory", {})
    bot.dispatch = lambda *_: {**data, **invalid}
    assert not weapon_upkeep.kit_gaps(bot)
    assert not weapon_upkeep.sword_upgrade_ready(bot)


def test_copper_is_a_stone_grade_pickaxe_only():
    bot = Bot()
    bot.stock[PICK] = 1
    assert weapon_upkeep.has_mining_pickaxe(bot)
    assert PICK in tunnel_miner.MINING_PICKAXES and PICK not in tunnel_miner.IRON_TIER_PICKAXES
    assert resources.remaining_pickaxe_durability(bot, [PICK]) == 190
    assert resources._missing_requirements(bot, {"minecraft:stone_pickaxe": 1}) == {}
    assert resources._missing_requirements(bot, {"minecraft:iron_pickaxe": 1}) == {"minecraft:iron_pickaxe": 1}


def test_ingot_shortfall_requests_raw_copper(monkeypatch):
    bot = Bot(2, 0)
    gathered = []
    monkeypatch.setattr(resources, "collect_finished_furnace_output", lambda *_: False)
    monkeypatch.setattr(resources, "gather_ores",
                        lambda _bot, ore, count: gathered.append((ore, count)) or False)
    assert not resources.DEFAULT_REQUIREMENT_STRATEGIES[COPPER](bot, 3)
    assert gathered == [("copper", 3)]


def test_copper_removes_need_to_mine_or_smelt_iron(simulate):
    bot = Bot(24, 1)
    bot.stock["minecraft:raw_iron"] = 16
    assert armor_recovery.iron_still_needed(bot) == 0
    assert armor_recovery.recover_armor_materials(bot, SimpleNamespace(custom_data={})) == ""


def test_home_stock_is_a_hint_and_requires_verified_transfer(monkeypatch):
    bot = Bot(0, 2, 3)
    state = SimpleNamespace(checkpoint_dir="fake", custom_data={})
    signals = SimpleNamespace(safe_for_local_work=True, health=20, dimension="minecraft:overworld",
                              nearby_hostiles=0, position=(0, 64, 0))
    monkeypatch.setattr(armor_recovery, "_home", lambda _: signals.position)
    stored = {COPPER: 48, IRON: 3}
    monkeypatch.setattr(pack_upkeep, "home_stock", lambda *args: stored.get(args[-1], 0))
    offer = armor_upkeep.select_armor_opportunity(bot, signals, True, state)
    assert offer.target_item == COPPER
    withdraw = "baritone_client.common.home_respawn.withdraw_from_home_containers"
    monkeypatch.setattr(withdraw, lambda *a, **kw: True)
    assert not copper_supply.restock(bot, state)[0]
    assert not copper_supply.restock_opportunity(bot, state, signals)
    assert not weapon_upkeep.kit_gaps(bot)

    def transfer(_client, _state, item, wanted, **kw):
        assert item == COPPER and wanted == 29
        bot.stock[item] = wanted

    monkeypatch.setattr(withdraw, transfer)
    assert armor_upkeep.run_opportunity(bot, state, offer)[0]
    assert not copper_supply.restock_opportunity(bot, state, signals)
    assert weapon_upkeep.kit_gaps(bot) == [SWORD, PICK]
    bot.stock[COPPER] = 0
    stored[IRON] = 60
    assert not copper_supply.restock_opportunity(bot, state, signals)
    stored[IRON] = 0
    signals.nearby_hostiles = 1
    assert not copper_supply.restock_opportunity(bot, state, signals)
    bot.live["is_dead"] = True
    assert not copper_supply.restock(bot, state)[0]


def test_recovery_matches_copper_in_a_partly_loaded_furnace(monkeypatch):
    from baritone_client.common import furnace_recovery

    bot = Bot()
    original = bot.dispatch
    bot.dispatch = lambda route, payload: ({"id": "minecraft:furnace"} if route == "get_block"
                                          else original(route, payload))
    seen = []
    monkeypatch.setattr(harness_ops, "available", lambda: True)
    monkeypatch.setattr(furnace_recovery, "resume_active_furnace",
                        lambda *args, **kw: seen.append((args[2:], kw["minimum_output"])) or True)
    assert furnace_recovery.collect_finished_furnace_output(bot, COPPER, 5, (0, 64, 1))
    assert seen == [((RAW_COPPER, COPPER), 5)]


def test_no_inventory_items_can_still_justify_an_armour_top_up(monkeypatch):
    bot = Bot()
    monkeypatch.setattr(pack_upkeep, "home_stock", lambda *args: 32 if args[-1] == COPPER else 0)
    assert copper_supply._target(bot, None, (0, 64, 0)) == 24
    bot.dispatch = lambda *_: {"data": {"inventory": [], "success": False}}
    assert copper_supply._target(bot, None, (0, 64, 0)) == 0


def test_healthy_copper_is_not_swapped_for_nearly_broken_iron(monkeypatch):
    bot = Bot(worn=["minecraft:copper_helmet"])
    bot.stock["minecraft:iron_helmet"] = 1
    original = bot.dispatch
    damage = 160

    def dispatch(route, payload):
        if route == "close_screen":
            return {}
        data = original(route, payload)
        if route == "get_inventory":
            data["data"]["inventory"][0].update(max_damage=165, damage=damage)
        return data

    swaps = []
    bot.dispatch = dispatch
    monkeypatch.setattr(inventory, "kept_ward_pieces", lambda _: set())
    monkeypatch.setattr(inventory, "swap_armor_in", lambda _, slot, item: swaps.append(item["id"]))
    inventory.equip_best_armor(bot)
    assert swaps == []
    damage = 0
    inventory.equip_best_armor(bot)
    assert swaps == ["minecraft:iron_helmet"]


def test_worn_copper_pickaxe_respects_return_margin_without_max_damage():
    entry = {"id": PICK, "count": 1, "damage": 158}
    assert not weapon_upkeep.has_usable([entry], "pickaxe")
    assert weapon_upkeep.has_usable([dict(entry, damage=157)], "pickaxe")


def test_failed_copper_kit_is_not_retried_as_an_upgrade(monkeypatch, simulate):
    bot = Bot(9, 0, 3, worn=["minecraft:iron_" + slot for slot in SLOTS])
    attempts = []
    monkeypatch.setattr(inventory, "craft", lambda _, item, n: attempts.append(item) or False)
    assert not armor_upkeep.run_armor_upkeep(bot, None)[0]
    assert attempts == [SWORD]


@pytest.mark.parametrize("ore", ["copper", "diamond", "gold", "emerald", "redstone"])
def test_ore_bootstrap_never_counts_a_lower_tier_as_adequate(monkeypatch, ore):
    bot = Bot()
    bot.stock["minecraft:wooden_pickaxe" if ore == "copper" else PICK] = 1
    monkeypatch.setattr(resources, "_reserve_gathering_inventory", lambda *_: True)
    calls = []

    def supply(_client, required, **kwargs):
        calls.append(required)
        return SimpleNamespace(success=False)

    monkeypatch.setattr(resources, "ensure_supplies", supply)
    assert not resources.gather_ores(bot, ore, 1)
    expected = "minecraft:stone_pickaxe" if ore == "copper" else "minecraft:iron_pickaxe"
    assert len(calls) == 1 and calls[0][expected] == 1
