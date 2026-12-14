"""Guarded, evidence-based workflows for simple vanilla processing blocks.

These helpers make one interaction at a time. Acknowledgement is kept separate
from observed state, and bounded polling never implies that output was picked up.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping
from typing import Any


from .utility_blocks import response_data as _data


def _capable(client: Any) -> bool:
    try:
        version = _data(client.transport.dispatch("get_version", {}))
    except Exception:
        return False
    caps = (version or {}).get("capabilities")
    return isinstance(caps, Mapping) and caps.get("utility_blocks_v1") is True


def _read(client: Any, position: tuple[int, int, int]) -> Mapping[str, Any] | None:
    if not _valid_position(position):
        return None
    try:
        return _data(client.transport.dispatch("get_block", dict(zip(("x", "y", "z"), position))))
    except Exception:
        return None


def _valid_position(position: Any) -> bool:
    return (
        isinstance(position, (tuple, list))
        and len(position) == 3
        and all(type(value) is int for value in position)
    )


def _campfire_rows(block: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    entity = block.get("block_entity")
    rows = entity.get("cooking") if isinstance(entity, Mapping) else None
    if not isinstance(rows, list) or len(rows) != 4:
        return None
    if any(
        not isinstance(row, Mapping)
        or not isinstance(row.get("item"), str)
        or type(row.get("count")) is not int
        or row["count"] < 0
        for row in rows
    ):
        return None
    return rows


def _item_count(rows: list[Mapping[str, Any]], item_id: str) -> int:
    return sum(row["count"] for row in rows if row["item"] == item_id)


def _interact(
    client: Any,
    position: tuple[int, int, int],
    block: str,
    item: str,
    state: Mapping[str, str] | None = None,
    dimension: str | None = None,
) -> bool:
    payload: dict[str, Any] = {
        "x": position[0],
        "y": position[1],
        "z": position[2],
        "expected_block": block,
        "expected_item": item,
    }
    if state is not None:
        payload["expected_state"] = dict(state)
    if dimension is not None:
        payload["expected_dimension"] = dimension
    try:
        result = _data(client.transport.dispatch("interact_block", payload))
    except Exception:
        return False
    return result is not None and result.get("accepted") is True


def _wait(
    client: Any, position: tuple[int, int, int], predicate, timeout: float, poll_interval: float
) -> Mapping[str, Any] | None:
    deadline = time.monotonic() + max(0.0, min(float(timeout), 120.0))
    while True:
        block = _read(client, position)
        if block is None:
            return None
        if predicate(block):
            return block
        if time.monotonic() >= deadline:
            return None
        time.sleep(max(0.01, min(float(poll_interval), 2.0)))


def _result(ok: bool, status: str, **details: Any) -> dict[str, Any]:
    return {"ok": ok, "status": status, **details}


def add_campfire_item(client: Any, position: tuple[int, int, int], item_id: str) -> dict[str, Any]:
    """Place one exact held item on a lit campfire; does not claim collection."""
    if not _valid_position(position) or not isinstance(item_id, str) or not item_id:
        return _result(False, "invalid_input")
    if not _capable(client):
        return _result(False, "unsupported_capability")
    block = _read(client, position)
    block_id = (block or {}).get("id")
    if block_id not in {"minecraft:campfire", "minecraft:soul_campfire"}:
        return _result(False, "wrong_block")
    if (block.get("state") or {}).get("lit") != "true":
        return _result(False, "campfire_unlit")
    before_rows = _campfire_rows(block)
    if before_rows is None:
        return _result(False, "cooking_slots_unavailable")
    before_count = _item_count(before_rows, item_id)
    if not _interact(client, position, block_id, item_id, {"lit": "true"}):
        return _result(False, "interaction_rejected_or_uncertain")
    deadline = time.monotonic() + 2.0
    observed = None
    while True:
        current = _read(client, position)
        if (
            current is None
            or current.get("id") != block_id
            or (current.get("state") or {}).get("lit") != "true"
        ):
            return _result(
                False, "campfire_changed_or_unavailable", placed=False, output_collected=False
            )
        rows = _campfire_rows(current)
        if rows is None:
            return _result(False, "cooking_slots_unavailable", placed=False, output_collected=False)
        if _item_count(rows, item_id) > before_count:
            observed = current
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    return _result(
        observed is not None,
        "cooking" if observed else "input_not_observed",
        placed=observed is not None,
        output_collected=False,
    )


def poll_campfire_completion(
    client: Any,
    position: tuple[int, int, int],
    item_id: str,
    timeout: float = 30.0,
    poll_interval: float = 0.5,
) -> dict[str, Any]:
    """Wait for the exact item to leave the campfire cooking slots.

    This only observes that cooking stopped; nearby output or pickup is not
    inferred. The caller must inspect items/entities/inventory independently.
    """
    if not _valid_position(position) or not isinstance(item_id, str) or not item_id:
        return _result(False, "invalid_input", cooking_complete=False, output_collected=False)
    if not _capable(client):
        return _result(False, "unsupported_capability", output_collected=False)
    initial = _read(client, position)
    if initial is None or initial.get("id") not in {"minecraft:campfire", "minecraft:soul_campfire"}:
        return _result(False, "campfire_unavailable", cooking_complete=False, output_collected=False)
    if (initial.get("state") or {}).get("lit") != "true":
        return _result(False, "campfire_unlit", cooking_complete=False, output_collected=False)
    initial_rows = _campfire_rows(initial)
    if initial_rows is None:
        return _result(
            False, "cooking_slots_unavailable", cooking_complete=False, output_collected=False
        )
    if _item_count(initial_rows, item_id) <= 0:
        return _result(False, "input_not_observed", cooking_complete=False, output_collected=False)
    duration, interval = float(timeout), float(poll_interval)
    if not math.isfinite(duration) or not math.isfinite(interval):
        return _result(False, "invalid_timeout", cooking_complete=False, output_collected=False)
    deadline = time.monotonic() + max(0.0, min(duration, 120.0))
    observed = None
    while True:
        current = _read(client, position)
        if (
            current is None
            or current.get("id") != initial.get("id")
            or (current.get("state") or {}).get("lit") != "true"
        ):
            return _result(
                False, "campfire_changed_or_unavailable", cooking_complete=False, output_collected=False
            )
        rows = _campfire_rows(current)
        if rows is None:
            return _result(
                False, "cooking_slots_unavailable", cooking_complete=False, output_collected=False
            )
        if _item_count(rows, item_id) == 0:
            observed = current
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(max(0.01, min(interval, 2.0)))
    return _result(
        observed is not None,
        "cooking_slot_empty" if observed else "timeout_or_unavailable",
        cooking_complete=observed is not None,
        output_collected=False,
    )


def compost_item(client: Any, position: tuple[int, int, int], item_id: str) -> dict[str, Any]:
    """Attempt one exact compostable item and report observed level change."""
    if not _valid_position(position) or not isinstance(item_id, str) or not item_id:
        return _result(False, "invalid_input")
    if not _capable(client):
        return _result(False, "unsupported_capability")
    before = _read(client, position)
    if not before or before.get("id") != "minecraft:composter":
        return _result(False, "wrong_block")
    state = before.get("state") or {}
    level = state.get("level")
    if not isinstance(level, str) or not level.isdigit() or not 0 <= int(level) <= 8:
        return _result(False, "level_unavailable")
    if level == "7":
        return _result(False, "needs_maturation", level=7)
    if level == "8":
        return _result(False, "ready_for_extraction", level=8)
    if not _interact(client, position, "minecraft:composter", item_id, {"level": level}):
        return _result(False, "interaction_rejected_or_uncertain", level=int(level))
    after = _wait(
        client,
        position,
        lambda b: b.get("id") == "minecraft:composter" and (b.get("state") or {}).get("level") != level,
        2.0,
        0.1,
    )
    new_level = (after.get("state") or {}).get("level") if after else level
    success = after is not None and str(new_level).isdigit() and int(new_level) > int(level)
    return _result(
        success,
        "composted" if success else "compost_failed_or_unobserved",
        level=int(new_level) if str(new_level).isdigit() else None,
        compost_success=success,
    )


def extract_compost(client: Any, position: tuple[int, int, int]) -> dict[str, Any]:
    """Extract bone meal from a level-eight composter with an empty hand."""
    if not _valid_position(position):
        return _result(False, "invalid_input")
    if not _capable(client):
        return _result(False, "unsupported_capability")
    block = _read(client, position)
    if not block or block.get("id") != "minecraft:composter":
        return _result(False, "wrong_block")
    level = (block.get("state") or {}).get("level")
    if not isinstance(level, str) or not level.isdigit() or not 0 <= int(level) <= 8:
        return _result(False, "level_unavailable")
    if level != "8":
        return _result(False, "not_ready")
    accepted = _interact(client, position, "minecraft:composter", "minecraft:air", {"level": "8"})
    after = (
        _wait(
            client,
            position,
            lambda b: b.get("id") == "minecraft:composter"
            and (b.get("state") or {}).get("level") == "0",
            2.0,
            0.1,
        )
        if accepted
        else None
    )
    changed = after is not None
    return _result(
        changed,
        "composter_emptied" if changed else "extraction_unverified",
        extraction_attempted=accepted,
        output_observed=False,
        picked_up=False,
    )


def use_cauldron_bucket(
    client: Any, position: tuple[int, int, int], bucket_item: str
) -> dict[str, Any]:
    """Use one water/lava/powder-snow bucket on a cauldron and verify state."""
    contents = {
        "minecraft:water_bucket": "water",
        "minecraft:lava_bucket": "lava",
        "minecraft:powder_snow_bucket": "powder_snow",
    }
    content = contents.get(bucket_item)
    if not _valid_position(position):
        return _result(False, "invalid_input")
    if content is None:
        return _result(False, "unsupported_bucket")
    if not _capable(client):
        return _result(False, "unsupported_capability")
    block = _read(client, position)
    if not block or not str(block.get("id", "")).endswith("cauldron"):
        return _result(False, "wrong_block")
    block_id = block["id"]
    state = block.get("state") or {}
    if content in {"lava", "powder_snow"} and block_id != "minecraft:cauldron":
        return _result(False, "incompatible_cauldron")
    if content == "water" and block_id not in {"minecraft:cauldron", "minecraft:water_cauldron"}:
        return _result(False, "incompatible_cauldron")
    if content == "water" and block_id == "minecraft:water_cauldron" and state.get("level") == "3":
        return _result(False, "already_full")
    if not _interact(client, position, block_id, bucket_item, state if state else None):
        return _result(False, "interaction_rejected_or_uncertain")
    expected = {
        "water": "minecraft:water_cauldron",
        "lava": "minecraft:lava_cauldron",
        "powder_snow": "minecraft:powder_snow_cauldron",
    }[content]

    def content_changed(candidate):
        if candidate.get("id") != expected:
            return False
        after_state = candidate.get("state") or {}
        return content == "lava" or after_state.get("level") == "3"

    after = _wait(client, position, content_changed, 2.0, 0.1)
    return _result(
        after is not None,
        "filled" if after else "change_unverified",
        content=content,
        cauldron_state_changed=after is not None,
        bucket_consumption_observed=False,
    )


def empty_cauldron(client: Any, position: tuple[int, int, int], content: str) -> dict[str, Any]:
    """Fill an empty bucket from an observed water, lava, or powder-snow cauldron."""
    expected = {
        "water": "minecraft:water_cauldron",
        "lava": "minecraft:lava_cauldron",
        "powder_snow": "minecraft:powder_snow_cauldron",
    }.get(content)
    if not _valid_position(position):
        return _result(False, "invalid_input")
    if expected is None:
        return _result(False, "unsupported_content")
    if not _capable(client):
        return _result(False, "unsupported_capability")
    block = _read(client, position)
    if not block or block.get("id") != expected:
        return _result(False, "wrong_cauldron_content")
    state = block.get("state") or {}
    if content in {"water", "powder_snow"} and state.get("level") != "3":
        return _result(False, "cauldron_not_full")
    if not _interact(client, position, expected, "minecraft:bucket", state if state else None):
        return _result(False, "interaction_rejected_or_uncertain")
    after = _wait(client, position, lambda b: b.get("id") == "minecraft:cauldron", 2.0, 0.1)
    return _result(
        after is not None,
        "emptied" if after else "change_unverified",
        content=content,
        bucket_result_observed=False,
        cauldron_emptied=after is not None,
    )


def _nether(client: Any) -> bool:
    try:
        dimension = _data(client.transport.dispatch("get_dimension", {}))
    except Exception:
        return False
    return bool(dimension and dimension.get("dimension") == "minecraft:the_nether")


def charge_respawn_anchor(client: Any, position: tuple[int, int, int]) -> dict[str, Any]:
    """Charge one anchor with exact main-hand glowstone in the Nether."""
    if not _valid_position(position):
        return _result(False, "invalid_input")
    if not _capable(client):
        return _result(False, "unsupported_capability")
    if not _nether(client):
        return _result(False, "not_in_nether")
    block = _read(client, position)
    if not block or block.get("id") != "minecraft:respawn_anchor":
        return _result(False, "wrong_block")
    state = block.get("state") or {}
    charge = state.get("charges")
    if charge not in {"0", "1", "2", "3"}:
        return _result(False, "charge_unavailable")
    accepted = _interact(
        client,
        position,
        "minecraft:respawn_anchor",
        "minecraft:glowstone",
        {"charges": charge},
        "minecraft:the_nether",
    )
    after = (
        _wait(
            client,
            position,
            lambda b: b.get("id") == "minecraft:respawn_anchor"
            and (b.get("state") or {}).get("charges") != charge,
            2.0,
            0.1,
        )
        if accepted
        else None
    )
    new_charge = (after.get("state") or {}).get("charges") if after else charge
    charged = after is not None and str(new_charge).isdigit() and int(new_charge) == int(charge) + 1
    return _result(
        charged,
        "charged" if charged else "charge_unverified",
        charges=int(new_charge) if str(new_charge).isdigit() else None,
        spawn_established=False,
    )


def use_respawn_anchor(client: Any, position: tuple[int, int, int]) -> dict[str, Any]:
    """Use a charged anchor in Nether; this does not prove a spawn was set."""
    if not _valid_position(position):
        return _result(False, "invalid_input", spawn_established=False)
    if not _capable(client):
        return _result(False, "unsupported_capability", spawn_established=False)
    if not _nether(client):
        return _result(False, "not_in_nether", spawn_established=False)
    block = _read(client, position)
    if not block or block.get("id") != "minecraft:respawn_anchor":
        return _result(False, "wrong_block", spawn_established=False)
    state = block.get("state") or {}
    if state.get("charges") not in {"1", "2", "3", "4"}:
        return _result(False, "uncharged", spawn_established=False)
    accepted = _interact(
        client,
        position,
        "minecraft:respawn_anchor",
        "minecraft:air",
        {"charges": state["charges"]},
        "minecraft:the_nether",
    )
    return _result(
        accepted,
        "use_accepted" if accepted else "interaction_rejected_or_uncertain",
        spawn_established=False,
        acceptance_is_not_spawn_proof=accepted,
    )
