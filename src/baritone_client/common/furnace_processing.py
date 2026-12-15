"""Blocking furnace batches with verified loading and output collection."""

import time

from .furnace_tending import FURNACE_MENUS
from .utility_blocks import inspect_block, response_data

_BLOCK_MENUS = {
    "minecraft:furnace": {"FurnaceMenu", "FurnaceScreenHandler"},
    "minecraft:blast_furnace": {"BlastFurnaceMenu", "BlastFurnaceScreenHandler"},
    "minecraft:smoker": {"SmokerMenu", "SmokerScreenHandler"},
}


def _screen(client):
    return response_data(client.transport.dispatch("get_screen", {})) or {}


def _click(client, screen, slot, action, button):
    params = {"slot": slot, "type": action, "button": button, "sync_id": screen["sync_id"]}
    token = screen.get("workstation_token")
    if isinstance(token, str) and token:
        params["workstation_token"] = token
    client.transport.dispatch("inventory_click", params)


def _open_furnace(client, position):
    from .container_reads import approach_container, remember_access

    screen = _screen(client)
    sync_id = screen.get("sync_id")
    if type(sync_id) is not int or sync_id < 0 or screen.get("cursor_empty") is False:
        return None
    if sync_id > 0:
        client.transport.dispatch("close_screen", {})
        for _ in range(10):
            if _screen(client).get("sync_id") == 0:
                break
            time.sleep(0.1)
        else:
            return None
    if not approach_container(client, position, allow_recovery_access=True):
        return None
    x, y, z = position
    block = inspect_block(client, x, y, z)
    block_id = block.get("id") if block else None
    if block_id not in _BLOCK_MENUS:
        return None
    client.transport.dispatch("look_at", {"x": x + 0.5, "y": y + 0.5, "z": z + 0.5})
    result = response_data(client.transport.dispatch("interact_block", {
        "x": x, "y": y, "z": z, "expected_block": block_id,
    }))
    if result is None or result.get("accepted") is not True:
        remember_access(client, position, False)
        return None
    for _ in range(30):
        screen = _screen(client)
        sync_id = screen.get("sync_id")
        if type(sync_id) is int and sync_id > 0:
            verified = screen.get("type") in _BLOCK_MENUS[block_id] and screen.get("cursor_empty") is True
            remember_access(client, position, verified)
            return sync_id if verified else None
        time.sleep(0.1)
    remember_access(client, position, False)
    return None


def smelt_in_furnace(client, furnace_pos, input_id, fuel_id, output_id,
                     output_count=1, wait_per_item=10.5) -> bool:
    """Open an existing furnace, then verify additional output in inventory."""
    from .inventory import count_item

    if output_count <= 0:
        return True
    starting_output_count = count_item(client, output_id)
    sync_id = _open_furnace(client, furnace_pos)
    if sync_id is None:
        return False
    try:
        return complete_furnace_batch(
            client, input_id, fuel_id, output_id, output_count, wait_per_item,
            count_output=lambda: count_item(client, output_id),
            starting_output_count=starting_output_count, report=print, expected_sync_id=sync_id,
        )
    finally:
        if _screen(client).get("sync_id") == sync_id:
            client.transport.dispatch("close_screen", {})


def _reserve_furnace_transfer_space(client, data, item, protected_ids, report) -> bool:
    """Reserve a destination before QUICK_MOVE; never discard valuables/fuel."""
    player = [s for s in data.get("slots", []) if 3 <= int(s.get("slot", -1)) < 39]
    if len(player) != 36:
        return False
    capacity = 0
    for slot in player:
        if slot.get("id") in (None, "minecraft:air") or int(slot.get("count", 0)) <= 0:
            capacity += int(item.get("max_count", 64))
        elif (
            slot.get("id") == item.get("id")
            and slot.get("components", {}) == item.get("components", {})
            and slot.get("damage", 0) == item.get("damage", 0)
        ):
            capacity += max(0, int(slot.get("max_count", 64)) - int(slot.get("count", 0)))
    if capacity >= int(item.get("count", 0)):
        return True

    # Banking's general keep-list is not a discard policy: spare equipment
    # and retained working supplies must never be thrown away here. Restrict
    # this fallback to ordinary surplus terrain and refuse all valuable-only
    # inventories. Dropped items remain recoverable until they despawn.
    shedable = {"minecraft:" + name for name in (
        "smooth_basalt", "basalt", "calcite", "granite", "andesite", "diorite",
        "gravel", "netherrack", "tuff", "rotten_flesh", "leaf_litter",
    )}
    candidates = [s for s in player if s.get("id") in shedable and s.get("plain_for_feed") is True
                  and s.get("id") not in protected_ids and int(s.get("count", 0)) > 0]
    if not candidates:
        report("Furnace transfer blocked: no safe inventory capacity")
        return False
    candidate = min(candidates, key=lambda s: int(s.get("count", 0)))
    latest = _screen(client)
    if (latest.get("sync_id") != data["sync_id"] or latest.get("type") != data.get("type")
            or latest.get("cursor_empty") is not True or latest.get("slots") != data.get("slots")):
        return False
    report(f"Inventory full; dropping surplus bulk {candidate['id']} x{candidate['count']} for furnace transfer")
    _click(client, latest, int(candidate["slot"]), "THROW", 1)
    refreshed = _screen(client)
    if refreshed.get("sync_id") != data["sync_id"]:
        return False
    after = next((s for s in refreshed.get("slots", [])
                  if s.get("slot") == candidate["slot"]), None)
    return bool(after is not None and (after.get("id") == "minecraft:air" or after.get("count", 0) == 0))


