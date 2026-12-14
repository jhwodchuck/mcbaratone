"""Bounded production jobs with inventory and block-state postconditions."""

from __future__ import annotations

import math
import time
from collections.abc import Mapping
from typing import Any, Callable

from .inventory import get_inventory, select_item
from .utility_processing import (
    add_campfire_item,
    compost_item,
    empty_cauldron,
    extract_compost,
    poll_campfire_completion,
    use_cauldron_bucket,
)
from .utility_blocks import response_data

_FAMILIES = {"campfire", "soul_campfire", "composter", "cauldron"}
_CONTENTS = {"water", "lava", "powder_snow"}
_MAX_BATCH = 16


def _guarded(guard: Callable[[], Any]) -> None:
    if not callable(guard):
        raise ValueError("guard must be callable")
    guard()


def _require_capability(client: Any) -> None:
    try:
        version = response_data(client.transport.dispatch("get_version", {}))
    except Exception as exc:
        raise RuntimeError("Bridge utility block capability is unavailable") from exc
    capabilities = version.get("capabilities") if isinstance(version, Mapping) else None
    if not isinstance(capabilities, Mapping) or capabilities.get("utility_blocks_v1") is not True:
        raise RuntimeError("Bridge does not advertise utility_blocks_v1")


def _position(value: Any) -> tuple[int, int, int]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or any(type(part) is not int for part in value)
    ):
        raise ValueError("position must contain three integer coordinates")
    return tuple(value)


def _count(inventory: Mapping[str, int], item: str) -> int:
    value = inventory.get(item, 0)
    if type(value) is not int or value < 0:
        raise RuntimeError("Inventory evidence is malformed")
    return value


def _snapshot(client: Any, item_ids: tuple[str, ...]) -> dict[str, int]:
    try:
        inventory = get_inventory(client)
    except Exception as exc:
        raise RuntimeError("Current inventory evidence unavailable") from exc
    if not isinstance(inventory, Mapping):
        raise RuntimeError("Inventory evidence is malformed")
    return {item: _count(inventory, item) for item in item_ids}


def _select_empty_hand(client: Any) -> None:
    """Select and verify an empty hotbar slot for composter extraction."""
    raw = response_data(client.transport.dispatch("get_inventory", {}))
    rows = raw.get("inventory") if isinstance(raw, Mapping) else None
    selected = raw.get("selected_slot") if isinstance(raw, Mapping) else None
    if not isinstance(rows, list) or type(selected) is not int:
        raise RuntimeError("Cannot verify selected hotbar slot")
    current = next((r for r in rows if isinstance(r, Mapping) and r.get("slot") == selected), None)
    if (
        isinstance(current, Mapping)
        and current.get("id") == "minecraft:air"
        and current.get("count") == 0
    ):
        return
    empty = next(
        (
            r
            for r in rows
            if isinstance(r, Mapping)
            and type(r.get("slot")) is int
            and 0 <= r["slot"] <= 8
            and r.get("id") == "minecraft:air"
            and r.get("count") == 0
        ),
        None,
    )
    if empty is None:
        raise RuntimeError("Composter extraction requires an empty hotbar slot")
    receipt = response_data(client.transport.dispatch("select_slot", {"slot": empty["slot"]}))
    if not isinstance(receipt, Mapping) or receipt.get("selected_slot") != empty["slot"]:
        raise RuntimeError("Empty hand selection was not confirmed")
    verify = response_data(client.transport.dispatch("get_inventory", {}))
    after_rows = verify.get("inventory") if isinstance(verify, Mapping) else None
    after = next(
        (r for r in after_rows or [] if isinstance(r, Mapping) and r.get("slot") == empty["slot"]), None
    )
    if (
        not isinstance(verify, Mapping)
        or verify.get("selected_slot") != empty["slot"]
        or not isinstance(after, Mapping)
        or after.get("id") != "minecraft:air"
        or after.get("count") != 0
    ):
        raise RuntimeError("Selected hand is not empty")


def _block(client: Any, pos: tuple[int, int, int]) -> Mapping[str, Any]:
    try:
        raw = client.transport.dispatch("get_block", dict(zip(("x", "y", "z"), pos)))
    except Exception as exc:
        raise RuntimeError("Block read failed") from exc
    data = response_data(raw)
    if not isinstance(data, Mapping) or not isinstance(data.get("id"), str):
        raise RuntimeError("Block evidence unavailable")
    return data


