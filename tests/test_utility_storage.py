from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from baritone_client.common import utility_storage as storage
from baritone_client.common.utility_menus import place_known_input


def stack(count, slot=-1):
    return {
        "id": "minecraft:iron_ingot" if count else "minecraft:air",
        "count": count,
        "max_count": 64,
        "components": {},
        "slot": slot,
    }


def menu(source, target, carried, number, *, kind="ChestMenu", size=63):
    slots = [stack(0, i) for i in range(size)]
    slots[0], slots[size - 36] = stack(source, 0), stack(target, size - 36)
    return dict(
        type=kind,
        workstation="storage",
        slots=slots,
        total_slots=size,
        cursor=stack(carried),
        cursor_empty=carried == 0,
        sync_id=9,
        workstation_token=str(number),
    )


def client(*responses):
    return SimpleNamespace(transport=SimpleNamespace(dispatch=Mock(side_effect=responses)))


@pytest.mark.parametrize(
    "block,kind,size",
    [
        ("chest", "ChestMenu", 90),
        ("trapped_chest", "ChestMenu", 63),
        ("barrel", "ChestMenu", 63),
        ("ender_chest", "ChestMenu", 63),
        ("waxed_oxidized_copper_chest", "ChestMenu", 63),
        ("shulker_box", "ShulkerBoxMenu", 63),
        ("yellow_shulker_box", "ShulkerBoxMenu", 63),
        ("hopper", "HopperMenu", 41),
        ("dispenser", "DispenserMenu", 45),
        ("dropper", "DispenserMenu", 45),
    ],
)
def test_open_checks_capability_block_and_new_menu(block, kind, size):
    data = {"id": "minecraft:" + block}
    opened = menu(1, 0, 0, 0, kind=kind, size=size)
    c = client(
        {"capabilities": {"utility_blocks_v1": True}},
        data,
        {"sync_id": 0, "cursor_empty": True},
        {"accepted": True},
        opened,
        opened,
        data,
    )
    assert storage.open_utility_storage(c, (2, 3, 4)) == opened
    params = c.transport.dispatch.call_args_list[3].args[1]
    assert params["expected_item"] == "minecraft:air" and params["expected_block"] == data["id"]


def move(c, quantity):
    return storage.verified_transfer(
        c,
        source_slot=0,
        target_slot=27,
        item_id="minecraft:iron_ingot",
        quantity=quantity,
        sync_id=9,
        workstation_token="0",
    )


OK = {"clicked": True, "postcondition_verified": True}


@pytest.mark.parametrize("quantity", [2, 4])
def test_quantity_uses_fresh_tokens_and_verifies_both_slots(quantity):
    results = [menu(4, 0, 0, 0), OK, menu(0, 0, 4, 1)]
    if quantity == 4:
        results.extend([OK, menu(0, 4, 0, 2)])
    else:
        results.extend([OK, menu(0, 1, 3, 2), OK, menu(0, 2, 2, 3), OK, menu(2, 2, 0, 4)])
    c = client(*results)
    assert move(c, quantity) == quantity
    clicks = [
        call.args[1]
        for call in c.transport.dispatch.call_args_list
        if call.args[0] == "inventory_click"
    ]
    assert [p["workstation_token"] for p in clicks] == list(map(str, range(len(clicks))))
    assert [p["slot"] for p in clicks] == ([0, 27] if quantity == 4 else [0, 27, 27, 0])


def test_input_pickup_proves_cursor_identity():
    start = menu(0, 1, 0, 0, kind="StonecutterMenu", size=38)
    picked = menu(0, 0, 1, 1, kind="StonecutterMenu", size=38)
    placed = menu(1, 0, 0, 2, kind="StonecutterMenu", size=38)
    c = client(OK, picked, OK, placed)
    assert place_known_input(c, start, 2, 0, item_id="minecraft:iron_ingot") == placed
    bad = deepcopy(picked)
    bad["cursor"]["id"] = "minecraft:dirt"
    c = client(OK, bad)
    with pytest.raises(RuntimeError, match="Unexpected"):
        place_known_input(c, start, 2, 0, item_id="minecraft:iron_ingot")
    assert c.transport.dispatch.call_count == 2


def test_stale_or_uncertain_does_not_mutate_again():
    with pytest.raises(ValueError):
        move(client(menu(4, 0, 0, 1)), 4)
    c = client(menu(4, 0, 0, 0), {"clicked": True, "postcondition_verified": False})
    with pytest.raises(RuntimeError):
        move(c, 4)
    assert c.transport.dispatch.call_count == 2
    c = client(menu(4, 0, 0, 0), OK, menu(0, 0, 4, 1), OK, menu(0, 3, 0, 2))
    with pytest.raises(RuntimeError):
        move(c, 4)
    assert c.transport.dispatch.call_count == 5
