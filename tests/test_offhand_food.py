"""A routine offhand bite requires hunger, consumption and hand restoration evidence."""

import pytest

from baritone_client.automator.actions import ActionStatus, EatAction
from baritone_client.common import combat_action, harness_ops

CARROT = "minecraft:carrot"
SHIELD = "minecraft:shield"


class Meal:
    def __init__(self, item=CARROT):
        self.transport = self
        self.food = 15
        self.item = item
        self.stacks = {0: ("minecraft:iron_pickaxe", 1), 12: (item, 5), 40: (SHIELD, 1)}
        self.events = []
        self.issue = None
        self.using = 0

    def row(self, slot):
        item, count = self.stacks.get(slot, ("minecraft:air", 0))
        return dict(slot=slot, id=item, count=count, plain_for_crafting=True, component_hash=123)

    def dispatch(self, route, params):
        if route in ("get_state", "get_combat_snapshot"):
            player = dict(is_dead=False, is_using_item=self.using > 0, screen="none",
                          health=20, food_level=self.food, dimension="minecraft:overworld",
                          is_on_ground=True, is_pathing=False, has_gui=False, on_fire=False,
                          path_calculating=False, velocity=dict(x=0, y=0, z=0), eyes_in_water=False)
            if route == "get_state":
                self.using -= 1
                return player
            return dict(player=player, radius=12, entities=[], count=0, skipped_count=0)
        if route == "get_inventory":
            return dict(inventory=[self.row(i) for i in range(36)], selected_slot=0,
                        snapshot_valid=True, offhand=[self.row(40)])
        if route == "get_screen":
            return dict(type="InventoryMenu", sync_id=0, cursor_empty=True)
        if route == "inventory_click":
            assert params == dict(slot=12, button=40, type="SWAP", sync_id=0)
            self.events.append("swap")
            self.stacks[12], self.stacks[40] = self.stacks[40], self.stacks[12]
            return {"clicked": True}
        assert route == "use_item"
        self.events.append(params["hand"])
        if params["hand"] == "MAIN_HAND":
            return {}
        assert self.stacks[40][0] == self.item
        if self.issue == "timeout":
            raise TimeoutError("lost after send")
        if self.issue != "unchanged":
            self.stacks[40] = (self.item, 4)
        if self.issue != "no_hunger":
            self.food += 3
        self.using = 1
        return dict(hand="OFF_HAND", active_hand="MAIN_HAND" if self.issue == "wrong_hand" else "OFF_HAND",
                    is_using_item=True, held_item=self.item, holding=True)


@pytest.fixture
def meal(monkeypatch):
    client = Meal()
    monkeypatch.setenv("MCBARATONE_CONTEXT_OFFHAND", "1")
    monkeypatch.setattr(combat_action.time, "sleep", client.events.append)
    monkeypatch.setattr(harness_ops, "select_hotbar_item", lambda *_: client.events.append("select") or True)
    return client


@pytest.mark.parametrize("item", [CARROT, "minecraft:bread", "minecraft:cooked_porkchop"])
def test_one_bite_preserves_the_selected_tool_and_restores_shield(meal, item):
    meal.item = item
    meal.stacks[12] = (item, 5)
    action = EatAction(item)
    assert action.execute(meal).success and action.status is ActionStatus.COMPLETED
    assert meal.events == ["swap", "OFF_HAND", combat_action.held_item_quarantine_seconds(1600), 0.1, "swap"]
    assert meal.stacks == {0: ("minecraft:iron_pickaxe", 1), 12: (item, 4), 40: (SHIELD, 1)}


@pytest.mark.parametrize("issue", ["wrong_hand", "unchanged", "no_hunger", "timeout"])
def test_failed_bite_is_never_replayed(meal, issue):
    meal.issue = issue
    action = EatAction(CARROT)
    assert not action.execute(meal).success and action.status is ActionStatus.FAILED
    assert meal.events[:3] == ["swap", "OFF_HAND", combat_action.held_item_quarantine_seconds(1600)]
    assert meal.events.count("OFF_HAND") == 1 and "select" not in meal.events
    assert meal.stacks[40] == (SHIELD, 1)


@pytest.mark.parametrize("reason", ["disabled", "urgent", "special"])
def test_original_main_hand_route_remains_available(meal, monkeypatch, reason):
    if reason == "disabled":
        monkeypatch.delenv("MCBARATONE_CONTEXT_OFFHAND")
    if reason == "urgent":
        meal.food = 4
    item = "minecraft:golden_apple" if reason == "special" else CARROT
    assert EatAction(item).execute(meal).success
    assert meal.events == ["select", "MAIN_HAND", combat_action.held_item_quarantine_seconds(1600)]
    assert meal.stacks[40] == (SHIELD, 1)