def _wait_inventory(
    client: Any,
    item: str,
    baseline: int,
    *,
    minimum_gain: int,
    timeout: float,
    guard: Callable[[], Any],
) -> dict[str, int]:
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("timeout must be a finite nonnegative number")
    deadline = time.monotonic() + min(timeout, 120.0)
    while True:
        _guarded(guard)
        inventory = _snapshot(client, (item,))
        if inventory[item] == baseline + minimum_gain:
            return inventory
        if inventory[item] > baseline + minimum_gain:
            raise RuntimeError(f"Unexpected excess inventory gain for {item}")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"No verified inventory gain for {item}")
        time.sleep(0.1)


def _wait_consumed(
    client: Any, item: str, baseline: int, *, guard: Callable[[], Any], timeout: float = 2.0
) -> dict[str, int]:
    deadline = time.monotonic() + timeout
    while True:
        _guarded(guard)
        inventory = _snapshot(client, (item,))
        if inventory[item] == baseline - 1:
            return inventory
        if inventory[item] < baseline - 1:
            raise RuntimeError("More input was consumed than requested")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Input consumption was not observed for {item}")
        time.sleep(0.1)


def _validate_job(job: Any) -> tuple[dict[str, Any], tuple[int, int, int]]:
    if not isinstance(job, Mapping):
        raise ValueError("job must be a mapping")
    data = dict(job)
    family = data.get("family")
    action = data.get("action")
    if family not in _FAMILIES or action not in {"process", "collect"}:
        raise ValueError("Unsupported production family or action")
    pos = _position(data.get("position"))
    quantity = data.get("quantity", 1)
    if type(quantity) is not int or not 1 <= quantity <= _MAX_BATCH:
        raise ValueError(f"quantity must be an integer from 1 to {_MAX_BATCH}")
    for key in ("item_id", "expected_output"):
        if key in data and (
            not isinstance(data[key], str)
            or not data[key].startswith("minecraft:")
            or data[key] == "minecraft:air"
        ):
            raise ValueError(f"{key} must be an exact non-air Minecraft item ID")
    if family in {"campfire", "soul_campfire"} and not data.get("item_id"):
        raise ValueError("campfire jobs require item_id")
    if (
        family in {"campfire", "soul_campfire"}
        and data.get("action") == "process"
        and not data.get("expected_output")
    ):
        raise ValueError("campfire process requires expected_output")
    if family == "composter" and action == "process" and not data.get("item_id"):
        raise ValueError("composter process requires item_id")
    if family == "composter" and action == "collect" and quantity != 1:
        raise ValueError("composter extraction is one item at a time")
    if family == "cauldron":
        if data.get("content") not in _CONTENTS or not data.get("item_id"):
            raise ValueError("cauldron jobs require content and exact bucket item_id")
        if quantity != 1:
            raise ValueError("cauldron actions are one bucket at a time")
        if action == "process" and data["item_id"] == "minecraft:bucket":
            raise ValueError("cauldron process requires a filled bucket")
        if action == "collect" and data["item_id"] != "minecraft:bucket":
            raise ValueError("cauldron collect requires an empty bucket")
        if action == "process":
            bucket_content = {
                "minecraft:water_bucket": "water",
                "minecraft:lava_bucket": "lava",
                "minecraft:powder_snow_bucket": "powder_snow",
            }.get(data["item_id"])
            if bucket_content != data["content"]:
                raise ValueError("Filled bucket does not match requested cauldron content")
    for timeout_key in ("timeout", "pickup_timeout"):
        if timeout_key in data:
            try:
                timeout = float(data[timeout_key])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{timeout_key} must be a finite nonnegative number") from exc
            if not math.isfinite(timeout) or timeout < 0:
                raise ValueError(f"{timeout_key} must be a finite nonnegative number")
    return data, pos


