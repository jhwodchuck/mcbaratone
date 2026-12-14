"""Bounded, evidence-driven utility redstone jobs.

Only explicitly addressed blocks are touched. Every mutation has a fresh guard,
and dispatched actions are followed by block or inventory observations.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Mapping, Tuple

from .utility_blocks import inspect_block, resolve_block
from .utility_interactions import place_on_face
from .utility_interactions import _call
from .utility_redstone import toggle_lever

_OUTPUT_FAMILIES = {
    "minecraft:piston",
    "minecraft:sticky_piston",
    "minecraft:redstone_lamp",
    "minecraft:copper_bulb",
    "minecraft:rail",
    "minecraft:powered_rail",
    "minecraft:detector_rail",
    "minecraft:activator_rail",
}
_FORBIDDEN = {"minecraft:tnt", "minecraft:respawn_anchor", "minecraft:dispenser", "minecraft:dropper"}
_AIR = {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}
_CIRCUIT_BLOCKS = {
    "minecraft:lever",
    "minecraft:stone_button",
    "minecraft:oak_button",
    "minecraft:redstone_torch",
    "minecraft:repeater",
    "minecraft:comparator",
    "minecraft:observer",
    "minecraft:piston",
    "minecraft:sticky_piston",
    "minecraft:redstone_lamp",
    "minecraft:copper_bulb",
    "minecraft:rail",
    "minecraft:powered_rail",
    "minecraft:detector_rail",
    "minecraft:activator_rail",
    "minecraft:redstone_wire",
}


def _pos(value: Any) -> Tuple[int, int, int]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or any(type(axis) is not int for axis in value)
    ):
        raise ValueError("position must contain three integer coordinates")
    return tuple(value)


def _guard(guard: Callable[[], Any]) -> None:
    if not callable(guard):
        raise ValueError("guard must be callable")
    guard()


def _read(client: Any, position: Tuple[int, int, int]) -> Dict[str, Any]:
    block = inspect_block(client, *position)
    if (
        not isinstance(block, dict)
        or block.get("loaded") is not True
        or not isinstance(block.get("state"), dict)
    ):
        raise RuntimeError(f"Missing block/state evidence at {position}")
    return block


def _inventory(client: Any) -> list[dict]:
    data = client.transport.dispatch("get_inventory", {})
    if not isinstance(data, dict) or data.get("success") is False or data.get("error"):
        raise RuntimeError("inventory read failed")
    data = data.get("data", data)
    slots = data.get("inventory") if isinstance(data, dict) else None
    if (
        data.get("snapshot_valid") is not True
        or not isinstance(slots, list)
        or len(slots) != 36
        or any(
            not isinstance(s, dict)
            or s.get("slot") != i
            or type(s.get("count")) is not int
            or s["count"] < 0
            or not isinstance(s.get("id"), str)
            for i, s in enumerate(slots)
        )
    ):
        raise RuntimeError("inventory snapshot is incomplete")
    return slots


def _select(client, item: str) -> None:
    from .inventory import select_item

    if not select_item(client, item, allow_swap=True):
        raise RuntimeError(f"Could not select {item} for blueprint placement")
    data = client.transport.dispatch("get_inventory", {})
    data = data.get("data", data) if isinstance(data, dict) else {}
    selected = data.get("selected_slot")
    slots = data.get("inventory", [])
    held = next((s for s in slots if s.get("slot") == selected), None)
    if (
        type(selected) is not int
        or not 0 <= selected <= 8
        or not held
        or held.get("id") != item
        or held.get("count", 0) <= 0
    ):
        raise RuntimeError("Selected blueprint item did not verify")


def _place_wire(client, position, item="minecraft:redstone", expected_state=None):
    target = _read(client, position)
    if target["id"] not in _AIR:
        raise RuntimeError(f"Redstone wire target is occupied at {position}")
    support_pos = (position[0], position[1] - 1, position[2])
    support = _read(client, support_pos)
    if support["id"] in _AIR:
        raise RuntimeError(f"Redstone wire has no observed support at {support_pos}")
    result = _call(
        client,
        "interact_block",
        x=support_pos[0],
        y=support_pos[1],
        z=support_pos[2],
        expected_block=support["id"],
        expected_state=support["state"],
        expected_item=item,
        face="up",
        hit_x=0.5,
        hit_y=1.0,
        hit_z=0.5,
    )
    if result.get("accepted") is not True:
        raise RuntimeError("redstone wire interaction was not accepted")
    return _wait_state(client, position, "minecraft:redstone_wire", expected_state or {})


def _valid_expected_state(state: Any) -> bool:
    return (
        isinstance(state, Mapping)
        and bool(state)
        and all(isinstance(key, str) and isinstance(value, str) for key, value in state.items())
    )


def _wait_state(
    client: Any,
    position: Tuple[int, int, int],
    block_id: str,
    expected: Mapping[str, str],
    *,
    timeout: float = 2.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        observed = _read(client, position)
        if observed.get("id") == block_id and all(
            observed["state"].get(key) == value for key, value in expected.items()
        ):
            return observed
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Expected block state not observed at {position}")
        time.sleep(0.05)


def _place_blueprint(client: Any, job: Mapping[str, Any], guard: Callable[[], Any]) -> Dict[str, Any]:
    blocks = job.get("blocks")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 8:
        raise ValueError("place_blueprint requires one to eight blocks")
    plan = []
    seen = set()
    for entry in blocks:
        if not isinstance(entry, Mapping):
            raise ValueError("blueprint entries must be objects")
        position = _pos(entry.get("position"))
        item = entry.get("item")
        family = resolve_block(item) if isinstance(item, str) else None
        if (
            (item != "minecraft:redstone_wire" and (family is None or item not in family.ids))
            or item in _FORBIDDEN
            or item not in _CIRCUIT_BLOCKS
        ):
            raise ValueError("blueprint item is not an allowed exact utility block ID")
        if position in seen:
            raise ValueError("blueprint positions must be unique")
        seen.add(position)
        expected_state = entry.get("expected_state")
        if expected_state is not None and not _valid_expected_state(expected_state):
            raise ValueError("expected_state must be a non-empty string mapping")
        plan.append((position, item, entry.get("support_face"), expected_state))

    _guard(guard)
    baseline = []
    needed = {}
    for position, item, support_face, _ in plan:
        block = _read(client, position)
        if block.get("id") not in _AIR:
            raise RuntimeError(f"Blueprint target is occupied at {position}")
        if support_face not in {"up", "down", "north", "east", "south", "west"}:
            raise ValueError("each blueprint block requires a support_face")
        baseline.append(block)

        if item == "minecraft:redstone_wire":
            if support_face != "up":
                raise ValueError("redstone wire requires an upward support face")
            support = _read(client, (position[0], position[1] - 1, position[2]))
            if support["id"] in _AIR:
                raise ValueError("redstone wire requires loaded solid support")
            needed["minecraft:redstone"] = needed.get("minecraft:redstone", 0) + 1
        else:
            needed[item] = needed.get(item, 0) + 1
    inventory = _inventory(client)
    for item, count in needed.items():
        if sum(s["count"] for s in inventory if s["id"] == item) < count:
            raise ValueError(f"blueprint lacks required inventory: {item}")

    evidence = []
    for position, item, face, expected_state in plan:
        _guard(guard)
        if item == "minecraft:redstone_wire":
            _select(client, "minecraft:redstone")
            before = sum(s["count"] for s in _inventory(client) if s["id"] == "minecraft:redstone")
            placed = _place_wire(client, position, expected_state=expected_state)
            after = sum(s["count"] for s in _inventory(client) if s["id"] == "minecraft:redstone")
            if after != before - 1:
                raise RuntimeError("wire placement was not matched by one redstone inventory decrease")
        else:
            _select(client, item)
            placed = place_on_face(client, position, item, face, expected_state=expected_state)
        evidence.append({"position": list(position), "item": item, "observed": placed})
    return {"action": "place_blueprint", "verified": True, "evidence": evidence}


def _diagnose(client: Any, job: Mapping[str, Any], guard: Callable[[], Any]) -> Dict[str, Any]:
    targets = job.get("targets")
    if not isinstance(targets, list) or not 1 <= len(targets) <= 8:
        raise ValueError("diagnose requires one to eight targets")
    positions = [_pos(value) for value in targets]
    if len(set(positions)) != len(positions):
        raise ValueError("diagnosis positions must be unique")
    _guard(guard)
    evidence = []
    for position in positions:
        block = _read(client, position)
        signal = block.get("redstone_signal")
        if signal is not None and (type(signal) is not int or not 0 <= signal <= 15):
            raise RuntimeError("Malformed redstone signal evidence")
        evidence.append(
            {
                "position": list(position),
                "block": block["id"],
                "state": dict(block["state"]),
                "redstone_signal": signal,
            }
        )
    return {"action": "diagnose", "verified": True, "evidence": evidence}


def _switch_assert(client: Any, job: Mapping[str, Any], guard: Callable[[], Any]) -> Dict[str, Any]:
    switch = _pos(job.get("position"))
    target = _pos(job.get("target"))
    powered = job.get("powered")
    expected = job.get("expected_state")
    if type(powered) is not bool or not _valid_expected_state(expected):
        raise ValueError("switch_assert requires powered and non-empty expected_state")
    before = _read(client, target)
    family = resolve_block(before.get("id"))
    if not family or before["id"] not in _OUTPUT_FAMILIES:
        raise ValueError("target must be an explicitly supported piston, lamp, bulb, or rail")
    if all(before["state"].get(key) == value for key, value in expected.items()):
        raise ValueError("target already matches expected_state; no transition to verify")
    switch_before = _read(client, switch)
    if switch_before.get("id") != "minecraft:lever" or switch_before["state"].get("powered") not in {
        "true",
        "false",
    }:
        raise ValueError("position must identify a readable lever")
    _guard(guard)
    changed = toggle_lever(client, *switch, powered=powered)
    if not changed or changed.get("verified") is not True:
        raise RuntimeError("lever state change was not verified")
    target_after = _wait_state(client, target, before["id"], expected)
    switch_after = _wait_state(client, switch, "minecraft:lever", {"powered": str(powered).lower()})
    return {
        "action": "switch_assert",
        "verified": True,
        "evidence": {
            "switch_before": switch_before,
            "switch_after": switch_after,
            "target_before": before,
            "target_after": target_after,
        },
    }


def _switch_sequence(client: Any, job: Mapping[str, Any], guard: Callable[[], Any]) -> Dict[str, Any]:
    steps = job.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise ValueError("switch_sequence requires one to eight steps")
    normalized = []
    for index, step in enumerate(steps):
        if not isinstance(step, Mapping):
            raise ValueError("switch sequence steps must be objects")
        normalized.append(
            {
                "action": "switch_assert",
                "position": step.get("position", job.get("position")),
                "target": step.get("target"),
                "powered": step.get("powered"),
                "expected_state": step.get("expected_state"),
            }
        )
    # Validate projected target states before the first switch is moved. A
    # later inverse toggle may legitimately return a target to its initial state.
    projected: Dict[Tuple[int, int, int], Dict[str, str]] = {}
    target_ids: Dict[Tuple[int, int, int], str] = {}
    for step in normalized:
        switch = _pos(step.get("position"))
        target = _pos(step.get("target"))
        if type(step.get("powered")) is not bool or not _valid_expected_state(
            step.get("expected_state")
        ):
            raise ValueError("each switch step requires powered and expected_state")
        switch_block, target_block = _read(client, switch), _read(client, target)
        if switch_block.get("id") != "minecraft:lever" or switch_block["state"].get("powered") not in {
            "true",
            "false",
        }:
            raise ValueError("each switch step must name a readable lever")
        if target_block.get("id") not in _OUTPUT_FAMILIES:
            raise ValueError("each switch target must be a supported output block")
        target_ids.setdefault(target, target_block["id"])
        if target_ids[target] != target_block["id"]:
            raise ValueError("switch target identity changed during preflight")
        state = projected.setdefault(target, dict(target_block["state"]))
        if all(state.get(key) == value for key, value in step["expected_state"].items()):
            raise ValueError("switch target already matches; transition cannot be proved")
        state.update(step["expected_state"])
    evidence = []
    for step in normalized:
        _guard(guard)
        evidence.append(_switch_assert(client, step, guard)["evidence"])
    return {"action": "switch_sequence", "verified": True, "evidence": evidence}


def _inventory_count(client: Any, item: str) -> int:
    data = client.transport.dispatch("get_inventory", {})
    if not isinstance(data, dict) or data.get("success") is False or data.get("error"):
        raise RuntimeError("inventory read failed")
    data = data.get("data", data)
    slots = data.get("inventory") if isinstance(data, dict) else None
    if data.get("snapshot_valid") is not True or not isinstance(slots, list) or len(slots) != 36:
        raise RuntimeError("inventory snapshot is incomplete")
    if any(
        not isinstance(slot, dict)
        or type(slot.get("count")) is not int
        or slot["count"] < 0
        or not isinstance(slot.get("id"), str)
        for slot in slots
    ):
        raise RuntimeError("inventory slot evidence is malformed")
    return sum(slot["count"] for slot in slots if slot["id"] == item)


def _crafter_cycle(client: Any, job: Mapping[str, Any], guard: Callable[[], Any]) -> Dict[str, Any]:
    crafter = _pos(job.get("position"))
    switch = _pos(job.get("switch"))
    item = job.get("output_item")
    if not isinstance(item, str) or not item.startswith("minecraft:") or item in _FORBIDDEN:
        raise ValueError("output_item must be a safe namespaced item ID")
    if sum(abs(a - b) for a, b in zip(crafter, switch)) != 1:
        raise ValueError("crafter trigger lever must be adjacent")
    cb, sb = _read(client, crafter), _read(client, switch)
    if cb.get("id") != "minecraft:crafter" or cb["state"].get("triggered") != "false":
        raise ValueError("crafter must be idle")
    if sb.get("id") != "minecraft:lever" or sb["state"].get("powered") != "false":
        raise ValueError("lever must be unpowered before the single cycle")
    _guard(guard)
    before_count = _inventory_count(client, item)
    from .utility_redstone import trigger_crafter

    trigger = trigger_crafter(
        client,
        *crafter,
        *switch,
        observe_output=lambda: {
            "count": _inventory_count(client, item),
            "trigger_observed": (_read(client, crafter)["state"].get("triggered") == "true"),
        },
    )
    if not trigger or trigger.get("verified") is not True:
        raise RuntimeError("crafter trigger and inventory gain were not both observed")
    _guard(guard)
    reset = toggle_lever(client, *switch, powered=False)
    if not reset or reset.get("verified") is not True:
        raise RuntimeError("crafter succeeded but lever reset was not verified")
    after_count = _inventory_count(client, item)
    if after_count <= before_count:
        raise RuntimeError("crafter output inventory gain was not observed")
    return {
        "action": "crafter_cycle",
        "verified": True,
        "evidence": {
            "trigger": trigger,
            "lever_reset": reset,
            "output_item": item,
            "output_count_before": before_count,
            "output_count_after": after_count,
        },
    }


def run_circuit(client: Any, job: Mapping[str, Any], *, guard: Callable[[], Any]) -> Dict[str, Any]:
    """Run one bounded circuit action after invoking the caller safety guard."""
    if not isinstance(job, Mapping):
        raise ValueError("job must be an object")
    action = job.get("action")
    if action not in {
        "place_blueprint",
        "diagnose",
        "switch_assert",
        "switch_sequence",
        "crafter_cycle",
    }:
        raise ValueError("unsupported circuit action")
    _guard(guard)
    if action == "place_blueprint":
        result = _place_blueprint(client, job, guard)
    elif action == "diagnose":
        result = _diagnose(client, job, guard)
    elif action == "switch_assert":
        result = _switch_assert(client, job, guard)
    elif action == "switch_sequence":
        result = _switch_sequence(client, job, guard)
    else:
        result = _crafter_cycle(client, job, guard)
    if result.get("verified") is not True:
        raise RuntimeError("circuit action lacks verified postconditions")
    return result
