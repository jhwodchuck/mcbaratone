"""Guarded operations on a menu the caller has deliberately opened.

A failed mutation may still have taken effect. Never repeat it automatically.
The caller owns menu lifetime, recovery and explicit resource budgets.
"""

from __future__ import annotations

import time

from .workstations import _data

AIR = "minecraft:air"
# Input indices precede the result in all six of these vanilla menus.
_OUTPUT = {
    "StonecutterMenu": 1,
    "LoomMenu": 3,
    "AnvilMenu": 2,
    "GrindstoneMenu": 2,
    "SmithingMenu": 3,
    "CartographyTableMenu": 2,
}
_ACTION = {
    "stonecutter_select": ("StonecutterMenu", {"index"}),
    "loom_select": ("LoomMenu", {"index"}),
    "anvil_rename": ("AnvilMenu", {"name"}),
    "crafter_set_slot": ("CrafterMenu", {"slot", "disabled"}),
    "lectern_set_page": ("LecternMenu", {"page"}),
    "lectern_take_book": ("LecternMenu", set()),
    "beacon_effect": ("BeaconMenu", {"primary_effect"}),
}


def _valid_stack(stack):
    return (
        isinstance(stack, dict)
        and isinstance(stack.get("id"), str)
        and stack["id"]
        and type(stack.get("count")) is int
        and stack["count"] >= 0
        and (stack["count"] == 0) == (stack["id"] == AIR)
    )


def get_screen(client):
    """Read the whole menu, including the actual carried stack."""
    screen = _data(client.transport.dispatch("get_screen", {}))
    if (
        not isinstance(screen.get("type"), str)
        or type(screen.get("sync_id")) is not int
        or screen["sync_id"] <= 0
        or not isinstance(screen.get("workstation_token"), str)
        or not screen["workstation_token"]
        or type(screen.get("total_slots")) is not int
        or not isinstance(screen.get("slots"), list)
        or len(screen["slots"]) != screen["total_slots"]
        or not _valid_stack(screen.get("cursor"))
        or screen.get("cursor_empty") is not (screen["cursor"]["count"] == 0)
    ):
        raise ValueError("Incomplete workstation evidence")
    for i, stack in enumerate(screen["slots"]):
        if not _valid_stack(stack) or stack.get("slot") != i:
            raise ValueError("Invalid slot evidence")
    return screen


def _reread(client, before):
    current = get_screen(client)
    if any(current[key] != before[key] for key in ("type", "sync_id", "total_slots")):
        raise RuntimeError("Menu changed during operation")
    return current


def _validate_action(action, screen, args):
    kind, required = _ACTION[action]
    optional = {"secondary_effect"} if action == "beacon_effect" else set()
    if (
        kind != screen["type"]
        or not screen["cursor_empty"]
        or not required <= args.keys() <= required | optional
    ):
        raise ValueError("Wrong menu, occupied cursor or invalid action parameters")
    if "index" in args:
        size = (
            screen.get("visible_recipe_count")
            if action == "stonecutter_select"
            else len(screen.get("selectable_patterns", []))
        )
        if type(size) is not int or type(args["index"]) is not int or not 0 <= args["index"] < size:
            raise ValueError("Choice is not visible")
    if action == "crafter_set_slot":
        i = args["slot"]
        if (
            type(i) is not int
            or not 0 <= i < 9
            or type(args["disabled"]) is not bool
            or screen["slots"][i]["count"]
            or len(screen.get("disabled_slots", [])) != 9
        ):
            raise ValueError("Expected an empty crafter slot")
    if action == "anvil_rename" and (not isinstance(args["name"], str) or len(args["name"]) > 50):
        raise ValueError("Invalid anvil name")
    if action == "lectern_set_page" and (
        type(args["page"]) is not int or not 0 <= args["page"] < screen.get("page_count", 0)
    ):
        raise ValueError("Page is not in this book")
    if action == "beacon_effect" and (
        screen.get("has_payment") is not True
        or not all(isinstance(v, str) and v.startswith("minecraft:") for v in args.values())
    ):
        raise ValueError("Beacon requires payment and named effects")


