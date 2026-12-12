"""Identify a joined chest from reciprocal block states, never from proximity."""

from __future__ import annotations

from typing import Mapping

from ..core.exceptions import CommandError, TransportError

Position = tuple[int, int, int]
_FACING = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}


def _data(raw):
    data = raw.get("data", raw) if isinstance(raw, Mapping) else None
    for layer in (raw, data):
        if (not isinstance(layer, Mapping) or layer.get("success", True) is not True
                or layer.get("error") or layer.get("snapshot_valid") is False
                or str(layer.get("status", "")).lower() in ("error", "failed", "failure")):
            raise ValueError("Unsuccessful container observation")
    return data


def observed_dimension(client):
    """A wrong dimension could retire the other half of an unrelated chest."""
    dimension = _data(client.transport.dispatch("get_state", {})).get("dimension")
    if not isinstance(dimension, str) or not dimension.strip():
        raise ValueError("Missing container dimension")
    return dimension


def _valid_slot(item):
    if not isinstance(item, Mapping) or type(item.get("slot")) is not int:
        return False
    count, item_id = item.get("count"), item.get("id")
    return (isinstance(item_id, str) and bool(item_id.strip())
            and type(count) is int and count >= 0
            and (item_id in ("minecraft:air", "air")) == (count == 0))


def complete_screen(raw, expected_size=None):
    """Require every bridge slot, including empty slots, before replacing a snapshot."""
    data = _data(raw)
    slots = data.get("slots")
    if not isinstance(slots, list):
        raise ValueError("Missing container slots")
    total = data.get("total_slots", len(slots))
    if type(total) is not int or total not in (63, 90) or (expected_size is not None and total != expected_size + 36):
        raise ValueError(f"Unsupported container layout: {total} total slots")
    if (len(slots) != total or not all(_valid_slot(item) for item in slots)
            or {item["slot"] for item in slots} != set(range(total))):
        raise ValueError("Incomplete container screen")
    return data


def _block(client, position):
    raw = client.transport.dispatch("get_block", dict(zip(("x", "y", "z"), position)))
    data = _data(raw)
    block = data.get("id")
    state = data.get("state")
    if block not in ("minecraft:chest", "minecraft:trapped_chest") or not isinstance(state, Mapping):
        return None, None, None
    return block, state.get("type"), state.get("facing")


def chest_partner(client, position: Position) -> Position | None:
    """A left half joins clockwise from its facing, a right half counterclockwise."""
    try:
        block, side, facing = _block(client, position)
        if side not in ("left", "right") or facing not in _FACING:
            return None
        dx, dz = _FACING[facing]
        sign = 1 if side == "left" else -1
        x, y, z = position
        other = (x - sign * dz, y, z + sign * dx)
        expected = "right" if side == "left" else "left"
        if _block(client, other) == (block, expected, facing):
            return other
    except (AttributeError, TypeError, ValueError, CommandError, TransportError):
        pass  # An unreadable or unloaded neighbor cannot identify a shared inventory.
    return None
