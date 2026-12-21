"""Armor recovery keeps protection in place without lowering hunt requirements."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import pearl_armor as armor, pearl_armor_kit as kit
from baritone_client.common import escape_kit
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_gear_recycling import HOME, empty, piece
from tests.test_pearl_armor import kit as spares, LEGS
from tests.test_pearl_armor_kit import setup

BOOTS = "minecraft:iron_boots"
_select_sources = armor._candidates


def copper(slot, item=LEGS, damage=0):
    return dict(piece(slot, damage, item), id=kit.copper_piece(item), max_damage=150)


@pytest.fixture
def bare(setup, monkeypatch):
    client, state, calls = setup
    slots = [empty(i) for i in range(36)]
    slots[0] = dict(slot=0, id=kit.COPPER, count=24, plain_for_crafting=True)
    slots[1] = dict(slot=1, id=kit.IRON, count=2, plain_for_crafting=True)
    slots[2] = piece(2, 0, "minecraft:stone_pickaxe")
    slots[3] = dict(slot=3, id="minecraft:stone_sword", count=1, damage=0, max_damage=131)
    worn = [empty(36), empty(37), piece(38, 0, "minecraft:iron_chestplate"), piece(39, 0)]
    data = dict(inventory=slots, armor=worn, snapshot_valid=True)
    client.transport = SimpleNamespace(dispatch=lambda *args: data)
    monkeypatch.setattr(kit, "expedition_shield_status", lambda _: (True, None, 1))

    def craft(_, item):
        calls.append(item)
        iron = item.replace("copper_", "iron_")
        slots[0]["count"] -= dict(kit.ARMOR_PLAN)[iron]
        slots[10] = copper(10, iron)
        return True

    def equip(_, name, item):
        index = 44 - kit.inventory._PLAYER_ARMOR_CONTAINER_SLOTS[name]
        assert worn[index - 36] == empty(index)
        worn[index - 36] = dict(item, slot=index)
        slots[item["slot"]] = empty(item["slot"])

    monkeypatch.setattr(kit, "_craft", craft)
    monkeypatch.setattr(kit, "swap_armor_in", equip)
    return slots, worn


def test_interim_copper_does_not_authorize_hunt_or_repeat(setup, bare):
    client, state, calls = setup
    slots, worn = bare
    for _ in range(2):
        assert not kit.ready_to_hunt(client, state)
        assert armor.needs_resupply(state)
        assert kit.gaps(client) == {BOOTS: 4, LEGS: 7}
        assert [s["id"] for s in worn[:2]] == [kit.copper_piece(BOOTS), kit.copper_piece(LEGS)]
        assert (slots[0]["count"], slots[1]["count"]) == (13, 2)
    assert calls.count(kit.copper_piece(BOOTS)) == calls.count(kit.copper_piece(LEGS)) == 1


@pytest.mark.parametrize("fault", ["custom", "away", "stale", "no_swap", "no_payment", "occupied"])
def test_unknown_interim_craft_stops_before_more_work(setup, bare, monkeypatch, fault):
    client, state, calls = setup
    slots, worn = bare
    if fault == "away":
        monkeypatch.setattr(escape_kit, "_home", lambda *_: False)
    if fault == "custom":
        slots[0]["plain_for_crafting"] = False
    if fault == "stale":
        worn.pop()
    if fault == "no_swap":
        monkeypatch.setattr(kit, "swap_armor_in", lambda *_: None)
    if fault == "no_payment":
        monkeypatch.setattr(kit, "_craft", lambda *_: slots.__setitem__(10, copper(10, BOOTS)) or True)
    if fault == "occupied":
        worn[0], worn[1] = piece(36, 169, BOOTS), piece(37, 200, LEGS)
    assert not kit.ready_to_hunt(client, state)
    assert kit.copper_piece(LEGS) not in calls
    assert not worn[1]["id"].startswith("minecraft:copper")
    assert slots[0]["count"] == (20 if fault == "no_swap" else 24)


def test_stored_iron_can_replace_interim_copper(spares):
    client, state, stock = spares
    client.slots[7] = copper(7)
    stock[0] = piece(0, 32, LEGS)
    assert armor.equip_home_spares(client, state) == 1
    assert client.slots[7] == piece(7, 32, LEGS)


def test_select_best_partner_across_three_home_chests(spares, monkeypatch):
    client, state, _ = spares
    stores = {}
    rows = []
    for x, damage in enumerate((222, 193, 199), 1):
        pos = (x, 70, 0)
        # The menu fixture sends chest slots 0/1 to separate pack slots.
        source = x % 2
        stores[pos] = [empty(i) for i in range(27)]
        stores[pos][source] = piece(source, damage, LEGS)
        rows.append(dict(x=x, y=70, z=0, purpose="general_storage", dimension=armor.gear.OVERWORLD,
                         container_type="minecraft:chest", capacity_slots=27, count=1, metadata_json={}))
    catalog = SimpleNamespace(list_containers=lambda: rows,
                              find_item=lambda *_a, **kw: [] if kw else rows)
    monkeypatch.setattr(armor, "_Stock", lambda _: catalog)
    monkeypatch.setattr(armor, "_candidates", _select_sources)

    def open_chest(bot, pos, **kwargs):
        bot.chest = stores[pos]
        return bot.dispatch("get_screen", {})

    monkeypatch.setattr(armor.gear, "open_verified_container", open_chest)
    assert armor.equip_home_spares(client, state) == 1
    assert [sum(row["count"] for row in stock) for stock in stores.values()] == [1, 0, 0]


@pytest.mark.parametrize("fault", [None, "weak", "custom", "missing", "unverified", "short"])
def test_worn_iron_only_combined_under_verified_cover(spares, monkeypatch, fault):
    client, state, stock = spares
    client.slots[7] = piece(7, 180, LEGS)
    stock[:3] = [piece(0, 220 if fault == "short" else 192, LEGS), empty(1), empty(2)]
    if fault != "missing":
        client.slots[16] = copper(16, damage=140 if fault == "weak" else 3)
        client.slots[16]["plain_for_repair"] = fault != "custom"
    combine = armor.gear._combine

    def check_cover(*args):
        assert client.slots[7] == copper(7, damage=3)
        return combine(*args)

    monkeypatch.setattr(armor.gear, "_combine", check_cover)
    if fault == "unverified":
        monkeypatch.setattr(armor, "swap_armor_in", lambda *_: None)
        with pytest.raises(PacingHoldRequired):
            armor.equip_home_spares(client, state)
        assert len(client.clicks) == 1
    elif fault:
        assert not armor.equip_home_spares(client, state)
        assert not client.clicks and client.slots[7] == piece(7, 180, LEGS)
    else:
        assert armor.equip_home_spares(client, state) == 1
        assert client.slots[7] == piece(7, 30, LEGS)
