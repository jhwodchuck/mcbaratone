"""Home storage for temporary armor after upgrading the worn kit."""

import pytest

from baritone_client.automator import spent_gear as gear
from tests.test_spent_gear import ChestWorld, opened, tool  # noqa: F401


def world(used=27):
    pack = [tool(n, "stone", 0, 0) for n in range(used)]
    pack[0] = dict(tool(0, "copper_boots", 0, 143), plain_for_repair=True)
    pack[10] = dict(tool(10, "copper_chestplate", 3, 176), plain_for_repair=True)
    pack[14] = dict(tool(14, "copper_leggings", 0, 165), plain_for_repair=True)
    worn = [tool(36, "iron_boots", 88, 195), tool(37, "copper_leggings", 2, 165),
            tool(38, "iron_chestplate", 127, 240), tool(39, "iron_helmet", 25, 165)]
    return ChestWorld(pack, free_chest_slots=27, worn=worn)


@pytest.mark.parametrize("used", [26, 27, 28])
def test_store_upgraded_copper_until_departure_has_room(opened, used):
    client = world(used)
    assert gear.bank_spent_gear(client, (2, 70, 3)) == used - 26
    assert len(client.pack) == 26 and 14 in client.pack
    assert all(stack["id"] in {"minecraft:copper_boots", "minecraft:copper_chestplate"}
               for stack in client.chest.values())


@pytest.mark.parametrize("fault", ["missing", "offhand", "unknown", "worn", "wrong", "custom", "twin"])
def test_keep_working_spares_without_equipped_proof(opened, fault):
    client = world()
    client.pack[10]["plain_for_repair"] = False
    if fault == "missing":
        client.worn = []
    if fault == "offhand":
        client.worn[0]["slot"] = 40
    if fault == "unknown":
        del client.worn[0]["damage"]
    if fault == "worn":
        client.worn[0]["damage"] = 131
    if fault == "wrong":
        client.worn[0]["id"] = "minecraft:iron_helmet"
    if fault == "custom":
        client.pack[0]["plain_for_repair"] = False
    if fault == "twin":
        client.worn.append(dict(client.worn[0]))
    assert gear.bank_spent_gear(client, (2, 70, 3)) == 0
    assert not client.clicks


def test_recheck_upgrade_after_opening_chest(opened):
    client = world()
    client.pack[10]["plain_for_repair"] = False

    def dispatch(route, payload=None):
        if route == "get_screen":
            client.worn = []
        return client.dispatch(route, payload)

    client.transport.dispatch = dispatch
    assert gear.bank_spent_gear(client, (2, 70, 3)) == 0
    assert not client.clicks
