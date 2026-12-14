"""Guarded beacon and conduit activation with observed effects."""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Mapping, Tuple

from .utility_blocks import inspect_block
from .utility_menus import get_screen, place_known_input, workstation_action

_BEACON_PAYMENTS = {
    "minecraft:iron_ingot",
    "minecraft:gold_ingot",
    "minecraft:emerald",
    "minecraft:diamond",
    "minecraft:netherite_ingot",
}
_BEACON_BLOCKS = {
    "minecraft:iron_block",
    "minecraft:gold_block",
    "minecraft:emerald_block",
    "minecraft:diamond_block",
    "minecraft:netherite_block",
}
_CONDUIT_BLOCKS = {
    "minecraft:prismarine",
    "minecraft:prismarine_bricks",
    "minecraft:dark_prismarine",
    "minecraft:sea_lantern",
}


def _position(value: Any) -> Tuple[int, int, int]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or any(type(v) is not int for v in value)
    ):
        raise ValueError("position must contain three integer coordinates")
    return tuple(value)


def _guard(guard: Callable[[], Any]) -> None:
    if not callable(guard):
        raise ValueError("guard must be callable")
    guard()


def _read(client: Any, position: Tuple[int, int, int]) -> Dict[str, Any]:
    value = inspect_block(client, *position)
    if not isinstance(value, dict) or value.get("loaded") is False:
        raise RuntimeError(f"Block evidence unavailable at {position}")
    return value


def _dispatch(client: Any, route: str, payload: Mapping[str, Any]) -> Dict[str, Any]:
    try:
        result = client.transport.dispatch(route, dict(payload))
    except Exception as exc:
        raise RuntimeError(f"{route} failed; inspect before retry") from exc
    if (
        not isinstance(result, dict)
        or result.get("success") is False
        or result.get("status") == "error"
        or result.get("error")
        or result.get("errors")
    ):
        raise RuntimeError(f"{route} returned an error; inspect before retry")
    data = result.get("data", result)
    if not isinstance(data, dict):
        raise RuntimeError(f"{route} returned malformed evidence")
    return data


def _inventory(client: Any) -> Dict[str, Any]:
    data = _dispatch(client, "get_inventory", {})
    slots = data.get("inventory")
    if data.get("snapshot_valid") is not True or not isinstance(slots, list) or len(slots) != 36:
        raise RuntimeError("Inventory snapshot is incomplete")
    if any(
        not isinstance(s, dict)
        or type(s.get("slot")) is not int
        or type(s.get("count")) is not int
        or s["count"] < 0
        or not isinstance(s.get("id"), str)
        for s in slots
    ):
        raise RuntimeError("Inventory slot evidence is malformed")
    return data


def _open_beacon(
    client: Any, position: Tuple[int, int, int], guard: Callable[[], Any]
) -> Dict[str, Any]:
    initial = _dispatch(client, "get_screen", {})
    state = _dispatch(client, "get_state", {})
    if (
        initial.get("type") != "InventoryMenu"
        or initial.get("sync_id") != 0
        or initial.get("cursor_empty") is not True
        or state.get("main_hand") != "minecraft:air"
    ):
        raise RuntimeError("Beacon activation requires sync_id 0, empty cursor, and empty main hand")
    _guard(guard)
    opened = _dispatch(
        client,
        "interact_block",
        {
            "x": position[0],
            "y": position[1],
            "z": position[2],
            "expected_block": "minecraft:beacon",
            "expected_item": "minecraft:air",
        },
    )
    if opened.get("accepted") is not True:
        raise RuntimeError("Beacon interaction declined")
    deadline = time.monotonic() + 3.0
    while True:
        try:
            screen = get_screen(client)
            if screen.get("type") == "BeaconMenu":
                return screen
        except (RuntimeError, ValueError, KeyError):
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError("Matching beacon menu did not open")
        time.sleep(0.05)


