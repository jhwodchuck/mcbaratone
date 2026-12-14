"""Explicit, guarded redstone controls with observed postconditions."""

import json
import math
import time
from typing import Any, Callable, Dict, Optional

from .utility_blocks import FAMILIES, inspect_block, response_data


def _capable(client: Any) -> bool:
    try:
        version = response_data(client.transport.dispatch("get_version", {}))
        caps = version.get("capabilities", {}) if isinstance(version, dict) else {}
        return isinstance(caps, dict) and caps.get("utility_blocks_v1") is True
    except Exception:
        return False


def _valid_pos(x, y, z):
    return all(isinstance(v, int) and not isinstance(v, bool) for v in (x, y, z))


def _state(block: Dict[str, Any]) -> Dict[str, str]:
    value = block.get("state", {})
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return {}
    return (
        value
        if isinstance(value, dict)
        and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())
        else {}
    )


def _interact(client, pos, block_id, state, hand_item="minecraft:air"):
    try:
        result = client.transport.dispatch(
            "interact_block",
            {
                "x": pos[0],
                "y": pos[1],
                "z": pos[2],
                "expected_block": block_id,
                "expected_state": state,
                "expected_item": hand_item,
            },
        )
        return (
            isinstance(result, dict)
            and result.get("interacted") is True
            and result.get("postcondition_verified") is False
            and result.get("success") is not False
            and result.get("status") != "error"
            and not result.get("error")
            and not result.get("errors")
        )
    except Exception:
        return False


def _step(
    client, x, y, z, expected_block, before, after, action="toggle", *, timeout=1.0, poll_interval=0.1
):
    if not _valid_pos(x, y, z) or not _capable(client):
        return None
    if (
        not math.isfinite(timeout)
        or not 0 <= timeout <= 5
        or not math.isfinite(poll_interval)
        or not 0 < poll_interval <= 1
    ):
        return None
    pos = (x, y, z)
    block = inspect_block(client, *pos)
    if not block or block.get("id") != expected_block:
        return None
    old = _state(block)
    if any(old.get(k) != v for k, v in before.items()):
        return None
    if not _interact(client, pos, expected_block, before):
        return None
    deadline = time.monotonic() + timeout
    while True:
        observed = inspect_block(client, *pos)
        new = _state(observed or {})
        if (
            observed
            and observed.get("id") == expected_block
            and all(new.get(k) == v for k, v in after.items())
        ):
            return {
                "position": list(pos),
                "block": expected_block,
                "action": action,
                "before": old,
                "after": new,
                "verified": True,
            }
        if time.monotonic() >= deadline:
            break
        time.sleep(poll_interval)
    return None


def toggle_lever(client, x, y, z, *, powered: Optional[bool] = None):
    block = inspect_block(client, x, y, z) if _valid_pos(x, y, z) else None
    state = _state(block or {})
    if (
        not block
        or block.get("id") != "minecraft:lever"
        or state.get("powered") not in {"true", "false"}
    ):
        return None
    before = state["powered"]
    if powered is not None and before == str(bool(powered)).lower():
        return None
    return _step(
        client,
        x,
        y,
        z,
        "minecraft:lever",
        {"powered": before},
        {"powered": str(before != "true").lower()},
        "toggle_lever",
    )


def pulse_button(client, x, y, z):
    block = inspect_block(client, x, y, z) if _valid_pos(x, y, z) else None
    state = _state(block or {})
    allowed = FAMILIES["button"].ids
    if not block or block.get("id") not in allowed or state.get("powered") != "false":
        return None
    return _step(
        client, x, y, z, block["id"], {"powered": "false"}, {"powered": "true"}, "pulse_button"
    )


def set_repeater_delay(client, x, y, z, delay: int):
    if isinstance(delay, bool) or not isinstance(delay, int) or delay not in range(1, 5):
        return None
    block = inspect_block(client, x, y, z) if _valid_pos(x, y, z) else None
    state = _state(block or {})
    if (
        not block
        or block.get("id") != "minecraft:repeater"
        or state.get("delay") not in {"1", "2", "3", "4"}
    ):
        return None
    current = int(state["delay"])
    if current == delay:
        return {"position": [x, y, z], "delay": delay, "verified": True, "steps": []}
    steps = []
    for _ in range(3):
        following = current % 4 + 1
        result = _step(
            client,
            x,
            y,
            z,
            "minecraft:repeater",
            {"delay": str(current)},
            {"delay": str(following)},
            "step_repeater",
        )
        if not result:
            return None
        steps.append(result)
        current = following
        if current == delay:
            return {"position": [x, y, z], "delay": delay, "verified": True, "steps": steps}
    return None