def run_production(client: Any, job: Mapping[str, Any], *, guard: Callable[[], Any]) -> dict[str, Any]:
    """Run a bounded production batch; raise unless the requested effect is verified.

    ``guard`` is called before every mutation and during waits. Campfire recipes
    require an explicit output ID; output is accepted only after an inventory gain.
    """
    data, pos = _validate_job(job)
    _guarded(guard)
    _require_capability(client)
    family = data["family"]
    before_block = dict(_block(client, pos))

    if family in {"campfire", "soul_campfire"}:
        return _run_campfire(client, data, pos, before_block, guard)
    if family == "composter":
        return _run_composter(client, data, pos, before_block, guard)
    return _run_cauldron(client, data, pos, before_block, guard)


def _run_campfire(
    client: Any, data: Mapping[str, Any], pos: tuple[int, int, int],
    before_block: dict[str, Any], guard: Callable[[], Any],
) -> dict[str, Any]:
    """Cook or collect a campfire batch; output counts only after an inventory gain."""
    family, action = data["family"], data["action"]
    quantity = data.get("quantity", 1)
    block_id = "minecraft:" + family
    if before_block.get("id") != block_id:
        raise ValueError("Observed block does not match requested campfire family")
    item, output = data["item_id"], data.get("expected_output")
    if action == "collect":
        if not output:
            raise ValueError("campfire collect requires expected_output")
        inv_before = _snapshot(client, (output,))
        inv_initial = dict(inv_before)
        _guarded(guard)
        wait = poll_campfire_completion(client, pos, item, data.get("timeout", 30.0))
        if wait.get("cooking_complete") is not True:
            raise TimeoutError("Campfire cooking completion was not observed")
        inv_after = _wait_inventory(
            client,
            output,
            inv_before[output],
            minimum_gain=quantity,
            timeout=data.get("pickup_timeout", 8.0),
            guard=guard,
        )
        inv_before = inv_after
    else:
        inv_before = _snapshot(client, (item, output))
        if inv_before[item] < quantity:
            raise RuntimeError("Insufficient campfire input for requested batch")
        inv_initial = dict(inv_before)
        for _ in range(quantity):
            _guarded(guard)
            if not select_item(client, item, allow_swap=True):
                raise RuntimeError(f"Could not select {item}")
            _guarded(guard)
            placed = add_campfire_item(client, pos, item)
            if placed.get("placed") is not True:
                raise RuntimeError(f"Campfire input not observed: {placed.get('status')}")
            complete = poll_campfire_completion(client, pos, item, data.get("timeout", 30.0))
            if complete.get("cooking_complete") is not True:
                raise TimeoutError("Campfire cooking did not complete")
            remaining = _wait_consumed(client, item, inv_before[item], guard=guard)
            inv_before = _wait_inventory(
                client,
                output,
                inv_before[output],
                minimum_gain=1,
                timeout=data.get("pickup_timeout", 8.0),
                guard=guard,
            )
            inv_before[item] = remaining[item]
    after_block = dict(_block(client, pos))
    if after_block.get("id") != block_id:
        raise RuntimeError("Campfire changed during production")
    return {
        "verified": True,
        "family": family,
        "action": action,
        "requested": quantity,
        "completed": quantity,
        "evidence": {
            "before_block": before_block,
            "after_block": after_block,
            "inventory_before": inv_initial,
            "inventory_after": inv_before,
            "output_id": output,
        },
    }