def _matches(action, screen, args):
    if action == "stonecutter_select":
        return screen.get("selected_recipe_index") == args["index"]
    if action == "loom_select":
        return screen.get("selected_pattern_index") == args["index"]
    if action == "crafter_set_slot":
        return screen["disabled_slots"][args["slot"]] is args["disabled"]
    if action == "lectern_set_page":
        return screen.get("page") == args["page"]
    if action == "lectern_take_book":
        return screen.get("book_present") is False
    if action == "anvil_rename":
        out = screen["slots"][2]
        return out["count"] > 0 and out.get("custom_name", "") == args["name"]
    return (
        screen.get("has_payment") is False
        and screen.get("primary_effect") == args["primary_effect"]
        and screen.get("secondary_effect") == args.get("secondary_effect", "")
    )


def workstation_action(client, action, *, sync_id, workstation_token, **params):
    """Send at most one action and wait for the selected value on that menu."""
    if action not in _ACTION:
        raise ValueError("Unsupported action")
    before = get_screen(client)
    if (
        type(sync_id) is not int
        or before["sync_id"] != sync_id
        or before["workstation_token"] != workstation_token
    ):
        raise RuntimeError("Workstation changed")
    _validate_action(action, before, params)
    if _matches(action, before, params):
        raise ValueError("Requested state already present")
    receipt = _data(
        client.transport.dispatch(
            "workstation_action",
            {"sync_id": sync_id, "workstation_token": workstation_token, "action": action, **params},
        )
    )
    if (
        receipt.get("dispatched") is not True
        or receipt.get("sync_id") != sync_id
        or receipt.get("action") != action
    ):
        raise RuntimeError("Unconfirmed dispatch. Reconcile before continuing.")
    for _ in range(25):
        after = _reread(client, before)
        if _matches(action, after, params):
            return after
        time.sleep(0.08)
    raise TimeoutError("Menu action unconfirmed. Do not repeat the action.")


def inventory_click(client, screen, slot, *, click_type="PICKUP", button=0):
    """Click against the exact supplied snapshot. Return a fresh changed menu."""
    if (
        type(slot) is not int
        or type(button) is not int
        or not 0 <= slot < screen["total_slots"]
        or click_type not in ("PICKUP", "QUICK_MOVE")
        or button not in (0, 1)
    ):
        raise ValueError("Invalid click")
    receipt = _data(
        client.transport.dispatch(
            "inventory_click",
            {
                "sync_id": screen["sync_id"],
                "workstation_token": screen["workstation_token"],
                "slot": slot,
                "type": click_type,
                "button": button,
            },
        )
    )
    if receipt.get("clicked") is not True or receipt.get("postcondition_verified") is not True:
        raise RuntimeError("Unconfirmed click. Inspect the menu and cursor.")
    after = _reread(client, screen)
    if after["workstation_token"] == screen["workstation_token"]:
        raise RuntimeError("Unchanged menu after click")
    return after


def _same(a, b):
    return all(
        a.get(k) == b.get(k) for k in ("id", "components", "custom_name", "damage", "component_hash")
    )


def _require_stack(actual, expected, count):
    if actual["count"] != count or (count > 0 and not _same(actual, expected)):
        raise RuntimeError("Unexpected stack. Stop and reconcile the cursor and both slots.")


def _move(client, screen, source, target, item_id, count):
    """Move to a specified slot, checking both endpoints and cursor after every click."""
    if (
        not screen["cursor_empty"]
        or source == target
        or type(count) is not int
        or not 1 <= count <= 64
        or any(type(i) is not int or not 0 <= i < screen["total_slots"] for i in (source, target))
    ):
        raise ValueError("Invalid transfer")
    src, dst = (screen["slots"][i] for i in (source, target))
    if (
        src["id"] != item_id
        or src["count"] < count
        or (dst["count"] and not _same(src, dst))
        or dst["count"] + count > src["max_count"]
    ):
        raise ValueError("Incompatible stacks or insufficient capacity")
    state = inventory_click(client, screen, source)
    _require_stack(state["slots"][source], src, 0)
    _require_stack(state["slots"][target], dst, dst["count"])
    _require_stack(state["cursor"], src, src["count"])
    partial = count < src["count"]
    for moved in (range(1, count + 1) if partial else (count,)):
        state = inventory_click(client, state, target, button=int(partial))
        _require_stack(state["slots"][source], src, 0)
        _require_stack(state["slots"][target], src, dst["count"] + moved)
        _require_stack(state["cursor"], src, src["count"] - moved)
    if partial:
        state = inventory_click(client, state, source)
        _require_stack(state["slots"][source], src, src["count"] - count)
        _require_stack(state["slots"][target], src, dst["count"] + count)
        _require_stack(state["cursor"], src, 0)
    return state


