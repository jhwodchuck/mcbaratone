"""A crafting table that will not open must not end the craft while another
local table would; torches ask only for the sticks they still need.

Live A1 2026-12-13: the nearest table in the house stood where no ray could
reach its face. Every iron-pickaxe craft opened that one, failed and gave up,
though two tables a few blocks away opened fine, so gold trips stopped.
Placeholder coordinates only.
"""

from types import SimpleNamespace

import pytest

from baritone_client.automator import base_lighting
from baritone_client.common import crafting_workstation as cw
from baritone_client.common import harness_ops, inventory

HERE = (10, 70, 10)
BLOCKED, SECOND, THIRD, FAR = (11, 70, 10), (13, 70, 10), (10, 70, 14), (40, 70, 10)


class Transport:
    def __init__(self, tables):
        self.tables = tables
        self.calls = []

    def dispatch(self, route, payload, **_kwargs):
        self.calls.append(route)
        if route == "get_state":
            x, y, z = HERE
            return {"block_position": {"x": x, "y": y, "z": z}, "dimension": "minecraft:overworld"}
        if route == "find_blocks":
            return {"found": [{"x": x, "y": y, "z": z} for x, y, z in self.tables]}
        return {"status": "ok", "data": {}}


def _client(tables=(BLOCKED, SECOND, THIRD, FAR)):
    return SimpleNamespace(transport=Transport(list(tables)))


def _craft_pickaxe(monkeypatch, client, opens):
    tried, made = [], []
    monkeypatch.setattr(harness_ops, "available", lambda: True)
    carried = {"minecraft:stick": 2, "minecraft:iron_ingot": 3}  # no table carried
    monkeypatch.setattr(inventory, "count_item", lambda _c, item: carried.get(item, 0))
    monkeypatch.setattr(inventory, "get_inventory", lambda _c: dict(carried))
    monkeypatch.setattr(inventory, "_wait_craft_result", lambda _c, item, _target: bool(made))
    monkeypatch.setattr(
        harness_ops, "ensure_crafting_table_open",
        lambda _c, table_pos=None: tried.append(table_pos) or table_pos in opens)
    monkeypatch.setattr(harness_ops, "craft_tool_manual", lambda _c, item: made.append(item) or True)
    monkeypatch.setattr(harness_ops, "craft_recipe_manual", lambda _c, item, *_a, **_k: made.append(item) or True)
    monkeypatch.setattr(
        inventory, "craft",
        lambda c, item, count=1, _real=inventory.craft: (
            _real(c, item, count) if item == "minecraft:iron_pickaxe" else False))
    return tried, made, inventory.craft(client, "minecraft:iron_pickaxe", 1)


def test_a_table_that_will_not_open_hands_the_craft_to_the_next_one(monkeypatch, capsys):
    client = _client()

    tried, made, ok = _craft_pickaxe(monkeypatch, client, opens={SECOND})

    assert ok and made == ["minecraft:iron_pickaxe"]
    assert tried == [BLOCKED, SECOND], "nearest first, then the next"
    assert "would not open" in capsys.readouterr().out
    assert "close_screen" in client.transport.calls


def test_the_blocked_table_is_tried_last_on_the_next_craft(monkeypatch):
    client = _client()
    _craft_pickaxe(monkeypatch, client, opens={SECOND})

    tried, _made, ok = _craft_pickaxe(monkeypatch, client, opens={SECOND})

    assert ok and tried == [SECOND]


def test_the_block_wears_off(monkeypatch):
    client = _client()
    cw.remember_blocked_table(client, BLOCKED)
    clock = [cw.time.monotonic() + cw.BLOCKED_TABLE_SECONDS + 1]
    monkeypatch.setattr(cw.time, "monotonic", lambda: clock[0])

    assert cw.local_crafting_tables(client, client.transport.dispatch("find_blocks", {})["found"])[0] == BLOCKED


def test_only_a_few_tables_are_tried_and_far_ones_never(monkeypatch):
    client = _client((BLOCKED, SECOND, THIRD, (12, 70, 12), FAR))

    tried, made, ok = _craft_pickaxe(monkeypatch, client, opens=set())

    assert not ok and not made
    assert len(tried) == cw.MAX_TABLES_TRIED and FAR not in tried


def test_the_nearest_table_is_still_the_first_choice():
    client = _client()
    found = client.transport.dispatch("find_blocks", {})["found"]

    assert cw.local_crafting_tables(client, found) == [BLOCKED, SECOND, THIRD]
    assert inventory._nearest_local_crafting_table(client, found) == BLOCKED


# -- torches -----------------------------------------------------------------
@pytest.mark.parametrize("carried,sticks,stick_craft", [
    (16, 2, False),   # 2 sticks make the 8 torches still missing
    (0, 2, True),     # 24 missing need 6 sticks
])
def test_torches_ask_only_for_the_sticks_they_still_need(monkeypatch, carried, sticks, stick_craft):
    items = {"minecraft:coal": 8, "minecraft:stick": sticks, "minecraft:torch": carried}
    crafted = []
    monkeypatch.setattr("baritone_client.common.inventory.count_item", lambda _c, item: items.get(item, 0))

    def craft(_client, item, _qty):
        crafted.append(item)
        if item == "minecraft:torch" and items["minecraft:coal"] and items["minecraft:stick"]:
            items["minecraft:coal"] -= 1
            items["minecraft:stick"] -= 1
            items["minecraft:torch"] += 4
        return True

    monkeypatch.setattr("baritone_client.common.inventory.craft", craft)

    base_lighting.ensure_torches(SimpleNamespace(), SimpleNamespace(), 24, (0, 0, 0))

    assert ("minecraft:stick" in crafted) is stick_craft
    if not stick_craft:
        assert items["minecraft:torch"] == 24
