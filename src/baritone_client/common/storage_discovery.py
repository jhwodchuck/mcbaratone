"""Keep speculative Eye material searches local and out of the hunt retry loop."""

import math
import time

from ..observability import emit_diagnostic
from .food_supply import _base_anchor
from .storage_access import unavailable
from .storage_machines import reserved_sites
from .storage_safety import MAX_STORAGE_TOUR_VERTICAL
from .warehouse_planner import _player_sites


DISCOVERY_SECONDS = 900
LOCAL_RADIUS = 16


def eye_material_targets(client, state, catalog, live, ranked, limit, travel, vertical):
    """Take reachable hits first. Otherwise rotate one home probe per interval.

    The catalog is queried on every pass. Only speculation is rate limited,
    including failed approaches which never update last_inventory_scan.
    """
    dimension = live.get("dimension")
    position = live.get("block_position")
    if (not dimension or not isinstance(position, dict)
            or not all(type(position.get(k)) is int for k in "xyz")
            or live.get("success") is False or live.get("error") or live.get("status") == "error"
            or limit <= 0):
        return []
    here = tuple(position[k] for k in "xyz")
    home = _base_anchor(state)
    excluded = _player_sites(catalog.list_containers()) | reserved_sites(catalog)
    deferred = unavailable(state)
    hits, probes = [], []
    for tier, distance, cell in ranked:
        if (dimension, cell) in excluded or cell in deferred:
            continue
        height = abs(here[1] - cell[1])
        if ((travel is not None and distance > max(0, travel))
                or (vertical is not None and height > max(0, vertical))):
            continue
        if tier == 0:
            hits.append(cell)
        elif (dimension == "minecraft:overworld" and home and distance <= LOCAL_RADIUS
              and height <= MAX_STORAGE_TOUR_VERTICAL and math.dist(home, cell) <= LOCAL_RADIUS
              and abs(home[1] - cell[1]) <= MAX_STORAGE_TOUR_VERTICAL):
            probes.append(cell)

    scope = (getattr(catalog, "world_id", None), dimension)
    now = time.monotonic()
    previous, due, history = getattr(client, "_eye_storage_probe", (None, 0, {}))
    if previous != scope:
        due, history = 0, {}

    if hits:
        reason, targets = "known_stock", hits[:limit]
    elif not probes:
        reason, targets = "no_local_candidate", []
    elif now < due:
        reason, targets = "discovery_cooldown", []
    else:
        # Ties preserve distance order. Charge before navigation, even if
        # the approach is interrupted or the screen cannot be verified.
        cell = min(probes, key=lambda p: history.get(p, -1))
        history.pop(cell, None)
        history[cell] = now
        if len(history) > 64:
            history.pop(next(iter(history)))
        due = now + DISCOVERY_SECONDS
        client._eye_storage_probe = scope, due, history
        reason, targets = "discovery", [cell]
    emit_diagnostic("storage_plan", direction="withdraw", purpose="eye_materials",
                    reason=reason, candidates=len(ranked), reachable_hits=len(hits),
                    local_probes=len(probes), targets=targets, discovery_retry_s=max(0, int(due - now)))
    return targets
