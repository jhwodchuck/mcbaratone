"""Verified actions on an already open brewing stand or enchanting table."""

import time


def _data(response):
    if not isinstance(response, dict) or response.get("status", "ok") != "ok" or response.get("error"):
        raise ValueError("Workstation request failed")
    result = response.get("data", response)
    if not isinstance(result, dict) or result.get("status", "ok") != "ok" or result.get("success") is False or result.get("error"):
        raise ValueError("Missing workstation evidence")
    return result


def inspect(client, kind):
    """Return one complete screen. Slots are menu indices, never pack indices."""
    size = {"brewing": 41, "enchanting": 38}[kind]
    screen = _data(client.transport.dispatch("get_screen", {}))
    slots = screen.get("slots")
    if (type(screen.get("sync_id")) is not int or screen["sync_id"] <= 0
            or not isinstance(screen.get(kind), dict) or not screen.get("workstation_token")
            or screen.get("total_slots") != size or not isinstance(slots, list) or len(slots) != size
            or not all(isinstance(s, dict) and type(s.get("slot")) is int and s["slot"] == i
                       and isinstance(s.get("id"), str) and type(s.get("count")) is int
                       and s["count"] >= 0 and (s["count"] == 0) == (s["id"] == "minecraft:air")
                       for i, s in enumerate(slots))):
        raise ValueError("Incomplete or unsupported workstation menu")
    return screen


def _guard(screen):
    return {key: screen[key] for key in ("sync_id", "workstation_token")}


def click(client, screen, slot, *, action="QUICK_MOVE", button=0):
    """Make one guarded transfer. Reinspect before another click or closing."""
    if (not isinstance(screen.get("workstation_token"), str) or not screen["workstation_token"]
            or type(screen.get("sync_id")) is not int or screen["sync_id"] <= 0
            or type(slot) is not int or not 0 <= slot < screen["total_slots"]
            or action not in ("QUICK_MOVE", "PICKUP") or type(button) is not int or button not in (0, 1)):
        raise ValueError("Invalid workstation click")
    result = _data(client.transport.dispatch("inventory_click", {
        **_guard(screen), "slot": slot, "type": action, "button": button,
    }))
    if result.get("clicked") is not True or result.get("postcondition_verified") is not True:
        raise RuntimeError("Unconfirmed transfer. Reconcile the screen before continuing.")
    return result


def select_enchantment(client, screen, index):
    """Spend on exactly the inspected offer. Leave the output in slot zero."""
    if type(index) is not int or not 0 <= index < 3 or screen.get("cursor_empty") is not True:
        raise ValueError("Invalid index or cursor occupied")
    offer = screen["enchanting"]["offers"][index]
    if offer.get("index") != index or offer.get("available") is not True or not offer.get("clue"):
        raise ValueError("Enchanting offer unavailable")
    result = _data(client.transport.dispatch("select_enchantment", {**_guard(screen), "index": index}))
    if (result.get("enchanted") is not True or result.get("postcondition_verified") is not True
            or result.get("offer") != offer or result.get("sync_id") != screen["sync_id"]):
        raise RuntimeError("Unconfirmed enchantment. Do not repeat the spend.")
    current = inspect(client, "enchanting")
    output = current["slots"][0]
    book = screen["slots"][0]["id"] == "minecraft:book"
    expected = "minecraft:enchanted_book" if book else screen["slots"][0]["id"]
    key = "stored_enchantments" if book else "enchantments"
    if (current["sync_id"] != screen["sync_id"] or output["id"] != expected or output["count"] != 1
            or not any(e.get("id") == offer["clue"] and e.get("level") == offer["clue_level"]
                       for e in output.get(key, []))):
        raise RuntimeError("Enchanting output changed. Reconcile before continuing.")
    return output


def _identity(stack):
    return stack["id"], stack.get("components", {}).get("minecraft:potion_contents")


def wait_for_brew(client, screen, *, timeout=35, guard=None):
    """Observe all predicted bottle changes from a loaded stand. Never clicks."""
    if screen.get("cursor_empty") is not True:
        raise ValueError("Brewing requires an empty cursor")
    expected = {}
    for bottle in screen["brewing"]["bottles"]:
        if bottle.get("can_mix") is not True:
            continue
        slot = bottle["slot"]
        output = _identity(bottle["preview"])
        if (type(slot) is not int or slot not in (0, 1, 2) or slot in expected or not output[1] or output == _identity(screen["slots"][slot])):
            raise ValueError("Missing or unchanged potion preview")
        expected[slot] = output
    if not expected or screen["slots"][3]["count"] != 1:
        raise ValueError("Expected a valid mix with exactly one ingredient")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if guard is not None:
            guard()
        current = inspect(client, "brewing")
        if current["sync_id"] != screen["sync_id"]:
            raise RuntimeError("Brewing menu changed")
        if (current["brewing"].get("ticks_remaining") == 0 and current["cursor_empty"] is True
                and (current["slots"][3]["count"] == 0 or (
                    screen["slots"][3]["id"] == "minecraft:dragon_breath"
                    and current["slots"][3]["id"] == "minecraft:glass_bottle"))
                and all(_identity(current["slots"][i]) == target and current["slots"][i]["count"] == 1
                        for i, target in expected.items())):
            return [current["slots"][i] for i in expected]
        time.sleep(0.25)
    raise TimeoutError("Brew not verified. Inspect bottles, ingredient and fuel before retrying.")


def brew_once(client, screen, ingredient_slot, *, timeout=35):
    """Add one isolated ingredient to a fueled, loaded stand and verify outputs.

    Bottle and fuel placement remain explicit. Blaze powder can move to the
    fuel slot instead of the ingredient slot, so it needs manual placement.
    """
    if (type(ingredient_slot) is not int or not 5 <= ingredient_slot < 41
            or screen.get("cursor_empty") is not True or screen["slots"][3]["count"] != 0
            or screen["brewing"].get("ticks_remaining") != 0 or screen["brewing"].get("fuel", 0) <= 0):
        raise ValueError("Expected a fueled idle brewing stand and an empty ingredient slot")
    source = screen["slots"][ingredient_slot]
    if (source["count"] != 1 or source["id"] == "minecraft:blaze_powder"
            or not any(s["count"] for s in screen["slots"][:3])
            or ingredient_slot not in screen["brewing"].get("ingredient_candidates", [])):
        raise ValueError("Select one compatible ingredient in a player slot")
    click(client, screen, ingredient_slot)
    current = inspect(client, "brewing")
    if current["sync_id"] != screen["sync_id"] or current["slots"][3]["id"] != source["id"]:
        raise RuntimeError("Ingredient placement uncertain. Inspect before continuing.")
    return wait_for_brew(client, current, timeout=timeout)