def _close_beacon(client: Any) -> Dict[str, Any]:
    _dispatch(client, "close_screen", {})
    deadline = time.monotonic() + 2.0
    while True:
        screen = _dispatch(client, "get_screen", {})
        if (
            screen.get("type") == "InventoryMenu"
            and screen.get("sync_id") == 0
            and screen.get("cursor_empty") is True
        ):
            return screen
        if time.monotonic() >= deadline:
            raise RuntimeError("Beacon menu did not close with an empty cursor")
        time.sleep(0.05)


def _menu_inventory_slot(inventory_slot: int) -> int:
    if 9 <= inventory_slot <= 35:
        return inventory_slot - 8
    if 0 <= inventory_slot <= 8:
        return inventory_slot + 28
    raise ValueError("payment must come from a main inventory or hotbar slot")


def _count(inventory: Mapping[str, Any], item_id: str) -> int:
    return sum(slot["count"] for slot in inventory["inventory"] if slot["id"] == item_id)


def _effect(client: Any, effect: str, *, timeout: float = 9.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        state = _dispatch(client, "get_state", {})
        effects = state.get("effects")
        if isinstance(effects, list):
            found = next(
                (row for row in effects if isinstance(row, dict) and row.get("id") == effect), None
            )
            if found and type(found.get("duration")) is int and found["duration"] > 0:
                return {
                    "id": effect,
                    "duration": found["duration"],
                    "amplifier": found.get("amplifier"),
                }
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Player effect {effect} not observed")
        time.sleep(0.1)


def _activate_beacon(client: Any, job: Mapping[str, Any], guard: Callable[[], Any]) -> Dict[str, Any]:
    position = _position(job.get("position"))
    payment = job.get("payment")
    source_slot = job.get("source_slot")
    primary = job.get("primary_effect")
    secondary = job.get("secondary_effect")
    if payment not in _BEACON_PAYMENTS or type(source_slot) is not int or not 0 <= source_slot < 36:
        raise ValueError("beacon activation requires an allowed exact payment and source_slot")
    if not isinstance(primary, str) or not primary.startswith("minecraft:"):
        raise ValueError("primary_effect must be a namespaced effect ID")
    if secondary is not None and (
        not isinstance(secondary, str) or not secondary.startswith("minecraft:")
    ):
        raise ValueError("secondary_effect must be a namespaced effect ID or null")
    beacon = _read(client, position)
    if beacon.get("id") != "minecraft:beacon":
        raise ValueError("position is not a beacon")
    screen = _open_beacon(client, position, guard)
    if screen["type"] != "BeaconMenu" or screen.get("levels", 0) < (4 if secondary else 1):
        raise ValueError("Beacon menu or pyramid levels do not support requested effect selection")
    if screen.get("primary_effect") == primary and screen.get("secondary_effect", "") == (
        secondary or ""
    ):
        raise ValueError("Requested effects already selected")
    inventory = _inventory(client)
    if source_slot >= len(inventory["inventory"]):
        raise ValueError("payment source slot is unavailable")
    stack = inventory["inventory"][source_slot]
    if stack["id"] != payment or stack["count"] < 1:
        raise ValueError("source slot does not contain the approved payment")
    before_payment = _count(inventory, payment)
    before_effect = _dispatch(client, "get_state", {}).get("effects", [])
    _guard(guard)
    current = get_screen(client)
    if (
        current["sync_id"] != screen["sync_id"]
        or current["workstation_token"] != screen["workstation_token"]
    ):
        raise RuntimeError("Beacon menu changed during preflight")
    staged = place_known_input(
        client, screen, _menu_inventory_slot(source_slot), 0, item_id=payment, count=1
    )
    if staged["slots"][0]["id"] != payment or staged["slots"][0]["count"] != 1:
        raise RuntimeError("Exact beacon payment was not staged")
    _guard(guard)
    action_params = {"primary_effect": primary}
    if secondary is not None:
        action_params["secondary_effect"] = secondary
    selected = workstation_action(
        client,
        "beacon_effect",
        sync_id=staged["sync_id"],
        workstation_token=staged["workstation_token"],
        **action_params,
    )
    after_inventory = _inventory(client)
    if _count(after_inventory, payment) != before_payment - 1:
        raise RuntimeError("Beacon payment consumption did not match the single approved item")
    if selected.get("primary_effect") != primary or selected.get("secondary_effect", "") != (
        secondary or ""
    ):
        raise RuntimeError("Beacon effect choice did not appear on the observed menu")
    effect = _effect(client, primary)
    if secondary:
        _effect(client, secondary)
    closed = _close_beacon(client)
    return {
        "action": "activate",
        "verified": True,
        "evidence": {
            "position": list(position),
            "levels": screen["levels"],
            "payment": payment,
            "payment_count_before": before_payment,
            "payment_count_after": _count(after_inventory, payment),
            "primary_effect": effect,
            "secondary_effect": secondary,
            "effects_before": before_effect,
            "menu": selected,
            "closed_screen": closed,
        },
    }


def _check_conduit(client: Any, position: Tuple[int, int, int]) -> Dict[str, Any]:
    block = _read(client, position)
    if block.get("id") != "minecraft:conduit":
        raise ValueError("position is not a conduit")
    entity = block.get("block_entity")
    if not isinstance(entity, dict) or type(entity.get("active")) is not bool:
        raise RuntimeError("Conduit active state is unavailable")
    return block


def _check_power(
    client: Any,
    family: str,
    position: Tuple[int, int, int],
    effect: str | None,
    guard: Callable[[], Any],
) -> Dict[str, Any]:
    if family == "beacon":
        block = _read(client, position)
        if block.get("id") != "minecraft:beacon":
            raise ValueError("position is not a beacon")
        screen = _open_beacon(client, position, guard)
        try:
            active = screen.get("primary_effect")
            if not isinstance(active, str) or not active or screen.get("levels", 0) < 1:
                raise RuntimeError("Beacon has no active primary effect")
            chosen = effect or active
            if chosen not in (active, screen.get("secondary_effect")):
                raise ValueError("Effect is not selected on this beacon")
        finally:
            _close_beacon(client)
        observed = _effect(client, chosen)
        return {
            "action": "check_power",
            "verified": True,
            "evidence": {
                "position": list(position),
                "levels": screen.get("levels"),
                "primary_effect": active,
                "player_effect": observed,
            },
        }
    block = _check_conduit(client, position)
    if block["block_entity"]["active"] is not True:
        raise RuntimeError("Conduit is not active")
    state = _dispatch(client, "get_state", {})
    effects = state.get("effects")
    if not isinstance(effects, list):
        raise RuntimeError("Player effects are unavailable")
    conduit_effect = next(
        (
            row
            for row in effects
            if isinstance(row, dict)
            and row.get("id") == "minecraft:conduit_power"
            and row.get("duration", 0) > 0
        ),
        None,
    )
    if conduit_effect is None:
        raise RuntimeError("Conduit power effect is not active on the player")
    return {
        "action": "check_power",
        "verified": True,
        "evidence": {"position": list(position), "active": True, "player_effect": conduit_effect},
    }


def _build_frame(
    client: Any, family: str, job: Mapping[str, Any], guard: Callable[[], Any]
) -> Dict[str, Any]:
    blocks = job.get("blocks")
    costs = job.get("costs")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 64:
        raise ValueError("build_frame requires one to 64 explicit block placements")
    allowed = _BEACON_BLOCKS if family == "beacon" else _CONDUIT_BLOCKS
    if not isinstance(costs, Mapping) or any(
        not isinstance(k, str) or type(v) is not int or v < 0 for k, v in costs.items()
    ):
        raise ValueError("costs must explicitly approve item counts")
    planned = []
    totals: Dict[str, int] = {}
    positions = set()
    center = _position(job.get("position"))
    for entry in blocks:
        if not isinstance(entry, Mapping):
            raise ValueError("frame entries must be objects")
        position = _position(entry.get("position"))
        item = entry.get("item")
        face = entry.get("support_face")
        slot = entry.get("hotbar_slot")
        if item not in allowed or type(slot) is not int or not 0 <= slot <= 8:
            raise ValueError("frame block or hotbar slot is not allowed")
        if face not in {"up", "down", "north", "south", "east", "west"} or position in positions:
            raise ValueError("frame positions must be unique and support_face explicit")
        dx, dy, dz = (position[i] - center[i] for i in range(3))
        if family == "beacon":
            layer = -dy
            if not 1 <= layer <= 4 or max(abs(dx), abs(dz)) > layer:
                raise ValueError("beacon frame positions must fit pyramid layers below the beacon")
        elif max(abs(dx), abs(dy), abs(dz)) != 2 or 0 not in (dx, dy, dz):
            raise ValueError("conduit frame positions must lie on one of its three perimeter rings")
        positions.add(position)
        totals[item] = totals.get(item, 0) + 1
        planned.append((position, item, face, slot))
    expected_costs = {item: count for item, count in totals.items() if count}
    if dict(costs) != expected_costs:
        raise ValueError("approved costs must exactly match planned blocks")
    inventory = _inventory(client)
    before_counts = {item: _count(inventory, item) for item in expected_costs}
    for item, count in expected_costs.items():
        if before_counts[item] < count:
            raise RuntimeError(f"Insufficient approved frame material: {item}")
    _guard(guard)
    if _read(client, center).get("id") != "minecraft:" + family:
        raise RuntimeError("Frame center does not match requested block")
    replaceable = {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}
    if family == "conduit":
        replaceable.add("minecraft:water")
    for position, _, _, _ in planned:
        if _read(client, position).get("id") not in replaceable:
            raise RuntimeError(f"Frame target occupied at {position}; no blocks removed")
    evidence = []
    for position, item, face, slot in planned:
        _guard(guard)
        _dispatch(client, "select_slot", {"slot": slot})
        selected = _inventory(client)
        if selected.get("selected_slot") != slot or selected["inventory"][slot]["id"] != item:
            raise RuntimeError("Frame hotbar selection did not match approved item")
        result = _dispatch(
            client,
            "place_block",
            {
                "x": position[0],
                "y": position[1],
                "z": position[2],
                "block": item,
                "expected_item": item,
                "support_face": face,
                "expected_placed_block": item,
            },
        )
        if result.get("placed") is not True or result.get("postcondition_verified") is not True:
            raise RuntimeError("Frame placement not verified; inspect before continuing")
        after = _read(client, position)
        if after.get("id") != item:
            raise RuntimeError("Placed frame block does not match approved block")
        evidence.append({"position": list(position), "block": after})
    final_inventory = _inventory(client)
    for item, count in expected_costs.items():
        if _count(final_inventory, item) != before_counts[item] - count:
            raise RuntimeError("Observed frame material cost differs from approved cost")
    return {
        "action": "build_frame",
        "verified": True,
        "evidence": {"family": family, "placements": evidence, "approved_costs": expected_costs},
    }


def run_beacon(client: Any, job: Mapping[str, Any], *, guard: Callable[[], Any]) -> Dict[str, Any]:
    """Activate or inspect a beacon/conduit, optionally build explicit frame blocks."""
    if not isinstance(job, Mapping):
        raise ValueError("job must be an object")
    family = job.get("family")
    action = job.get("action")
    if family not in {"beacon", "conduit"} or action not in {"activate", "check_power", "build_frame"}:
        raise ValueError("family/action is unsupported")
    position = _position(job.get("position"))
    _guard(guard)
    if action == "build_frame":
        return _build_frame(client, family, job, guard)
    if family == "beacon" and action == "activate":
        return _activate_beacon(client, job, guard)
    if family == "conduit" and action == "activate":
        evidence = _check_power(client, family, position, None, guard)
        evidence["action"] = "activate"
        evidence["note"] = (
            "Conduit activation is automatic; active state and player effect were observed."
        )
        return evidence
    return _check_power(client, family, position, job.get("effect"), guard)
