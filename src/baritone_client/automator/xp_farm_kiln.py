"""Guarded, bounded transfers for one home charcoal kiln.

Generic furnace searches can discover this block too. Never collect a
batch unless its recipe and exact counts match our saved load.
"""

from ..common import harness_ops
from ..common.chest_pairs import _data, _valid_slot
from ..common.furnace_tending import _click
from .station_jobs import require

CHARCOAL = "minecraft:charcoal"


def _read(client, sync=None, held=None):
    screen = _data(client.transport.dispatch("get_screen", {}))
    slots = screen.get("slots")
    token = screen.get("sync_id")
    require(screen.get("type") == "FurnaceMenu" and type(token) is int and token > 0
            and (sync is None or token == sync) and screen.get("total_slots") == 39
            and isinstance(slots, list) and len(slots) == 39
            and all(_valid_slot(row) and row["slot"] == i for i, row in enumerate(slots)),
            "unverified kiln menu")
    if held:
        cursor = screen.get("cursor") or {}
        require(screen.get("cursor_empty") is False
                and (cursor.get("id"), cursor.get("count")) == held, "unexpected cursor")
    else:
        require(screen.get("cursor_empty") is True, "cursor occupied")
    return token, slots


def _put(client, sync, slots, item, n, dest):
    source = next((s for s in slots[3:] if s["id"] == item and s["count"] >= n), None)
    require(source and not slots[dest]["count"], "missing stack or busy kiln")
    idx, count = source["slot"], source["count"]
    _click(client, sync, idx, 0)
    for i in range(n):
        _, current = _read(client, sync, (item, count - i))
        require(not current[idx]["count"] and current[dest]["count"] == i
                and (not i or current[dest]["id"] == item), "kiln transfer changed")
        _click(client, sync, dest, 1)
    if count > n:
        _, current = _read(client, sync, (item, count - n))
        require(not current[idx]["count"], "source slot changed")
        _click(client, sync, idx, 0)
    _, after = _read(client, sync)
    require(after[idx]["count"] == count - n and (count == n or after[idx]["id"] == item),
            "kiln source delta unverified")
    return after


def load(client, position, choose, guard):
    require(harness_ops.open_container(client, position, attempts=1), "kiln unavailable")
    try:
        guard()
        sync, slots = _read(client)
        require(not any(s["count"] for s in slots[:3]), "kiln occupied")
        log, n, fuel = choose(slots[3:])
        slots = _put(client, sync, slots, log, n, 0)
        require(slots[0]["id"] == log and slots[0]["count"] == n and not slots[2]["count"],
                "log transfer unverified")
        guard()
        slots = _put(client, sync, slots, fuel, 1, 1)
        require(slots[0]["id"] == log and slots[0]["count"] == n
                and (not slots[1]["count"] or (slots[1]["count"] == 1 and slots[1]["id"] == fuel))
                and not slots[2]["count"], "fuel transfer unverified")
        return {"log": log, "count": n, "fuel": fuel, "position": list(position)}
    finally:
        client.transport.dispatch("close_screen", {})


def collect(client, position, batch, guard):
    require(harness_ops.open_container(client, position, attempts=1), "kiln unavailable")
    try:
        guard()
        sync, slots = _read(client)
        raw, fuel, out = slots[:3]
        if not any(s["count"] for s in slots[:3]):
            return None  # Another user collected it. No observed XP to claim.
        require(not fuel["count"] and (not raw["count"] or raw["id"] == batch["log"])
                and (not out["count"] or out["id"] == CHARCOAL)
                and raw["count"] + out["count"] == batch["count"], "kiln batch changed")
        if raw["count"]:
            return False
        before = sum(s["count"] for s in slots[3:] if s["id"] == CHARCOAL)
        client.transport.dispatch("inventory_click", {"slot": 2, "type": "QUICK_MOVE",
                                                       "button": 0, "sync_id": sync})
        _, after = _read(client, sync)
        require(not any(s["count"] for s in after[:3])
                and sum(s["count"] for s in after[3:] if s["id"] == CHARCOAL) == before + batch["count"],
                "charcoal pickup unverified")
        return True
    finally:
        client.transport.dispatch("close_screen", {})
