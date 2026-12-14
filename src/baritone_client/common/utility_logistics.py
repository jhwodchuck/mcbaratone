"""Plan exact storage routes against live menu snapshots and verify each hop."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import time

from .utility_blocks import FAMILIES, response_data
from .utility_menus import _move, _same, get_screen
from .utility_storage import UTILITY_STORAGE_BLOCKS, open_utility_storage


def _position(value):
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or any(type(n) is not int for n in value)
    ):
        raise ValueError("Storage position must be three integers")
    return tuple(value)


def _open_checked(client, position, family):
    block = response_data(client.transport.dispatch("get_block", dict(zip("xyz", position))))
    if (
        not block
        or block.get("loaded") is not True
        or block.get("id") not in UTILITY_STORAGE_BLOCKS
        or family not in FAMILIES
        or block["id"] not in FAMILIES[family].ids
    ):
        raise ValueError("Storage endpoint does not match the requested family")
    # Both halves of a double chest and any two ender chests can share storage.
    # A single route must not claim an inventory gain by moving within that same store.
    return open_utility_storage(client, position)


def _close(client):
    if response_data(client.transport.dispatch("close_screen", {})) is None:
        raise RuntimeError("Storage close unconfirmed")
    for _ in range(20):
        raw = response_data(client.transport.dispatch("get_screen", {}))
        if raw and raw.get("sync_id") == 0 and raw.get("cursor_empty") is True:
            return
        time.sleep(0.05)
    raise RuntimeError("Storage menu did not close cleanly")


@contextmanager
def _visit(client, endpoint, guard):
    guard()
    screen = _open_checked(client, *endpoint)
    try:
        yield screen
    except Exception:
        # An uncertain cursor must remain available for reconciliation.
        raise
    else:
        _close(client)


def _slot(slots, stack, quantity, requested, *, receiving):
    indexes = range(len(slots)) if requested is None else (requested,)
    for index in indexes:
        if type(index) is not int or not 0 <= index < len(slots):
            raise ValueError("Invalid storage index")
        entry = slots[index]
        if receiving:
            if entry["count"] == 0 or (
                _same(entry, stack) and entry["count"] + quantity <= entry["max_count"]
            ):
                return index
        elif entry["id"] == stack["id"] and entry["count"] >= quantity:
            return index
    raise ValueError("No compatible storage slot")


def _expect(actual, snapshot):
    if actual["count"] != snapshot["count"] or not _same(actual, snapshot):
        raise RuntimeError("Container changed since preflight. Reconcile before continuing.")


def _snapshot(client, endpoint, guard):
    with _visit(client, endpoint, guard) as screen:
        return deepcopy(screen["slots"][:-36])


def _plan(client, source, rules, guard):
    stock = _snapshot(client, source, guard)
    destinations = {}
    plan = []
    for rule in rules:
        dst = (_position(rule.get("destination_position")), rule.get("destination_family"))
        if (
            dst[0] == source[0]
            or not dst[1]
            or source[1] == dst[1] == "ender_chest"
            or (
                len(stock) == 54
                and source[1] == dst[1]
                and sum(abs(a - b) for a, b in zip(source[0], dst[0])) == 1
            )
        ):
            raise ValueError("Require separate, explicitly named storage endpoints")
        item, quantity = rule.get("item_id"), rule.get("quantity")
        if (
            not isinstance(item, str)
            or not item.startswith("minecraft:")
            or item == "minecraft:air"
            or type(quantity) is not int
            or not 1 <= quantity <= 64
            or (dst[1] == "shulker_box" and item in FAMILIES["shulker_box"].ids)
        ):
            raise ValueError("Invalid transfer or shulker nesting")
        index = _slot(stock, {"id": item}, quantity, rule.get("source_slot"), receiving=False)
        stack = stock[index]
        if dst not in destinations:
            destinations[dst] = _snapshot(client, dst, guard)
        contents = destinations[dst]
        target = _slot(contents, stack, quantity, rule.get("destination_slot"), receiving=True)
        old = contents[target]
        plan.append((index, dict(stack), dst, target, dict(old), quantity))
        # Simulate combined use of slots. Reserve capacity before moving any item.
        stock[index] = {**stack, "count": stack["count"] - quantity}
        contents[target] = {**stack, "slot": target, "count": old["count"] + quantity}
    return plan


def _route(client, source, step, guard):
    index, stack, dst, target, old, quantity = step
    with _visit(client, source, guard) as screen:
        _expect(screen["slots"][index], stack)
        # The player slots shift between e.g. a chest and a hopper. Retain the
        # player-relative index. An empty main pack slot keeps the hand free.
        pack = screen["slots"][-36:]
        offset = next((i for i in range(27) if pack[i]["count"] == 0), None)
        if offset is None:
            raise ValueError("Require an empty main inventory slot for staging")
        stage = screen["total_slots"] - 36 + offset
        guard()
        held = _move(client, screen, index, stage, stack["id"], quantity)
        if not held["cursor_empty"] or held["slots"][index]["count"] != stack["count"] - quantity:
            raise RuntimeError("Source removal unverified")
        _expect(held["slots"][stage], {**stack, "count": quantity})
    with _visit(client, dst, guard) as screen:
        stage = screen["total_slots"] - 36 + offset
        _expect(screen["slots"][stage], {**stack, "count": quantity})
        _expect(screen["slots"][target], old)
        guard()
        moved = _move(client, screen, stage, target, stack["id"], quantity)
        _expect(moved["slots"][target], {**stack, "count": old["count"] + quantity})
        if not moved["cursor_empty"] or moved["slots"][stage]["count"]:
            raise RuntimeError("Staging slot or cursor still occupied")
    return {
        "item_id": stack["id"],
        "quantity": quantity,
        "source_slot": index,
        "destination_position": list(dst[0]),
        "destination_slot": target,
        "before": old["count"],
        "after": old["count"] + quantity,
    }


def run_logistics(client, job, *, guard):
    """Route one stack or sort up to eight rules with capacity preflight."""
    action = job.get("action")
    position = _position(job.get("position"))
    if action == "observe_hopper":
        with _visit(client, (position, "hopper"), guard) as screen:
            if screen["type"] != "HopperMenu":
                raise ValueError("Expected hopper menu")
            slots = screen["slots"][:5]
            item = job.get("item_id")
            if not item:
                return {"verified": True, "transfer_verified": False, "evidence": {"slots": slots}}

            def total(rows):
                return sum(s["count"] for s in rows[:5] if s["id"] == item)

            initial = total(slots)
            for _ in range(40):
                guard()
                after = get_screen(client)
                if (
                    after["sync_id"] != screen["sync_id"]
                    or after["type"] != "HopperMenu"
                    or not after["cursor_empty"]
                ):
                    raise RuntimeError("Hopper menu changed")
                final = total(after["slots"])
                if final != initial:
                    return {
                        "verified": True,
                        "transfer_verified": False,
                        "evidence": {"item_id": item, "before": initial, "after": final},
                    }
                time.sleep(0.1)
            raise TimeoutError("No hopper inventory change observed")
    if action not in {"sort", "route"}:
        raise ValueError("Unsupported logistics action")
    rules = job.get("rules") if action == "sort" else [job]
    if (
        not isinstance(rules, list)
        or not 1 <= len(rules) <= 8
        or any(not isinstance(r, dict) for r in rules)
    ):
        raise ValueError("Expected one to eight explicit sorting rules")
    source = (position, job.get("family"))
    plan = _plan(client, source, rules, guard)
    results = [_route(client, source, step, guard) for step in plan]
    return {"verified": True, "action": action, "rules": results}