def _run_composter(
    client: Any, data: Mapping[str, Any], pos: tuple[int, int, int],
    before_block: dict[str, Any], guard: Callable[[], Any],
) -> dict[str, Any]:
    """Compost items or extract bone meal, checked against the block and inventory."""
    family, action = data["family"], data["action"]
    quantity = data.get("quantity", 1)
    if before_block.get("id") != "minecraft:composter":
        raise ValueError("Observed block is not a composter")
    bone_meal = "minecraft:bone_meal"
    if action == "collect":
        inv_before = _snapshot(client, (bone_meal,))
        _guarded(guard)
        _select_empty_hand(client)
        _guarded(guard)
        receipt = extract_compost(client, pos)
        if receipt.get("ok") is not True or receipt.get("extraction_attempted") is not True:
            raise RuntimeError(f"Composter extraction failed: {receipt.get('status')}")
        inv_after = _wait_inventory(
            client,
            bone_meal,
            inv_before[bone_meal],
            minimum_gain=1,
            timeout=data.get("pickup_timeout", 8.0),
            guard=guard,
        )
        after_block = dict(_block(client, pos))
        if (
            after_block.get("id") != "minecraft:composter"
            or after_block.get("state", {}).get("level") != "0"
        ):
            raise RuntimeError("Composter extraction state change was not observed")
        return {
            "verified": True,
            "family": family,
            "action": action,
            "requested": 1,
            "completed": 1,
            "evidence": {
                "before_block": before_block,
                "after_block": after_block,
                "inventory_before": inv_before,
                "inventory_after": inv_after,
                "bone_meal_gain": inv_after[bone_meal] - inv_before[bone_meal],
            },
        }
    item = data["item_id"]
    inv_before = _snapshot(client, (item,))
    inv_initial = dict(inv_before)
    completed = 0
    composted = 0
    for _ in range(quantity):
        _guarded(guard)
        if not select_item(client, item, allow_swap=True):
            raise RuntimeError(f"Could not select {item}")
        _guarded(guard)
        receipt = compost_item(client, pos, item)
        if receipt.get("status") != "composted" or receipt.get("compost_success") is not True:
            raise RuntimeError(f"Composter action was not accepted: {receipt.get('status')}")
        inv_now = _wait_consumed(client, item, inv_before[item], guard=guard)
        inv_before = inv_now
        completed += 1
        composted += 1
    after_block = dict(_block(client, pos))
    if after_block.get("id") != "minecraft:composter":
        raise RuntimeError("Composter identity changed during processing")
    return {
        "verified": True,
        "family": family,
        "action": action,
        "requested": quantity,
        "completed": completed,
        "composted": composted,
        "input_consumed": completed,
        "evidence": {
            "before_block": before_block,
            "after_block": after_block,
            "input_id": item,
            "inventory_before": inv_initial,
            "inventory_after": inv_before,
        },
    }


def _run_cauldron(
    client: Any, data: Mapping[str, Any], pos: tuple[int, int, int],
    before_block: dict[str, Any], guard: Callable[[], Any],
) -> dict[str, Any]:
    """Move one bucket into or out of a cauldron, checked against the inventory."""
    family, action = data["family"], data["action"]
    # Cauldrons are discrete one-bucket transfers. State change and inventory
    # deltas are both required before reporting a verified transfer.
    content, bucket = data["content"], data["item_id"]
    counterpart = {
        "minecraft:water_bucket": "minecraft:bucket",
        "minecraft:lava_bucket": "minecraft:bucket",
        "minecraft:powder_snow_bucket": "minecraft:bucket",
        "minecraft:bucket": {
            "water": "minecraft:water_bucket",
            "lava": "minecraft:lava_bucket",
            "powder_snow": "minecraft:powder_snow_bucket",
        }[content],
    }
    result_item = counterpart.get(bucket)
    if result_item is None:
        raise ValueError("item_id must match a bucket for the requested cauldron content")
    inv_before = _snapshot(client, (bucket, result_item))
    if inv_before[bucket] <= 0:
        raise ValueError(f"Missing bucket item {bucket}")
    _guarded(guard)
    if not select_item(client, bucket, allow_swap=False):
        raise RuntimeError(f"Requested cauldron bucket is not in the hotbar: {bucket}")
    _guarded(guard)
    receipt = (
        use_cauldron_bucket(client, pos, bucket)
        if action == "process"
        else empty_cauldron(client, pos, content)
    )
    if not receipt.get("ok"):
        raise RuntimeError(f"Cauldron operation failed: {receipt.get('status')}")
    timeout = float(data.get("pickup_timeout", 8.0))
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("pickup_timeout must be finite and nonnegative")
    deadline = time.monotonic() + min(timeout, 120.0)
    while True:
        _guarded(guard)
        inv_after = _snapshot(client, (bucket, result_item))
        after_block = dict(_block(client, pos))
        if (
            inv_after[bucket] == inv_before[bucket] - 1
            and inv_after[result_item] == inv_before[result_item] + 1
        ):
            return {
                "verified": True,
                "family": family,
                "action": action,
                "requested": 1,
                "completed": 1,
                "evidence": {
                    "before_block": before_block,
                    "after_block": after_block,
                    "inventory_before": inv_before,
                    "inventory_after": inv_after,
                    "input_id": bucket,
                    "output_id": result_item,
                },
            }
        if time.monotonic() >= deadline:
            raise TimeoutError("Cauldron inventory transfer was not observed")
        time.sleep(0.1)
