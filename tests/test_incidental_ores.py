"""Trips dig the valuable ore they pass, up to a cap (live A1 2026-12-13: no lapis, 5 diamonds)."""

from types import SimpleNamespace

import pytest

from baritone_client.common import incidental_ores as io

LAPIS = "minecraft:lapis_lazuli"
DIAMOND = "minecraft:diamond"


@pytest.fixture
def stock(monkeypatch):
    held = {"carried": {}, "banked": {}}
    monkeypatch.setattr("baritone_client.common.inventory.count_item",
                        lambda _c, item: held["carried"].get(item, 0))
    monkeypatch.setattr("baritone_client.common.piglin_ward._banked_near_home",
                        lambda _s, items: sum(held["banked"].get(i, 0) for i in items))
    return held


def test_with_nothing_held_every_kind_is_wanted_but_diamond_and_emerald_need_iron(stock):
    stone = io.wanted_ores(object(), object(), iron_tier=False)
    iron = io.wanted_ores(object(), object(), iron_tier=True)
    assert stone == io.WANTS["lapis"].ores | io.WANTS["coal"].ores | io.WANTS["copper"].ores
    assert iron == stone | io.WANTS["diamond"].ores | io.WANTS["emerald"].ores
    assert not any("redstone" in ore for ore in iron)


def test_copper_cap_combines_ore_and_ingots_at_home_and_in_pack(stock):
    stock["carried"].update({"minecraft:raw_copper": 12, "minecraft:copper_ingot": 8})
    stock["banked"].update({"minecraft:raw_copper": 40, "minecraft:copper_ingot": 3})
    assert io.WANTS["copper"].ores <= io.wanted_ores(object(), object(), iron_tier=False)
    stock["banked"]["minecraft:copper_ingot"] += 1
    assert io.WANTS["copper"].ores.isdisjoint(io.wanted_ores(object(), object(), iron_tier=True))


@pytest.mark.parametrize("carried, banked, wanted", [
    (0, 0, True), (63, 0, True), (64, 0, False), (40, 23, True), (40, 24, False), (0, 64, False),
])
def test_lapis_is_wanted_below_its_cap(stock, carried, banked, wanted):
    stock["carried"][LAPIS] = carried
    stock["banked"][LAPIS] = banked
    assert (io.WANTS["lapis"].ores <= io.wanted_ores(object(), object(), iron_tier=False)) is wanted


def test_diamonds_stop_at_sixteen(stock):
    stock["carried"][DIAMOND] = 11
    stock["banked"][DIAMOND] = 5
    assert not io.WANTS["diamond"].ores & io.wanted_ores(object(), object(), iron_tier=True)
    stock["banked"][DIAMOND] = 4
    assert io.WANTS["diamond"].ores <= io.wanted_ores(object(), object(), iron_tier=True)


def test_an_unreadable_inventory_wants_nothing(monkeypatch):
    def broken(_c, _item):
        raise RuntimeError("bridge down")

    monkeypatch.setattr("baritone_client.common.inventory.count_item", broken)
    assert io.wanted_ores(object(), object(), iron_tier=True) == frozenset()


@pytest.mark.parametrize("block, iron", [
    ("minecraft:diamond_ore", True), ("minecraft:deepslate_diamond_ore", True),
    ("minecraft:emerald_ore", True), ("minecraft:gold_ore", True), ("minecraft:deepslate_gold_ore", True),
    ("minecraft:lapis_ore", False), ("minecraft:coal_ore", False), ("minecraft:iron_ore", False),
    ("minecraft:stone", False), (None, False),
])
def test_precious_ore_needs_an_iron_tier_pickaxe(block, iron):
    assert io.needs_iron_tier(block) is iron


@pytest.mark.parametrize("tally, text", [
    ({"minecraft:lapis_ore": 2, "minecraft:deepslate_lapis_ore": 1, "minecraft:diamond_ore": 1,
      "minecraft:iron_ore": 5}, "; dug 1 diamond, 3 lapis ore"),
    ({"minecraft:iron_ore": 5}, ""),
    (None, ""),
])
def test_trip_detail_names_incidental_ore(tally, text):
    assert io.dug_detail(SimpleNamespace(ores_dug=tally)) == text


def test_kept_drops_are_never_thrown_away():
    from baritone_client.common.space_reclaim import is_protected
    from baritone_client.common.tunnel_miner import DIGGING_JUNK

    for name in ("diamond", "emerald", "lapis"):
        assert is_protected(io.WANTS[name].drop), name
    # Coal may be banked at home (it still counts toward its cap) but is never trip rubble.
    assert not {want.drop for want in io.WANTS.values()} & DIGGING_JUNK