def set_comparator_mode(client, x, y, z, mode: str):
    if mode not in {"compare", "subtract"}:
        return None
    block = inspect_block(client, x, y, z) if _valid_pos(x, y, z) else None
    state = _state(block or {})
    if (
        not block
        or block.get("id") != "minecraft:comparator"
        or state.get("mode") not in {"compare", "subtract"}
        or state["mode"] == mode
    ):
        return None
    return _step(
        client,
        x,
        y,
        z,
        "minecraft:comparator",
        {"mode": state["mode"]},
        {"mode": mode},
        "step_comparator",
    )


def set_daylight_mode(client, x, y, z, inverted: bool):
    if type(inverted) is not bool:
        return None
    block = inspect_block(client, x, y, z) if _valid_pos(x, y, z) else None
    before = "false" if inverted else "true"
    after = "true" if inverted else "false"
    if not block or block.get("id") != "minecraft:daylight_detector":
        return None
    return _step(
        client, x, y, z, block["id"], {"inverted": before}, {"inverted": after}, "toggle_daylight_mode"
    )


def step_note_pitch(client, x, y, z, semitones: int = 1):
    if isinstance(semitones, bool) or not isinstance(semitones, int) or semitones != 1:
        return None
    block = inspect_block(client, x, y, z) if _valid_pos(x, y, z) else None
    state = _state(block or {})
    try:
        pitch = int(state["note"])
    except (KeyError, ValueError):
        return None
    expected = str((pitch + semitones) % 25)
    return _step(
        client,
        x,
        y,
        z,
        "minecraft:note_block",
        {"note": str(pitch)},
        {"note": expected},
        "step_note_pitch",
    )


def sample_signal(client, x, y, z, *, samples: int = 3, interval: float = 0.25):
    if (
        not _valid_pos(x, y, z)
        or isinstance(samples, bool)
        or not isinstance(samples, int)
        or not 2 <= samples <= 20
        or not math.isfinite(interval)
        or not 0.05 <= interval <= 2
    ):
        return None
    if not _capable(client):
        return None
    values = []
    for i in range(samples):
        block = inspect_block(client, x, y, z)
        signal = (block or {}).get("redstone_signal")
        if not isinstance(signal, int) or isinstance(signal, bool) or not 0 <= signal <= 15:
            return None
        values.append(signal)
        if i + 1 < samples:
            time.sleep(interval)
    return {
        "position": [x, y, z],
        "samples": values,
        "transition_observed": any(a != b for a, b in zip(values, values[1:])),
    }


def trigger_crafter(
    client, x, y, z, switch_x, switch_y, switch_z, *, observe_output: Callable[[], Any]
):
    """One guarded trigger; callback returns {count: int, trigger_observed: bool}."""
    if (
        not callable(observe_output)
        or not all(_valid_pos(*p) for p in ((x, y, z), (switch_x, switch_y, switch_z)))
        or not _capable(client)
    ):
        return None
    crafter = inspect_block(client, x, y, z)
    switch = inspect_block(client, switch_x, switch_y, switch_z)
    cs, ss = _state(crafter or {}), _state(switch or {})
    if not crafter or crafter.get("id") != "minecraft:crafter" or cs.get("triggered") != "false":
        return None
    if not switch or switch.get("id") != "minecraft:lever" or ss.get("powered") != "false":
        return None
    # The requested switch must physically touch the crafter.
    if abs(x - switch_x) + abs(y - switch_y) + abs(z - switch_z) != 1:
        return None
    try:
        baseline = observe_output()
    except Exception:
        return None
    if (
        not isinstance(baseline, dict)
        or isinstance(baseline.get("count"), bool)
        or not isinstance(baseline.get("count"), int)
        or baseline["count"] < 0
        or baseline.get("trigger_observed") is not False
    ):
        return None
    if not _interact(client, (switch_x, switch_y, switch_z), "minecraft:lever", {"powered": "false"}):
        return None
    deadline = time.monotonic() + 2.0
    while True:
        after = inspect_block(client, switch_x, switch_y, switch_z)
        cafter = inspect_block(client, x, y, z)
        try:
            evidence = observe_output()
        except Exception:
            return None
        count = evidence.get("count") if isinstance(evidence, dict) else None
        if (
            not isinstance(evidence, dict)
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count < 0
            or not isinstance(evidence.get("trigger_observed"), bool)
        ):
            return None
        if (
            (after or {}).get("id") == "minecraft:lever"
            and (cafter or {}).get("id") == "minecraft:crafter"
            and _state(after or {}).get("powered") == "true"
            and _state(cafter or {}).get("triggered") == "true"
            and isinstance(count, int)
            and not isinstance(count, bool)
            and count > baseline["count"]
            and evidence.get("trigger_observed") is True
        ):
            return {
                "crafter_position": [x, y, z],
                "switch_position": [switch_x, switch_y, switch_z],
                "output_count_before": baseline["count"],
                "output_count_after": count,
                "trigger_observed": True,
                "verified": True,
            }
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)