def place_known_input(client, screen, source_slot, target_slot, *, item_id, count=1):
    """Stage one explicit ingredient, leaving any remainder in its original slot."""
    kind = screen["type"]
    inputs = _OUTPUT.get(kind, {"CrafterMenu": 9, "BeaconMenu": 1}.get(kind, 0))
    start = inputs + int(kind in _OUTPUT)
    if (
        not inputs
        or not 0 <= target_slot < inputs
        or not start <= source_slot < start + 36
        or screen["slots"][target_slot]["count"]
        or (kind == "CrafterMenu" and screen["disabled_slots"][target_slot])
    ):
        raise ValueError("Expected a backpack source and an empty enabled input")
    return _move(client, screen, source_slot, target_slot, item_id, count)


def collect_expected_output(
    client,
    screen,
    *,
    item_id,
    count=1,
    components=None,
    max_levels=None,
    name=None,
    max_damage=None,
    enchantments=None,
):
    """Take a single reviewed result. Never quick-move a repeatable recipe."""
    output = _OUTPUT.get(screen["type"])
    if (
        output is None
        or screen["total_slots"] != output + 37
        or not screen["cursor_empty"]
        or not screen["slots"][0]["count"]
        or type(count) is not int
        or count <= 0
    ):
        raise ValueError("Unexpected result menu")
    if screen["type"] == "AnvilMenu":
        cost = screen.get("anvil_level_cost")
        if (
            type(max_levels) is not int
            or type(cost) is not int
            or not 0 <= cost <= max_levels
            or screen.get("player_level", -1) < cost
        ):
            raise ValueError("Anvil cost exceeds budget or available XP")
    result = screen["slots"][output]
    if (
        result["id"] != item_id
        or result["count"] != count
        or any(result.get("components", {}).get(k) != v for k, v in (components or {}).items())
        or (name is not None and result.get("custom_name") != name)
        or (max_damage is not None and result.get("damage", max_damage + 1) > max_damage)
        or (enchantments is not None and result.get("enchantments") != enchantments)
    ):
        raise ValueError("Unexpected output or components")
    # Expanding or locking a map allocates a new ID when the output is taken.
    transform = result.get("components", {}).get("minecraft:map_post_processing")
    if transform is not None:
        ingredient = {"scale": "minecraft:paper", "lock": "minecraft:glass_pane"}.get(transform)
        original = result["components"].get("minecraft:map_id")
        if (
            screen["type"] != "CartographyTableMenu"
            or item_id != "minecraft:filled_map"
            or count != 1
            or ingredient is None
            or type(original) is not int
            or screen["slots"][0]["id"] != item_id
            or screen["slots"][0].get("components", {}).get("minecraft:map_id") != original
            or screen["slots"][1]["id"] != ingredient
        ):
            raise ValueError("Map operation does not match the original and ingredient")
    # One clear destination avoids merging with a stack of a different identity.
    target = next((s["slot"] for s in screen["slots"][output + 1 :] if not s["count"]), None)
    if target is None:
        raise ValueError("Free one inventory slot before collecting")
    picked = inventory_click(client, screen, output)
    if transform is not None:
        for _ in range(25):
            actual = picked["cursor"]
            components_now = actual.get("components", {})
            new_id = components_now.get("minecraft:map_id")
            if actual["id"] != item_id or actual["count"] != 1:
                raise RuntimeError("Unexpected map cursor")
            if (
                type(new_id) is int
                and new_id != original
                and "minecraft:map_post_processing" not in components_now
                and picked["slots"][1]["count"] == screen["slots"][1]["count"] - 1
            ):
                result = actual
                break
            time.sleep(0.08)
            picked = _reread(client, picked)
        else:
            raise TimeoutError("Map change unconfirmed. Inspect the cursor before continuing.")
    _require_stack(picked["cursor"], result, count)
    if picked["slots"][target]["count"] or picked["slots"][0]["count"] >= screen["slots"][0]["count"]:
        raise RuntimeError("No input consumed or destination changed. Inspect cursor.")
    after = inventory_click(client, picked, target)
    _require_stack(after["cursor"], result, 0)
    _require_stack(after["slots"][target], result, count)
    return after
