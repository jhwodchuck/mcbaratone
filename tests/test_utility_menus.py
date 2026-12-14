from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from baritone_client.common import utility_menus as menus
from baritone_client.transport.tcp_protocol import READ_ONLY_ROUTES, is_traced_command


def stack(item=menus.AIR, count=0, **extra):
    return {"id": item, "count": count, "max_count": 64, **extra}


def menu(kind, **fields):
    size = menus._OUTPUT.get(kind, 0) + 37
    return dict(
        type=kind,
        sync_id=7,
        workstation_token="v1",
        cursor_empty=True,
        cursor=stack(),
        total_slots=size,
        slots=[stack(slot=i) for i in range(size)],
        **fields,
    )


def transport(*results):
    return SimpleNamespace(transport=SimpleNamespace(dispatch=Mock(side_effect=results)))


def click():
    return {"clicked": True, "postcondition_verified": True}


@pytest.mark.parametrize(
    "action,kind,params,before,after",
    [
        (
            "stonecutter_select",
            "StonecutterMenu",
            {"index": 1},
            {"selected_recipe_index": -1, "visible_recipe_count": 3},
            {"selected_recipe_index": 1},
        ),
        (
            "loom_select",
            "LoomMenu",
            {"index": 0},
            {"selected_pattern_index": -1, "selectable_patterns": ["minecraft:cross"]},
            {"selected_pattern_index": 0},
        ),
        (
            "crafter_set_slot",
            "CrafterMenu",
            {"slot": 0, "disabled": True},
            {"disabled_slots": [False] * 9},
            {"disabled_slots": [True] + [False] * 8},
        ),
        ("lectern_set_page", "LecternMenu", {"page": 1}, {"page": 0, "page_count": 2}, {"page": 1}),
        ("lectern_take_book", "LecternMenu", {}, {"book_present": True}, {"book_present": False}),
        (
            "beacon_effect",
            "BeaconMenu",
            {"primary_effect": "minecraft:speed"},
            {"has_payment": True},
            {"has_payment": False, "primary_effect": "minecraft:speed", "secondary_effect": ""},
        ),
        ("anvil_rename", "AnvilMenu", {"name": "Favorite"}, {}, {}),
    ],
)
def test_action_polls_only_reads_and_matches_requested_state(
    monkeypatch, action, kind, params, before, after
):
    monkeypatch.setattr(menus.time, "sleep", lambda _: None)
    initial = menu(kind, **before)
    result = {**deepcopy(initial), **after, "workstation_token": "v2"}
    if kind == "AnvilMenu":
        result["slots"][2] = stack("minecraft:iron_pickaxe", 1, slot=2, custom_name="Favorite")
    c = transport(initial, dict(dispatched=True, sync_id=7, action=action), initial, result)
    assert menus.workstation_action(c, action, sync_id=7, workstation_token="v1", **params) == result
    assert [call.args[0] for call in c.transport.dispatch.call_args_list].count(
        "workstation_action"
    ) == 1


@pytest.mark.parametrize("kind,index", list(menus._OUTPUT.items()))
def test_single_output_goes_to_an_empty_player_slot(kind, index):
    before = menu(kind, player_level=8, anvil_level_cost=4)
    before["slots"][0] = stack("minecraft:stone", 1, slot=0)
    out = stack("minecraft:stone_slab", 2, slot=index, components={"example": 3})
    before["slots"][index] = out
    picked = menu(kind)
    picked.update(workstation_token="v2", cursor=out, cursor_empty=False)
    stored = menu(kind)
    stored.update(workstation_token="v3")
    stored["slots"][index + 1] = {**out, "slot": index + 1}
    c = transport(click(), picked, click(), stored)
    actual = menus.collect_expected_output(
        c, before, item_id=out["id"], count=2, max_levels=4, components={"example": 3}
    )
    assert actual == stored
    assert [
        call.args[1]["workstation_token"]
        for call in c.transport.dispatch.call_args_list
        if call.args[0] == "inventory_click"
    ] == ["v1", "v2"]


