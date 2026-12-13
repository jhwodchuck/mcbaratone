"""A fully armoured bot with spare iron swaps its stone sword for an iron one."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_upkeep, weapon_upkeep


def _client(items):
    def dispatch(route, _payload):
        if route == "get_inventory":
            return {"inventory": [dict(i, slot=n) for n, i in enumerate(items)]}
        return {}

    return SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))


STONE = {"id": "minecraft:stone_sword", "count": 1, "damage": 40, "max_damage": 131}
INGOTS = {"id": "minecraft:iron_ingot", "count": 31}
STICKS = {"id": "minecraft:stick", "count": 6}
PLANKS = {"id": "minecraft:oak_planks", "count": 2}


def _iron(damage=0):
    return {"id": "minecraft:iron_sword", "count": 1, "damage": damage, "max_damage": 250}


def test_live_a1_kit_is_ready_for_an_iron_sword():
    # 2026-12-13: stone sword at 91/131, 31 ingots and 6 sticks carried.
    assert weapon_upkeep.sword_upgrade_ready(_client([STONE, INGOTS, STICKS]))


@pytest.mark.parametrize("items,ready", [
    ([STONE, dict(INGOTS, count=2), STICKS], True),
    ([STONE, dict(INGOTS, count=1), STICKS], False),
    ([STONE, INGOTS, PLANKS], True),
    ([STONE, INGOTS, dict(PLANKS, count=1)], False),
    ([STONE, INGOTS], False),
    ([_iron(), INGOTS, STICKS], False),
    ([_iron(250 - weapon_upkeep.WORN_OUT_USES), INGOTS, STICKS], True),
    ([{"id": "minecraft:diamond_sword", "count": 1}, INGOTS, STICKS], False),
    ([], False),
])
def test_upgrade_needs_two_ingots_stick_wood_and_no_durable_iron_sword(items, ready):
    assert weapon_upkeep.sword_upgrade_ready(_client(items)) is ready


def test_upgrade_reports_only_a_sword_it_can_see(monkeypatch):
    items = [STONE, INGOTS, STICKS]
    monkeypatch.setattr("baritone_client.common.inventory.craft", lambda *_a: True)
    assert weapon_upkeep.upgrade_sword(_client(items)) == ""

    def craft(_client, item, count):
        assert (item, count) == ("minecraft:iron_sword", 1)
        items.append(_iron())
        return True

    monkeypatch.setattr("baritone_client.common.inventory.craft", craft)
    assert weapon_upkeep.upgrade_sword(_client(items)) == "iron_sword"
    assert not weapon_upkeep.sword_upgrade_ready(_client(items))


def _dressed(monkeypatch, worn=4):
    monkeypatch.setattr(armor_upkeep, "equipped_pieces", lambda _c: worn)
    monkeypatch.setattr(armor_upkeep, "needs_freeze_boots", lambda _c: False)
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda _c: [])
    monkeypatch.setattr("baritone_client.common.inventory.equip_best_armor", lambda _c: worn)


def test_armour_upkeep_offers_and_crafts_the_iron_sword_once_dressed(monkeypatch):
    _dressed(monkeypatch)
    items = [STONE, INGOTS, STICKS]
    client = _client(items)
    crafted = []

    def craft(_client, item, _count):
        crafted.append(item)
        items.append(_iron())
        return True

    monkeypatch.setattr("baritone_client.common.inventory.craft", craft)
    signals = SimpleNamespace(health=20.0, observed=True)
    offer = armor_upkeep.select_armor_opportunity(client, signals, True)
    assert offer is not None and offer.score == 175 and "iron sword" in offer.reason

    success, detail, _before, _after = armor_upkeep.run_armor_upkeep(client, None)
    assert success and "iron_sword" in detail
    assert crafted == ["minecraft:iron_sword"]
    assert armor_upkeep.select_armor_opportunity(client, signals, True) is None


def test_missing_armour_keeps_the_iron_for_armour(monkeypatch):
    _dressed(monkeypatch, worn=3)
    monkeypatch.setattr(armor_upkeep, "unworn_carried_pieces", lambda _c: [])
    monkeypatch.setattr(armor_upkeep, "needs_armor", lambda _c: True)
    offer = armor_upkeep.select_armor_opportunity(
        _client([STONE, INGOTS, STICKS]), SimpleNamespace(health=20.0, observed=True), True)
    assert offer is not None and "armour worn" in offer.reason


def test_armour_run_never_spends_ingots_on_a_sword_while_undressed(monkeypatch):
    _dressed(monkeypatch, worn=3)
    monkeypatch.setattr(armor_upkeep, "_run_armor", lambda _c, _s: (False, "no armour made", 3, 3))
    crafted = []
    monkeypatch.setattr("baritone_client.common.inventory.craft",
                        lambda _c, item, _n: crafted.append(item) or True)
    success, _detail, _b, _a = armor_upkeep.run_armor_upkeep(_client([STONE, INGOTS, STICKS]), None)
    assert not success and crafted == []
