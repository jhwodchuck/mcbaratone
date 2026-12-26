"""Opportunistic lighting at a safe stop. This code never issues a movement goal."""

from __future__ import annotations

from collections import deque
import time

from .. import observability
from . import inventory
from .combat_action import exclusive_combat_action
from .defense import assess_threats
from .path_traffic import PathTraffic, walking_cell
from .tasks import (
    IncrementalProgressRequired, PacingHoldRequired, PlayerDeathDetected,
    ProgressRecoveryRequired, SurvivalRecoveryRequired,
)
from .tunnel_planner import STONE, TORCHES
from .tunnel_travel_defense import _snapshot_failure

TORCH = "minecraft:torch"
AIR = {"minecraft:air", "minecraft:cave_air"}
LIGHTS = TORCHES | {"minecraft:lantern", "minecraft:soul_lantern", "minecraft:glowstone",
                    "minecraft:sea_lantern", "minecraft:shroomlight", "minecraft:jack_o_lantern"}
RADIUS = 6
STEPS = ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, 1, 0), (0, -1, 0))
INTERRUPTS = (PlayerDeathDetected, SurvivalRecoveryRequired, ProgressRecoveryRequired,
              IncrementalProgressRequired, PacingHoldRequired)


def _read(client, route, **params):
    raw = client.transport.dispatch(route, params)
    for data in (raw, raw.get("data", raw) if isinstance(raw, dict) else None):
        if (not isinstance(data, dict) or data.get("error") or data.get("success") is False
                or data.get("snapshot_valid") is False or data.get("complete") is False
                or data.get("status") in ("error", "failed", "failure")):
            raise ValueError(f"invalid {route}")
    return data


def block_light(block):
    """Only an explicit, valid block-light reading can supersede the proxy."""
    if "block_light" not in block:
        return None
    value = block["block_light"]
    if type(value) is not int or not 0 <= value <= 15:
        raise ValueError("invalid block light")
    return value


def _safe_stop(client, here):
    state = _read(client, "get_state")
    food = state.get("food_level")
    if (walking_cell(state) != here or state.get("is_pathing") is not False
            or state["health"] < 16 or type(food) is not int or not 12 <= food <= 20
            or state.get("on_fire") is not False or state.get("eyes_in_water") is not False):
        return False
    frame = _read(client, "get_combat_snapshot", radius=12)
    if _snapshot_failure(frame, here, here, None):
        return False
    player = frame["player"]
    return (player["is_on_ground"] and player["health"] >= 16
            and tuple(player["block_position"][k] for k in "xyz") == here
            and not assess_threats(frame["entities"], player))


def _view(client, here, readings=None):
    """The bridge omits air. A malformed or empty view is not a clear path."""
    voxels = _read(client, "get_view", radius=RADIUS)["voxels"]
    if not isinstance(voxels, list) or not voxels:
        raise ValueError("missing blocks")
    blocks = {}
    for row in voxels:
        cell = tuple(row[k] for k in "xyz")
        block = row["id"]
        if (any(type(v) is not int or abs(v - old) > RADIUS for v, old in zip(cell, here))
                or not isinstance(block, str) or not block.startswith("minecraft:") or cell in blocks):
            raise ValueError("invalid block view")
        blocks[cell] = block
        if readings is not None and "block_light" in row:
            readings[cell] = block_light(row)
    return blocks


def _lit_cells(blocks, here):
    """Conservative proxy for block light. Only trace open faces from a light."""
    sources = {p for p, block in blocks.items() if block in LIGHTS}
    covered = set(sources)
    frontier = deque((p, 0) for p in sources)
    while frontier:
        (x, y, z), distance = frontier.popleft()
        if distance == RADIUS:
            continue
        for dx, dy, dz in STEPS:
            p = x + dx, y + dy, z + dz
            if (p in covered or blocks.get(p, "minecraft:air") not in AIR
                    or any(abs(a - b) > RADIUS for a, b in zip(p, here))):
                continue
            covered.add(p)
            frontier.append((p, distance + 1))
    return covered


