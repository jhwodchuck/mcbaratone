from types import SimpleNamespace

import pytest

from baritone_client.automator import gear_recycling, goal_reservations, spent_gear
from baritone_client.automator.state_manager import Phase
from baritone_client.common import container_reads, inventory

ROD = "minecraft:blaze_rod"
DIRT = "minecraft:dirt"
BOW = "minecraft:bow"
OBSIDIAN = "minecraft:obsidian"
SHELL = "minecraft:shulker_shell"


def test_goal_switch_and_release_preserve_base_floors_without_checkpoint_data():
    state = SimpleNamespace(custom_data={})
    base = {ROD: 8, DIRT: 2}
    goal_reservations.set_goal(state, Phase.NETHER_AND_BLAZE)
    nether = goal_reservations.retain_counts(state, base)
    assert nether[ROD] == 8 and nether[OBSIDIAN] == 10 and SHELL not in nether
    assert nether["minecraft:water_bucket"] == 1
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    end = goal_reservations.retain_counts(state, base)
    assert end[SHELL] == 10 and OBSIDIAN not in end
    assert end["minecraft:golden_helmet"] == 1
    goal_reservations.set_goal(state, None)
    assert goal_reservations.retain_counts(state, base) == {ROD: 8, DIRT: 2}
    assert state.custom_data == {} and base == {ROD: 8, DIRT: 2}


@pytest.mark.parametrize("state", [None, object()])
def test_absent_and_immutable_state_have_no_active_reserve(state):
    goal_reservations.set_goal(state, Phase.NETHER_AND_BLAZE)
    assert goal_reservations.retain_counts(state) == {}


class Chest:
    def __init__(self, carried):
        self.transport = self
        self.pack = {s["slot"]: dict(s) for s in carried}
        self.stored = {}
        self.clicks = []

    def dispatch(self, route, payload):
        if route == "get_block":
            return {"id": "minecraft:chest"}
        if route == "get_state":
            return {"health": 20, "food_level": 20}
        if route == "get_inventory":
            return {"inventory": list(self.pack.values()), "snapshot_valid": True}
        if route == "get_screen":
            slots = [dict(self.stored.get(i, {}), slot=i) for i in range(27)]
            slots += [dict(self.pack.get(i, {}), slot=i + 27) for i in range(36)]
            return {"type": "ChestMenu", "sync_id": 5, "total_slots": 63,
                    "slots": [{"id": "minecraft:air", "count": 0, **s} for s in slots]}
        if route == "inventory_click":
            assert payload["type"] == "QUICK_MOVE"
            source = payload["slot"] - 27
            self.clicks.append(source)
            self.stored[len(self.stored)] = self.pack.pop(source)
        return {}


def test_automatic_deposit_retains_goal_materials_and_banks_unreserved_junk(monkeypatch, tmp_path):
    bot = Chest([{"slot": 0, "id": ROD, "count": 2}, {"slot": 1, "id": ROD, "count": 6},
                 {"slot": 2, "id": DIRT, "count": 64}])
    state = SimpleNamespace(checkpoint_dir=tmp_path)
    monkeypatch.setattr(inventory, "_open_verified_container", lambda *_a, **_k: bot.dispatch("get_screen", {}))
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    assert inventory.deposit_excess_to_chest(bot, (1, 64, 0), deposit_items={ROD, DIRT}, state=state) == 2
    assert bot.clicks == [0, 2] and bot.pack[1]["count"] == 6
    goal_reservations.set_goal(state, None)
    assert inventory.deposit_excess_to_chest(bot, (1, 64, 0), deposit_items={ROD, DIRT}, state=state) == 1
    assert bot.clicks == [0, 2, 1]


def test_count_based_banking_prefers_to_keep_the_best_carried_tool(monkeypatch, tmp_path):
    sword = "minecraft:iron_sword"
    bot = Chest([{"slot": i, "id": sword, "count": 1, "damage": wear, "max_damage": 250}
                 for i, wear in enumerate((5, 150))])
    state = SimpleNamespace(checkpoint_dir=tmp_path)
    monkeypatch.setattr(inventory, "_open_verified_container", lambda *_a, **_k: bot.dispatch("get_screen", {}))
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    assert inventory.deposit_excess_to_chest(bot, (1, 64, 0), deposit_items={sword}, state=state) == 1
    assert bot.clicks == [1] and bot.pack[0]["damage"] == 5


def test_wear_based_banking_protects_the_best_bow_and_can_bank_duplicates(monkeypatch, tmp_path):
    bot = Chest([{"slot": i, "id": BOW, "count": 1, "damage": wear, "max_damage": 384}
                 for i, wear in enumerate((378, 380, 378))])
    state = SimpleNamespace(checkpoint_dir=tmp_path)
    monkeypatch.setattr(container_reads, "open_verified_container", lambda *_a, **_k: bot.dispatch("get_screen", {}))
    goal_reservations.set_goal(state, Phase.NETHER_AND_BLAZE)
    assert spent_gear.bank_spent_gear(bot, (1, 64, 0), state=state) == 2
    assert bot.clicks == [1, 2] and bot.pack[0]["damage"] == 378


def test_recycling_can_still_use_retired_armor_covered_by_a_worn_replacement():
    state = SimpleNamespace()
    item = "minecraft:iron_helmet"
    slots = [{"slot": i, "id": "minecraft:air", "count": 0} for i in range(46)]
    for index, damage in [(5, 12), (10, 132), (11, 135)]:
        slots[index].update(id=item, damage=damage, max_damage=165, count=1, max_count=1,
                            name=item, display_name="Iron Helmet", components={},
                            enchantments=[], stored_enchantments=[], plain_for_repair=True)
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    assert gear_recycling._candidate(slots, 36, state) == slots[10:12]
