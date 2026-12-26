"""Verified home replenishment never invokes an ad hoc iron expedition."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_recovery, armor_upkeep, pearl_armor, pearl_armor_kit as kit
from baritone_client.automator import pearl_supplies
from baritone_client.automator.phases import nether_prep
from baritone_client.common import escape_kit
from tests.test_gear_recycling import HOME, empty, piece

CHEST = "minecraft:iron_chestplate"
PICK = "minecraft:stone_pickaxe"


@pytest.fixture
def setup(monkeypatch):
    state = SimpleNamespace(custom_data={"base_location": HOME})
    client = SimpleNamespace()
    calls = []
    monkeypatch.setattr(kit, "eat_until_hunger", lambda *a, **k: True)
    monkeypatch.setattr(kit, "recover_health", lambda *a, **k: True)
    monkeypatch.setattr(kit.inventory, "equip_best_armor", lambda c: 4)
    monkeypatch.setattr(kit.pack_upkeep, "prepare_departure", lambda *a: calls.append("room") or True, raising=False)
    monkeypatch.setattr(escape_kit, "_home", lambda *a: True)
    monkeypatch.setattr(escape_kit, "_fetch", lambda *a: calls.append("fetch") or True)
    monkeypatch.setattr(escape_kit, "prepare", lambda *a: calls.append("pick") or True)
    monkeypatch.setattr(kit, "_smelt", lambda *a: calls.append("smelt"))
    monkeypatch.setattr(pearl_supplies, "top_up", lambda *a: calls.append("shelter"))
    monkeypatch.setattr(nether_prep.NetherAndBlazeHandler, "_nether_loadout_ready", lambda *a: True)
    monkeypatch.setattr(nether_prep, "ensure_supplies", lambda *a, **kw: pytest.fail("unmanaged mining"))
    return client, state, calls


def test_shortfall_prepares_pick_and_yields_to_managed_iron(setup, monkeypatch):
    client, state, calls = setup
    monkeypatch.setattr(kit, "gaps", lambda _: {PICK: 0, CHEST: 8})
    monkeypatch.setattr(kit.inventory, "count_item", lambda c, item: 0)
    assert not kit.ready_to_hunt(client, state)
    assert pearl_armor.needs_resupply(state)
    assert calls == ["room", "pick", "fetch", "smelt"]


def test_replenished_chestplate_and_space_verified_before_hunt(setup, monkeypatch):
    client, state, calls = setup
    state.custom_data[kit.KEY] = True
    missing = {CHEST: 8}
    monkeypatch.setattr(kit, "gaps", lambda _: dict(missing))
    monkeypatch.setattr(kit.inventory, "count_item", lambda c, item: 8)
    monkeypatch.setattr(kit, "_craft", lambda _, item: calls.append(item) or missing.pop(item))
    assert kit.ready_to_hunt(client, state)
    assert calls == ["room", CHEST, "shelter", "room"]
    assert not pearl_armor.needs_resupply(state)


def test_unconfirmed_craft_does_not_clear_resupply(setup, monkeypatch):
    client, state, calls = setup
    monkeypatch.setattr(kit, "gaps", lambda _: {CHEST: 8})
    monkeypatch.setattr(kit.inventory, "count_item", lambda c, item: 8)
    monkeypatch.setattr(kit, "_craft", lambda _, item: True)
    assert not kit.ready_to_hunt(client, state)
    assert pearl_armor.needs_resupply(state)


def test_full_after_shelter_top_up_defers_departure(setup, monkeypatch):
    client, state, calls = setup
    monkeypatch.setattr(kit, "gaps", lambda _: {})
    monkeypatch.setattr(kit.pack_upkeep, "prepare_departure", lambda *a: False)
    assert not kit.ready_to_hunt(client, state)
    assert calls == ["shelter"] and state.custom_data["pearl_return_for_space"]


def test_no_armor_job_ad_hoc_mining_during_resupply(setup, monkeypatch):
    client, state, calls = setup
    state.custom_data[kit.KEY] = True
    monkeypatch.setattr(armor_recovery, "recover_armor_materials", lambda *a: pytest.fail("unmanaged iron"))
    monkeypatch.setattr(armor_upkeep, "equipped_pieces", lambda c: 2)
    monkeypatch.setattr(armor_upkeep, "needs_freeze_boots", lambda _: False)
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda _: [])
    monkeypatch.setattr(armor_upkeep, "missing_pieces", lambda _: [])
    monkeypatch.setattr(kit.weapon_upkeep, "restore_kit", lambda _: pytest.fail("unmanaged tools"))
    assert not armor_upkeep.run_armor_upkeep(client, state)[0]


def test_missing_armor_worn_pick_and_unreadable_damage(monkeypatch):
    pack = [empty(i) for i in range(36)]
    pack[0] = piece(0, 123, PICK)
    pack[1] = dict(slot=1, id="minecraft:stone_sword", count=1, max_damage=131, damage=50)
    armor = [piece(36, 2, "minecraft:iron_boots"), empty(37), empty(38), piece(39, 1)]
    data = dict(armor=armor, inventory=pack, snapshot_valid=True)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *a: data))
    monkeypatch.setattr(kit, "expedition_shield_status", lambda _: (True, None, 1))
    assert kit.gaps(client) == {CHEST: 8, "minecraft:iron_leggings": 7, PICK: 0}
    del pack[0]["damage"]
    assert kit.gaps(client) is None
    pack[0]["damage"] = 123
    del armor[0]["damage"]
    assert kit.gaps(client) is None


@pytest.mark.parametrize("free,here,expected", [(9, True, True), (2, True, False), (9, False, False)])
def test_resume_in_place_only_after_verified_space(setup, monkeypatch, free, here, expected):
    from baritone_client.common import pearl_shelter
    from tests.test_pack_pressure import pack

    client, state, calls = setup
    monkeypatch.setattr(kit, "gaps", lambda _: {})
    monkeypatch.setattr(kit, "_read", lambda *_: pack(free))
    monkeypatch.setattr(pearl_shelter, "at_partial_site", lambda *_: here)
    assert kit.ready_to_hunt(client, state, local_only=True) is expected
    assert calls == []


def test_end_preparation_preserves_local_scope(setup, monkeypatch):
    from baritone_client.common import pearl_shelter
    from baritone_client.automator.phases import end_game
    from tests.test_pack_pressure import pack

    client, state, calls = setup
    monkeypatch.setattr(kit, "gaps", lambda _: {})
    monkeypatch.setattr(kit, "_read", lambda *_: pack(9))
    monkeypatch.setattr(pearl_shelter, "at_partial_site", lambda *_: True)
    monkeypatch.setattr(pearl_armor, "prepare_home_armor", lambda *_: True)
    monkeypatch.setattr(end_game, "count_item", lambda c, item: 6 if item.endswith("rod") else 0)
    monkeypatch.setattr(end_game, "withdraw_required_from_catalog", lambda *a, **kw: pytest.fail("chest tour"))
    monkeypatch.setattr(end_game, "hunt_endermen", lambda *a, **kw: calls.append(kw["local_only"]))
    assert not end_game.WorldUnlockHandler()._craft_eyes(client, state, None)
    assert calls == [True]