def _place(client, here, cell, reserve, *, measured=False):
    x, y, z = cell
    if _read(client, "get_screen").get("type") not in ("InventoryMenu", "PlayerScreenHandler"):
        return "busy"
    if inventory.count_item(client, TORCH) <= reserve:
        return "reserve"
    from .offhand_place import try_place

    def refusal():
        if not _safe_stop(client, here):
            return "unsafe"
        spot = _read(client, "get_block", x=x, y=y, z=z)
        if (_read(client, "get_block", x=x, y=y - 1, z=z).get("id") not in STONE
                or spot.get("id") not in AIR or block_light(spot)
                or (measured and block_light(spot) is None)):
            return "changed"
        return None

    placed = try_place(client, cell, TORCH, guard=lambda: refusal() is None)
    if placed is False:
        return "unverified"
    if placed is None:
        if not inventory.select_item(client, TORCH, allow_swap=True):
            return "unavailable"
        if reason := refusal():
            return reason
        client.transport.dispatch("place_block", {"x": x, "y": y, "z": z, "block": TORCH})
    actual = _read(client, "get_block", x=x, y=y, z=z)
    return "placed" if actual.get("id") == TORCH and (not measured or block_light(actual)) else "unverified"


def check_path_light(client, live=None, *, previous=None):
    """One bounded check between jobs or during a verified outbound tunnel stop."""
    traffic = getattr(client, "_path_traffic", None)
    if not isinstance(traffic, PathTraffic):
        return
    here = walking_cell(live) if live is not None else traffic.last
    if here is None or (live is not None and live.get("is_pathing") is not False):
        return
    now = time.time()
    claim = traffic.claim(here, now, outbound=live is not None, previous=previous)
    if claim is None:
        return
    from ..automator.iron_stockpile import MIN_TORCHES

    reserve = MIN_TORCHES
    cell, visits = claim
    x, y, z = cell
    result = "unsafe"
    level, coverage = None, "unknown"
    try:
        if _safe_stop(client, here):
            readings = {}
            blocks = _view(client, here, readings)
            spot = _read(client, "get_block", x=x, y=y, z=z)
            if spot.get("id") != blocks.get(cell, "minecraft:air") and not (
                    spot.get("id") in AIR and cell not in blocks):
                raise ValueError("path cell changed")
            level = block_light(spot)
            if level is None:
                level = readings.get(cell)
            coverage = "measured" if level is not None else "inferred"
            covered = _lit_cells(blocks, here) if level is None else ({cell} if level else set())
            if cell in covered:
                traffic.covered(covered, now)
                result = "covered"
            elif (blocks.get(cell, "minecraft:air") not in AIR
                  or blocks.get((x, y + 1, z), "minecraft:air") not in AIR
                  or blocks.get((x, y - 1, z)) not in STONE):
                result = "unsuitable"
            else:
                with exclusive_combat_action(client, blocking=False) as acquired:
                    result = _place(client, here, cell, reserve, measured=level is not None) if acquired else "busy"
                if result == "placed":
                    traffic.covered(_lit_cells({**blocks, cell: TORCH}, here) if level is None else {cell}, now)
    except INTERRUPTS:
        raise
    except Exception as exc:
        result = f"unverified_{type(exc).__name__}"
    if result == "reserve":
        custom = traffic.state.custom_data
        custom["path_torch_refill"] = True
        # Request the next scheduled home pass, without blocking the traveler.
        record = custom.get("base_lighting")
        if isinstance(record, dict) and type(record.get("next_check")) in (int, float):
            record["next_check"] = min(record["next_check"], now + 300)
    elif result == "placed":
        traffic.state.custom_data.pop("path_torch_refill", None)
    observability.emit_event("path_light_check", position=cell, visits=visits,
                             threshold=traffic.threshold, outcome=result, reserve=reserve,
                             outbound=live is not None, block_light=level, coverage=coverage)
    if result != "covered":
        print(f"PATH LIGHT: {cell} after {visits} visits: {result}")
    return result
