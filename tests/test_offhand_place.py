"""Offline placement through the actual shared hand transaction."""

import pytest

from baritone_client.common import harness_ops, offhand_place, path_lighting

TORCH = "minecraft:torch"
CELL = (1, 64, 1)
AIR = "minecraft:air"
STONE = "minecraft:stone"


class Client:
    def __init__(self):
        self.transport = self
        self.state = dict(position=dict(x=0, y=64, z=0), dimension="minecraft:overworld",
                          health=20, food_level=20, screen="none", is_on_ground=True,
                          is_dead=False, is_using_item=False, is_pathing=False, path_calculating=False, velocity=dict(x=0, z=0),
                          has_gui=False, on_fire=False, eyes_in_water=False)
        self.hand = dict(id="minecraft:shield", count=1, component_hash=1)
        self.source = dict(id=TORCH, count=10, component_hash=2, plain_for_crafting=True)
        self.support = STONE
        self.spot = AIR
        self.loaded = True
        self.consume = 1
        self.place = True
        self.clicks = []
        self.swaps = 0
        self.light = 14

    def dispatch(self, route, params):
        if route == "get_state":
            return self.state
        if route == "get_screen":
            return dict(type="InventoryMenu", sync_id=0, cursor_empty=True)
        if route == "get_combat_snapshot":
            return dict(player=self.state, entities=[], radius=12, count=0, skipped_count=0)
        if route == "get_block":
            assert params["x"] == params["z"] == 1
            return dict(id=self.support if params["y"] == 63 else self.spot,
                        block_light=self.light if self.spot == TORCH else 0, loaded=self.loaded)
        if route == "get_inventory":
            items = [dict(slot=i, id=AIR, count=0) for i in range(36)]
            items[0] = dict(slot=0, id="minecraft:iron_pickaxe", count=1, component_hash=3)
            items[9] = dict(self.source, slot=9)
            return dict(snapshot_valid=True, inventory=items, selected_slot=0,
                        offhand=[dict(self.hand, slot=40)])
        if route == "inventory_click":
            assert params["button"] == 40 and params["slot"] == 9
            self.swaps += 1
            self.source, self.hand = self.hand, self.source
            return {}
        if route == "interact_block":
            self.clicks.append(params)
            self.hand["count"] -= self.consume
            if self.place:
                self.spot = self.hand["id"]
            return {"accepted": True}
        raise AssertionError(route)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("MCBARATONE_CONTEXT_OFFHAND", "1")
    monkeypatch.setattr(offhand_place.time, "sleep", lambda _: None)
    monkeypatch.setattr(harness_ops, "_load", lambda: pytest.fail("unexpected fallback"))
    return Client()


@pytest.mark.parametrize("item", [TORCH, "minecraft:cobblestone", "minecraft:birch_planks",
                                  "minecraft:polished_granite"])
def test_exact_guarded_placement(client, item):
    client.source["id"] = item
    assert harness_ops.place_block_exact(client, *CELL, item, allow_break=False)
    assert client.clicks == [dict(x=1, y=63, z=1, hand="OFF_HAND", face="up",
                                  expected_item=item, expected_block=STONE,
                                  expected_dimension="minecraft:overworld",
                                  hit_x=0.5, hit_y=1.0, hit_z=0.5)]
    assert client.swaps == 2 and client.hand["id"] == "minecraft:shield"
    assert client.source["count"] == 9


@pytest.mark.parametrize("item", ["minecraft:piston", "minecraft:chest", "minecraft:oak_slab"])
def test_special_blocks_skip(client, item):
    assert offhand_place.try_place(client, CELL, item) is None
    assert not client.swaps


@pytest.mark.parametrize("field,value", [("loaded", False), ("support", "minecraft:chest"),
                                         ("spot", "minecraft:water"), ("support", AIR)])
def test_unsuitable_site_skips_without_equipping(client, field, value):
    setattr(client, field, value)
    assert offhand_place.try_place(client, CELL, TORCH) is None
    assert not client.swaps


@pytest.mark.parametrize("consume,place", [(0, True), (2, True), (1, False)])
def test_never_retry_uncertain_placement(client, consume, place):
    client.consume, client.place = consume, place
    assert not harness_ops.place_block_exact(client, *CELL, TORCH, allow_break=False)
    assert len(client.clicks) == 1


@pytest.mark.parametrize("safe,light,result", [(False, 14, "unverified"),
                                               (True, 0, "unverified"), (True, 14, "placed")])
def test_path_lighting_keeps_guards(client, monkeypatch, safe, light, result):
    monkeypatch.setattr(path_lighting.inventory, "select_item", lambda *_a, **_kw: pytest.fail("main"))
    monkeypatch.setattr(path_lighting, "_safe_stop", lambda *_: safe)
    monkeypatch.setattr(path_lighting.inventory, "count_item", lambda *_: 10)
    client.light = light
    assert path_lighting._place(client, CELL, CELL, 10, measured=True) == "reserve"
    assert not client.swaps
    assert path_lighting._place(client, CELL, CELL, 4, measured=True) == result
    assert len(client.clicks) == int(safe)
