"""Spent tools are banked by wear, never by id, and never the last of a kind."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import spent_gear as sg


def tool(slot, name, damage, maximum, count=1):
    return {"slot": slot, "id": f"minecraft:{name}", "count": count, "damage": damage, "max_damage": maximum}


def a1_pack():
    """The live A1 pack on 2026-12-07 (tools, plus one plain stack)."""
    return [
        tool(0, "stone_pickaxe", 112, 131),  # 19 uses: under the return reserve
        tool(1, "iron_sword", 86, 250),
        tool(3, "bow", 381, 384),
        tool(4, "bow", 381, 384),
        tool(5, "bow", 368, 384),
        tool(8, "cobblestone", 0, 0, count=64),
        tool(14, "stone_sword", 115, 131),  # 16 uses: worn out
        tool(21, "wooden_hoe", 38, 59),
        tool(29, "iron_shovel", 50, 250),
        tool(32, "stone_sword", 53, 131),
        tool(35, "stone_pickaxe", 0, 131),
    ]


def test_the_a1_pack_has_five_spent_stacks_and_keeps_every_working_tool():
    assert sg.spent_gear(a1_pack()) == {
        ("minecraft:stone_pickaxe", 112), ("minecraft:stone_sword", 115),
        ("minecraft:bow", 381), ("minecraft:bow", 368),
    }


@pytest.mark.parametrize("pack, spent", [
    # The last pickaxe stays, however worn: stone gathering still uses it.
    ([tool(0, "stone_pickaxe", 112, 131)], set()),
    # A worn wooden pickaxe goes beside a durable stone one.
    ([tool(0, "wooden_pickaxe", 50, 59), tool(1, "stone_pickaxe", 0, 131)], {("minecraft:wooden_pickaxe", 50)}),
    # A durable wooden pickaxe is not a mining replacement for a worn stone one.
    ([tool(0, "stone_pickaxe", 112, 131), tool(1, "wooden_pickaxe", 0, 59)], set()),
    # A lone worn sword stays; an axe above the floor replaces it.
    ([tool(0, "stone_sword", 120, 131)], set()),
    ([tool(0, "stone_sword", 120, 131), tool(1, "iron_axe", 0, 250)], {("minecraft:stone_sword", 120)}),
    # With arrows a worn bow still shoots, unless a better bow is carried.
    ([tool(0, "bow", 381, 384), tool(1, "arrow", 0, 0, count=5)], set()),
    ([tool(0, "bow", 381, 384), tool(1, "bow", 0, 384), tool(2, "arrow", 0, 0, count=5)], {("minecraft:bow", 381)}),
    # A durable bow waits for arrows.
    ([tool(0, "bow", 10, 384)], set()),
    # Unknown wear never counts.
    ([{"slot": 0, "id": "minecraft:bow", "count": 1, "damage": 381}], set()),
    ([dict(tool(0, "stone_pickaxe", 112, 131), damage="112"), tool(1, "stone_pickaxe", 0, 131)], set()),
])
def test_only_replaced_or_useless_tools_are_spent(pack, spent):
    assert sg.spent_gear(pack) == spent


class ChestWorld:
    """One open 27-slot chest; QUICK_MOVE fills its first empty slot."""

    def __init__(self, pack, free_chest_slots):
        self.pack = {item["slot"]: dict(item) for item in pack}
        self.chest = {n: {"id": "minecraft:dirt", "count": 64} for n in range(27 - free_chest_slots)}
        self.clicks = []
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    @staticmethod
    def screen_slot(slot):
        return 27 + (slot - 9 if slot >= 9 else 27 + slot)

    def dispatch(self, route, payload=None):
        if route == "get_inventory":
            return {"inventory": list(self.pack.values()), "snapshot_valid": True}
        if route == "get_screen":
            slots = [dict(self.chest.get(n, {"id": "minecraft:air", "count": 0}), slot=n) for n in range(27)]
            for n in range(36):
                item = self.pack.get(n, {"id": "minecraft:air", "count": 0})
                slots.append(dict(item, slot=self.screen_slot(n), max_count=1 if item.get("max_damage") else 64))
            return {"slots": sorted(slots, key=lambda s: s["slot"]), "total_slots": 63, "sync_id": 7}
        if route == "inventory_click":
            assert payload["type"] == "QUICK_MOVE"
            self.clicks.append(payload["slot"])
            source = next(n for n in range(36) if self.screen_slot(n) == payload["slot"])
            empty = next((n for n in range(27) if n not in self.chest), None)
            if empty is not None:
                self.chest[empty] = self.pack.pop(source)
            return {}
        return {}


@pytest.fixture
def opened(monkeypatch):
    calls = SimpleNamespace(opened=[], closed=0, observed=[])
    monkeypatch.setattr("baritone_client.common.harness_ops.open_container",
                        lambda _c, position, **_k: calls.opened.append(position) or True)
    monkeypatch.setattr("baritone_client.common.harness_ops.close_container",
                        lambda _c: setattr(calls, "closed", calls.closed + 1))
    monkeypatch.setattr("baritone_client.common.storage_catalog.observe_open_container",
                        lambda _c, position, _screen, **_k: calls.observed.append(position))
    monkeypatch.setattr("baritone_client.common.container_transfer.time.sleep", lambda _s: None)
    return calls


def test_the_a1_spent_stacks_go_into_home_chests_and_working_tools_stay(opened):
    world = ChestWorld(a1_pack(), free_chest_slots=3)

    assert sg.bank_spent_gear(world, (-408, 79, -14)) == 3
    world.chest = {}  # the next home chest is empty
    assert sg.bank_spent_gear(world, (-408, 79, -13)) == 2

    left = {(item["id"], item["damage"]) for item in world.pack.values()}
    assert left == {
        ("minecraft:iron_sword", 86), ("minecraft:cobblestone", 0), ("minecraft:wooden_hoe", 38),
        ("minecraft:iron_shovel", 50), ("minecraft:stone_sword", 53), ("minecraft:stone_pickaxe", 0),
    }
    assert opened.opened == [(-408, 79, -14), (-408, 79, -13)] and opened.closed == 2
    assert opened.observed == [(-408, 79, -14), (-408, 79, -13)]


def test_a_full_chest_takes_nothing_and_is_never_clicked(opened):
    world = ChestWorld(a1_pack(), free_chest_slots=0)
    assert sg.bank_spent_gear(world, (1, 2, 3)) == 0
    assert world.clicks == [] and opened.observed == [] and opened.closed == 1


@pytest.mark.parametrize("response", ["nothing_spent", "stale", "error", "mapping"])
def test_no_chest_is_opened_without_spent_evidence(opened, response):
    world = ChestWorld(a1_pack() if response != "nothing_spent" else a1_pack()[1:2], free_chest_slots=27)
    original = world.dispatch

    def dispatch(route, payload=None):
        result = original(route, payload)
        if route == "get_inventory":
            if response == "stale":
                result["snapshot_valid"] = False
            elif response == "error":
                result = {"error": "bridge busy"}
            elif response == "mapping":
                result["inventory"] = {"minecraft:bow": 3}
        return result

    world.transport.dispatch = dispatch
    assert sg.bank_spent_gear(world, (1, 2, 3)) == 0
    assert opened.opened == [] and world.clicks == []


def test_wear_is_judged_from_the_open_screen(opened):
    world = ChestWorld(a1_pack(), free_chest_slots=27)
    original = world.dispatch

    def dispatch(route, payload=None):
        result = original(route, payload)
        if route == "get_screen":
            for stack in result["slots"]:
                if stack.get("id") == "minecraft:bow":
                    stack["damage"] = 0  # repaired since the inventory read
        return result

    world.transport.dispatch = dispatch
    assert sg.bank_spent_gear(world, (1, 2, 3)) == 2
    assert sum(item["id"] == "minecraft:bow" for item in world.pack.values()) == 3