def complete_furnace_batch(client, input_id, fuel_id, output_id, output_count, wait_per_item,
                           *, count_output, starting_output_count, report, expected_sync_id=None):
    """Run the batch in an already-open furnace using its observed menu ID."""
    target_output_count = starting_output_count + output_count
    menu_id = expected_sync_id

    def read():
        nonlocal menu_id
        data = _screen(client)
        if data.get("type") not in FURNACE_MENUS:
            raise RuntimeError("Smelting requires a verified furnace menu")
        sync_id = data.get("sync_id")
        if type(sync_id) is not int or sync_id < 1 or (menu_id is not None and sync_id != menu_id):
            raise RuntimeError("Furnace menu changed; reconcile before retry")
        menu_id = sync_id
        slots = {int(s["slot"]): s for s in data.get("slots", [])}
        if set(slots) != set(range(39)):
            raise RuntimeError("Incomplete furnace slot evidence")
        return data, slots

    def occupied(item):
        return item.get("id") not in (None, "minecraft:air") and int(item.get("count", 0)) > 0

    def collect(slot):
        data, slots = read()
        item = slots[slot]
        if not occupied(item):
            return True
        if not _reserve_furnace_transfer_space(client, data, item, {input_id, fuel_id, output_id}, report):
            return False
        # Re-read after reserving space. Do not click a stale/empty output.
        latest, fresh = read()
        if not occupied(fresh[slot]):
            return True
        if any(fresh[slot].get(key) != item.get(key) for key in ("id", "components", "damage")):
            return False
        _click(client, latest, slot, "QUICK_MOVE", 0)
        _, after = read()
        return not occupied(after[slot])

    _, slots = read()
    # Finished food is useful now, even if unrelated input is still queued.
    # Collect it before trying to empty the furnace's other compartments.
    if occupied(slots[2]) and not collect(2):
        return False
    if count_output() >= target_output_count:
        return True
    _, slots = read()
    if occupied(slots[0]) and slots[0].get("id") != input_id and not collect(0):
        return False
    _, slots = read()
    from .resources import FURNACE_FUEL_SMELTS
    # Keep existing usable fuel instead of evicting it because its species
    # differs from today's carried fuel. Non-fuel leftovers must be cleared.
    if occupied(slots[1]) and slots[1].get("id") not in FURNACE_FUEL_SMELTS and not collect(1):
        return False
    _, slots = read()
    # Never consume custom or unverified stock, even if its ID matches.
    # Fuel may already be burning, but adding more input could consume a
    # customized fuel stack held in the furnace.
    def plain(slot):
        return slot.get("plain_for_crafting", slot.get("plain_for_feed")) is True

    if any(occupied(slots[i]) and not plain(slots[i]) for i in (0, 1)):
        report("Furnace contains customized or unverified stock")
        return False
    payload = {"sync_id": menu_id, "expected_output": output_id}
    for target, key, item_id in ((0, "input_slot", input_id), (1, "fuel_slot", fuel_id)):
        loaded = slots[target]
        if target == 1 and occupied(loaded):
            continue
        if int(loaded.get("count", 0)) >= int(loaded.get("max_count", 64)):
            continue
        source = next((s for i, s in slots.items() if i >= 3
                       and s.get("id") == item_id and occupied(s) and plain(s)), None)
        if source is not None:
            payload[key] = int(source["slot"])
        elif any(i >= 3 and s.get("id") == item_id and occupied(s) for i, s in slots.items()):
            report("No plain furnace source stack")
            return False
        elif target == 0 and not occupied(loaded):
            report("Missing smelt input in inventory and furnace")
            return False
    if "input_slot" in payload or "fuel_slot" in payload:
        if payload.get("input_slot") == payload.get("fuel_slot") and "input_slot" in payload:
            report("Input and fuel need distinct carried stacks; furnace left unchanged")
            return False
        # The bridge targets input/fuel explicitly. QUICK_MOVE wrongly
        # routes smeltable fuel (such as logs) to the input compartment.
        result = response_data(client.transport.dispatch("smelt_items", payload)) or {}
        if result.get("moved") is not True or result.get("postcondition_verified") is not True:
            report("Furnace loading unverified; reconcile before retry")
            return False

    deadline = time.monotonic() + max(12.0, output_count * wait_per_item + 15.0)
    while time.monotonic() < deadline:
        if count_output() >= target_output_count:
            return True
        _, slots = read()
        if occupied(slots[2]):
            if slots[2].get("id") != output_id or not collect(2):
                return False
            if count_output() >= target_output_count:
                return True
            _, slots = read()
        if any(occupied(slots[i]) and not plain(slots[i]) for i in (0, 1)):
            return False
        # A retained fuel species can run out before this batch finishes.
        # Top up only from fresh evidence of an empty compartment, never
        # replay a previous transfer after an unknown outcome.
        if occupied(slots[0]) and not occupied(slots[1]):
            source = next((s for i, s in slots.items() if i >= 3
                           and s.get("id") == fuel_id and occupied(s) and plain(s)), None)
            if source is not None:
                result = response_data(client.transport.dispatch("smelt_items", {
                    "sync_id": menu_id, "fuel_slot": int(source["slot"]),
                })) or {}
                if result.get("moved") is not True or result.get("postcondition_verified") is not True:
                    report("Furnace refuel unverified; reconcile before retry")
                    return False
        time.sleep(1.0)
    report(f"Timed out waiting for {output_count} {output_id} in furnace output")
    return False