def test_reject_spending_above_cap_or_changed_result_before_click():
    c = transport()
    before = menu("AnvilMenu", player_level=8, anvil_level_cost=4)
    before["slots"][0] = stack("minecraft:iron_pickaxe", 1, slot=0, damage=180)
    before["slots"][2] = stack("minecraft:iron_pickaxe", 1, slot=2, damage=110)
    for expected in (
        {"max_levels": 3},
        {"max_levels": 5, "max_damage": 109},
        {"max_levels": 5, "name": "Other"},
    ):
        with pytest.raises(ValueError):
            menus.collect_expected_output(c, before, item_id="minecraft:iron_pickaxe", **expected)
    c.transport.dispatch.assert_not_called()


def test_reject_wrong_trim_and_map_identity():
    for kind, key in (("SmithingMenu", "minecraft:trim"), ("CartographyTableMenu", "minecraft:map_id")):
        before = menu(kind)
        before["slots"][0] = stack("minecraft:stone", 1, slot=0)
        before["slots"][menus._OUTPUT[kind]] = stack("minecraft:stone", 1, components={key: 8})
        with pytest.raises(ValueError, match="components"):
            menus.collect_expected_output(
                transport(), before, item_id="minecraft:stone", components={key: 9}
            )


def test_stale_or_unverified_action_never_replayed():
    for receipt in ({"dispatched": False}, {"success": False}, {"status": "error"}):
        c = transport(menu("LoomMenu", selectable_patterns=["minecraft:cross"]), receipt)
        with pytest.raises((ValueError, RuntimeError)):
            menus.workstation_action(c, "loom_select", sync_id=7, workstation_token="v1", index=0)
        assert c.transport.dispatch.call_count == 2
    c = transport(menu("AnvilMenu"))
    with pytest.raises(RuntimeError, match="changed"):
        menus.workstation_action(c, "anvil_rename", sync_id=7, workstation_token="stale", name="A")
    assert c.transport.dispatch.call_count == 1


@pytest.mark.parametrize("route", ["edit_sign", "workstation_action"])
def test_new_routes_are_mutations(route):
    assert route not in READ_ONLY_ROUTES and is_traced_command(route)


@pytest.mark.parametrize("operation,ingredient", [("scale", "paper"), ("lock", "glass_pane")])
def test_cartography_observes_processed_map_before_storing(monkeypatch, operation, ingredient):
    monkeypatch.setattr(menus.time, "sleep", lambda _: None)
    before = menu("CartographyTableMenu")
    item = "minecraft:filled_map"
    before["slots"][0] = stack(item, 1, slot=0, components={"minecraft:map_id": 3})
    before["slots"][1] = stack("minecraft:" + ingredient, 1, slot=1)
    preview = {"minecraft:map_id": 3, "minecraft:map_post_processing": operation}
    before["slots"][2] = stack(item, 1, slot=2, components=preview)
    pending = menu("CartographyTableMenu")
    pending.update(
        cursor_empty=False, cursor=stack(item, 1, components=preview), workstation_token="v2"
    )
    ready = deepcopy(pending)
    ready.update(cursor=stack(item, 1, components={"minecraft:map_id": 4}), workstation_token="v3")
    stored = menu("CartographyTableMenu")
    stored.update(workstation_token="v4")
    stored["slots"][3] = {**ready["cursor"], "slot": 3}
    c = transport(click(), pending, ready, click(), stored)
    assert menus.collect_expected_output(c, before, item_id=item, components=preview) == stored
    assert c.transport.dispatch.call_args_list[-2].args[1]["workstation_token"] == "v3"
    wrong = deepcopy(before)
    wrong["slots"][1]["id"] = "minecraft:map"
    with pytest.raises(ValueError, match="Map operation"):
        menus.collect_expected_output(transport(), wrong, item_id=item, components=preview)
