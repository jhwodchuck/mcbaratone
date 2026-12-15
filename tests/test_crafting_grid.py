from types import SimpleNamespace

import pytest

from baritone_client.common import crafting_grid, harness_ops
from baritone_client.core.exceptions import BridgeResponseTimeout


AIR = ("minecraft:air", 0)
WHEAT = "minecraft:wheat"
BREAD = "minecraft:bread"


def menu_rows(stacks=None, custom=()):
    stacks = stacks or {}
    return [
        {"slot": slot, "id": item, "count": count, "plain_for_feed": count > 0 and slot not in custom}
        for slot in range(46)
        for item, count in (stacks.get(slot, AIR),)
    ]


class GridTransport:
    def __init__(self, stacks, *, player=False, result=None, targets=()):
        self.player = player
        self.result = result
        self.targets = tuple(targets)
        self.slots = dict.fromkeys(range(46), AIR)
        self.slots.update(stacks)
        self.cursor = AIR
        self.calls = []
        self.wrong_menu = False
        self.collect = True
        self.remainders = {}
        self.custom = set()
        self.crafting_evidence = {}
        self.native = lambda _payload: {"crafted": False, "crafts_completed": 0, "retry_safe": True}

    def dispatch(self, route, payload, **kwargs):
        self.calls.append((route, payload))
        if route == "get_screen":
            menu_type = "InventoryMenu" if self.player else "CraftingMenu"
            rows = menu_rows(self.slots, self.custom)
            for slot, eligible in self.crafting_evidence.items():
                rows[slot]["plain_for_crafting"] = eligible
            return {"data": {
                "type": "ChestMenu" if self.wrong_menu else menu_type,
                "sync_id": 0 if self.player else 7,
                "slots": rows,
                "cursor_empty": self.cursor == AIR,
                "cursor": {"id": self.cursor[0], "count": self.cursor[1]},
            }}
        if route == "place_recipe":
            return self.native(payload)
        if route == "close_screen":
            self.player = True
            self.wrong_menu = False
            return {}
        assert route == "inventory_click", route
        slot = payload["slot"]
        assert payload["sync_id"] == (0 if self.player else 7)
        action, button = payload["type"], payload["button"]
        if action == "THROW":
            self.slots[slot] = AIR
        elif action == "QUICK_MOVE" and slot == 0:
            if self.collect:
                for index in self.targets:
                    self.slots[index] = AIR
                self.slots[self.find_empty_slot()] = self.slots[0]
        elif action == "QUICK_MOVE":
            self.slots[self.find_empty_slot()] = self.slots[slot]
            self.slots[slot] = AIR
        elif button == 1:
            assert self.cursor != AIR
            item, count = self.cursor
            self.slots[slot] = item, 1
            self.cursor = (item, count - 1) if count > 1 else AIR
        else:
            self.slots[slot], self.cursor = self.cursor, self.slots[slot]
        if self.result:
            ready = all(self.slots[i] != AIR for i in self.targets)
            for index, remainder in self.remainders.items():
                ready = ready and self.slots[index] != remainder
            self.slots[0] = self.result if ready else AIR
        if slot == 0 and action == "QUICK_MOVE" and self.collect:
            self.slots.update(self.remainders)
        return {"data": {"clicked": True}}

    def find_empty_slot(self):
        return next(slot for slot in range(9 if self.player else 10, 45 if self.player else 46)
                    if self.slots[slot] == AIR)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(crafting_grid.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(harness_ops, "_load", lambda: pytest.fail("loaded the functional harness"))


@pytest.mark.parametrize(
    ("ingredient", "selector", "output"),
    [
        ("minecraft:charcoal", "#coals", "minecraft:torch"),
        ("minecraft:spruce_planks", "_planks", "minecraft:wooden_button"),
        ("minecraft:oak_planks", "#planks", "minecraft:wooden_button"),
    ],
)
def test_unsupported_native_recipe_falls_back_once_and_verifies_collection(ingredient, selector, output):
    transport = GridTransport({10: (ingredient, 2)}, result=(output, 1), targets=(1,))
    assert harness_ops.craft_recipe_manual(SimpleNamespace(transport=transport), output, [(selector, 1)])
    plans = [payload for route, payload in transport.calls if route == "place_recipe"]
    assert [p["placements"] for p in plans] == [[{"selector": ingredient, "grid_slot": 1}]]
    assert (output, 1) in transport.slots.values()
    assert transport.cursor == AIR


def test_missing_selector_does_not_issue_a_native_recipe():
    transport = GridTransport({10: ("minecraft:flint", 2)})
    assert not harness_ops.craft_recipe_manual(
        SimpleNamespace(transport=transport), "minecraft:torch", [("#coals", 1)]
    )
    assert all(route not in {"place_recipe", "inventory_click"} for route, _ in transport.calls)


@pytest.mark.parametrize("outcome", ["timeout", "disconnect", "partial", "unverified", "empty"])
def test_uncertain_native_collection_is_never_replayed(outcome):
    transport = GridTransport({10: (WHEAT, 18)})

    def native(payload):
        if outcome == "timeout":
            raise BridgeResponseTimeout("place_recipe", transport_type="tcp", request_sent=True)
        if outcome == "disconnect":
            raise OSError("connection closed")
        if outcome == "empty":
            return {}
        if outcome == "partial" and payload["crafts"] == 3:
            return {"crafted": True, "crafts_completed": 3}
        return {"retry_safe": False} if outcome == "unverified" else {"error": "no_output"}

    transport.native = native
    error = {"timeout": BridgeResponseTimeout, "disconnect": OSError}.get(outcome, RuntimeError)
    with pytest.raises(error):
        harness_ops.craft_recipe_manual(
            SimpleNamespace(transport=transport), BREAD, [(WHEAT, slot) for slot in (1, 2, 3)], crafts=5
        )
    assert sum(route == "place_recipe" for route, _ in transport.calls) == (2 if outcome == "partial" else 1)
    assert all(route != "inventory_click" for route, _ in transport.calls)


def test_unverified_click_collection_is_never_replayed():
    transport = GridTransport({10: (WHEAT, 3)}, result=(BREAD, 1), targets=(1, 2, 3))
    transport.collect = False
    with pytest.raises(RuntimeError, match="Unverified collection"):
        harness_ops.craft_recipe_manual(
            SimpleNamespace(transport=transport), BREAD, [(WHEAT, slot) for slot in (1, 2, 3)]
        )
    assert sum(route == "inventory_click" and payload["slot"] == 0
               for route, payload in transport.calls) == 1


def test_player_grid_bootstrap_recovers_from_stale_container_and_full_inventory():
    stacks = {slot: ("minecraft:diamond", 64) for slot in range(9, 45)}
    stacks[9] = ("minecraft:dirt", 4)
    stacks[44] = ("minecraft:oak_planks", 4)
    transport = GridTransport(stacks, player=True, result=("minecraft:crafting_table", 1), targets=(1, 2, 3, 4))
    transport.wrong_menu = True
    assert harness_ops.craft_crafting_table_manual(SimpleNamespace(transport=transport))
    clicks = [payload for route, payload in transport.calls if route == "inventory_click"]
    assert clicks[0] == {"slot": 9, "type": "THROW", "button": 1, "sync_id": 0}
    assert transport.slots[9] == ("minecraft:crafting_table", 1)


def test_bamboo_plank_native_recipe_uses_versioned_yield():
    transport = GridTransport({9: ("minecraft:bamboo_block", 2)}, player=True)
    transport.native = lambda _p: {"retry_safe": False}
    with pytest.raises(RuntimeError, match="refusing duplicate"):
        harness_ops.craft_planks_manual(SimpleNamespace(transport=transport), "minecraft:bamboo_planks", 3)
    plans = [payload for route, payload in transport.calls if route == "place_recipe"]
    assert plans == [{
        "expected_output": "minecraft:bamboo_planks", "expected_count": 2, "crafts": 2,
        "placements": [{"selector": "minecraft:bamboo_block", "grid_slot": 1}],
    }]


def test_existing_table_is_verified_without_loading_harness():
    target = {"x": 3, "y": 65, "z": 1}

    class Transport:
        opened = False

        def dispatch(self, route, payload):
            if route == "get_state":
                return {"block_position": {"x": 2, "y": 65, "z": 1}}
            if route == "get_block":
                assert payload == target
                return {"id": "minecraft:crafting_table"}
            if route == "interact_block":
                assert payload == {**target, "expected_block": "minecraft:crafting_table"}
                self.opened = True
                return {}
            assert route == "get_screen"
            return {"type": "CraftingMenu" if self.opened else "InventoryMenu",
                    "sync_id": 7 if self.opened else 0, "cursor_empty": True, "slots": menu_rows()}

    assert harness_ops.ensure_crafting_table_open(SimpleNamespace(transport=Transport()), table_pos=(3, 65, 1))


def test_click_fallback_reclaims_grid_remainders_between_operations():
    cake, milk, bucket = ("minecraft:" + item for item in ("cake", "milk_bucket", "bucket"))
    transport = GridTransport({10: (milk, 2)}, result=(cake, 1), targets=(1,))
    transport.remainders = {1: (bucket, 1)}
    assert harness_ops.craft_recipe_manual(SimpleNamespace(transport=transport), cake, [(milk, 1)], crafts=2)
    assert sum(count for item, count in transport.slots.values() if item == cake) == 2
    clicks = [(payload["slot"], payload["type"]) for route, payload in transport.calls if route == "inventory_click"]
    first_collection = clicks.index((0, "QUICK_MOVE"))
    second_collection = clicks.index((0, "QUICK_MOVE"), first_collection + 1)
    assert (1, "QUICK_MOVE") in clicks[first_collection + 1:second_collection]


def test_click_fallback_never_uses_custom_ingredient():
    transport = GridTransport({10: (WHEAT, 3), 11: (WHEAT, 3)}, result=(BREAD, 1), targets=(1, 2, 3))
    transport.custom.add(10)
    assert harness_ops.craft_recipe_manual(
        SimpleNamespace(transport=transport), BREAD, [(WHEAT, slot) for slot in (1, 2, 3)]
    )
    assert transport.slots[10] == (WHEAT, 3)
    assert not any(route == "inventory_click" and payload["slot"] == 10
                   for route, payload in transport.calls)


def test_full_inventory_does_not_discard_custom_or_unproven_stacks():
    stacks = {slot: ("minecraft:dirt", 64) for slot in range(10, 46)}
    transport = GridTransport(stacks)
    transport.custom.update(stacks)
    client = SimpleNamespace(transport=transport)
    assert crafting_grid.ensure_output_space(client, crafting_grid.read_menu(client)) is None
    assert all(route != "inventory_click" for route, _ in transport.calls)


def test_click_fallback_does_not_collect_unexpected_output():
    transport = GridTransport({10: (WHEAT, 1)}, result=("minecraft:cookie", 1), targets=(1,))
    assert not harness_ops.craft_recipe_manual(
        SimpleNamespace(transport=transport), BREAD, [(WHEAT, 1)]
    )
    assert not any(route == "inventory_click" and payload["slot"] == 0
                   for route, payload in transport.calls)


def test_unstackable_blank_ingredient_uses_crafting_evidence():
    bow, dispenser = "minecraft:bow", "minecraft:dispenser"
    transport = GridTransport({10: (bow, 1)}, result=(dispenser, 1), targets=(5,))
    transport.custom.add(10)
    transport.crafting_evidence[10] = True
    assert harness_ops.craft_recipe_manual(
        SimpleNamespace(transport=transport), dispenser, [(bow, 5)]
    )
    assert (dispenser, 1) in transport.slots.values()


def test_explicit_crafting_ineligibility_overrides_old_feed_evidence():
    transport = GridTransport({10: (WHEAT, 3)})
    transport.crafting_evidence[10] = False
    assert not harness_ops.craft_recipe_manual(
        SimpleNamespace(transport=transport), BREAD, [(WHEAT, 1)]
    )
    assert all(route not in {"place_recipe", "inventory_click"} for route, _ in transport.calls)


@pytest.mark.parametrize(("driver", "args", "stocks", "output", "yield_count"), [
    (harness_ops.craft_tool_manual, ("minecraft:stone_axe",),
     {"minecraft:cobblestone": 3, "minecraft:stick": 2}, "minecraft:stone_axe", 1),
    (harness_ops.craft_armor_manual, ("minecraft:iron_helmet",),
     {"minecraft:iron_ingot": 5}, "minecraft:iron_helmet", 1),
    (harness_ops.craft_chest_manual, (),
     {"minecraft:birch_planks": 6, "minecraft:oak_planks": 2}, "minecraft:chest", 1),
    (harness_ops.craft_furnace_manual, (),
     {"minecraft:blackstone": 8}, "minecraft:furnace", 1),
    (harness_ops.craft_bed_manual, ("minecraft:white_bed",),
     {"minecraft:black_wool": 3, "minecraft:oak_planks": 3}, "minecraft:black_bed", 1),
    (harness_ops.craft_door_manual, ("minecraft:oak_door",),
     {"minecraft:birch_planks": 6}, "minecraft:birch_door", 3),
])
def test_specialized_crafting_drives_catalog_recipe_without_harness(driver, args, stocks, output, yield_count):
    transport = GridTransport({i: entry for i, entry in enumerate(stocks.items(), start=10)})
    requested = []

    def native(payload):
        requested.append((payload["expected_output"], payload["expected_count"]))
        return {"crafted": True, "crafts_completed": 1}

    transport.native = native
    assert driver(SimpleNamespace(transport=transport), *args)
    assert requested == [(output, yield_count)]


@pytest.mark.parametrize("item", ["cobblestone", "redstone", "torch", "quartz"])
def test_banking_eligibility_does_not_authorize_throw(item):
    stacks = {slot: ("minecraft:diamond", 64) for slot in range(9, 45)}
    stacks[9] = ("minecraft:" + item, 4)
    transport = GridTransport(stacks, player=True)
    client = SimpleNamespace(transport=transport)
    assert crafting_grid.ensure_output_space(client, crafting_grid.read_menu(client)) is None
    assert not any(route == "inventory_click" for route, _ in transport.calls)


@pytest.mark.parametrize("player,sync", [(True, 1), (True, False), (False, None), (False, 0)])
def test_ambiguous_craft_screen_fails_closed(player, sync):
    data = GridTransport({}, player=player).dispatch("get_screen", {})["data"]
    data.pop("cursor_empty")
    assert not crafting_grid._cursor_empty(crafting_grid.parse_menu(data))
    data["sync_id"] = sync
    assert crafting_grid.parse_menu(data) is None


@pytest.mark.parametrize("reply", [{}, {"clicked": False}, {"clicked": 1},
                                   {"success": False, "data": {"clicked": True}},
                                   {"status": "error", "data": {"clicked": True}},
                                   {"data": {"clicked": True, "retry_safe": False}}])
def test_unconfirmed_pickup_stops_before_placing_an_ingredient(reply):
    transport = GridTransport({10: (WHEAT, 3)})
    clicks = []

    def dispatch(route, payload, **kwargs):
        if route == "inventory_click":
            clicks.append(payload)
            return reply
        return transport.dispatch(route, payload, **kwargs)

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert not crafting_grid.craft_recipe(client, BREAD, [(WHEAT, i) for i in (1, 2, 3)], try_bridge=False)
    assert clicks == [{"slot": 10, "type": "PICKUP", "button": 0, "sync_id": 7}]
