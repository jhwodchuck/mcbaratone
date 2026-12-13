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


def _view(client, here):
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


def _place(client, here, cell, reserve):
    x, y, z = cell
    if _read(client, "get_screen").get("type") not in ("InventoryMenu", "PlayerScreenHandler"):
        return "busy"
    if inventory.count_item(client, TORCH) <= reserve:
        return "reserve"
    if not inventory.select_item(client, TORCH, allow_swap=True):
        return "unavailable"
    if not _safe_stop(client, here):
        return "unsafe"
    if (_read(client, "get_block", x=x, y=y - 1, z=z).get("id") not in STONE
            or _read(client, "get_block", x=x, y=y, z=z).get("id") not in AIR):
        return "changed"
    client.transport.dispatch("place_block", {"x": x, "y": y, "z": z, "block": TORCH})
    actual = _read(client, "get_block", x=x, y=y, z=z).get("id")
    return "placed" if actual == TORCH else "unverified"


def check_path_light(client, live=None):
    """One bounded check between jobs or during a verified outbound tunnel stop."""
    traffic = getattr(client, "_path_traffic", None)
    if not isinstance(traffic, PathTraffic):
        return
    here = walking_cell(live) if live is not None else traffic.last
    if here is None or (live is not None and live.get("is_pathing") is not False):
        return
    now = time.time()
    claim = traffic.claim(here, now)
    if claim is None:
        return
    from ..automator.iron_stockpile import MIN_TORCHES

    reserve = MIN_TORCHES
    cell, visits = claim
    x, y, z = cell
    result = "unsafe"
    try:
        if _safe_stop(client, here):
            blocks = _view(client, here)
            covered = _lit_cells(blocks, here)
            traffic.covered(covered, now)
            if cell in covered:
                result = "covered"
            elif (blocks.get(cell, "minecraft:air") not in AIR
                  or blocks.get((x, y + 1, z), "minecraft:air") not in AIR
                  or blocks.get((x, y - 1, z)) not in STONE):
                result = "unsuitable"
            else:
                with exclusive_combat_action(client, blocking=False) as acquired:
                    result = _place(client, here, cell, reserve) if acquired else "busy"
                if result == "placed":
                    traffic.covered(_lit_cells({**blocks, cell: TORCH}, here), now)
    except INTERRUPTS:
        raise
    except Exception as exc:
        result = f"unverified_{type(exc).__name__}"
    if result == "reserve":
        traffic.state.custom_data["path_torch_refill"] = True
    elif result == "placed":
        traffic.state.custom_data.pop("path_torch_refill", None)
    observability.emit_event("path_light_check", position=cell, visits=visits,
                             threshold=traffic.threshold, outcome=result, reserve=reserve)
    if result != "covered":
        print(f"PATH LIGHT: {cell} after {visits} visits: {result}")
    return result
