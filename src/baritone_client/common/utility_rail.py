"""Guarded, evidence-driven rail network and minecart operations."""

import math
import time
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .utility_blocks import response_data

_RAILS = {
    "rail": "minecraft:rail",
    "powered_rail": "minecraft:powered_rail",
    "detector_rail": "minecraft:detector_rail",
    "activator_rail": "minecraft:activator_rail",
}
_HORIZONTAL = {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}
_MAX_ROUTE = 64


def _point(value: Any) -> Tuple[int, int, int]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or any(type(part) is not int for part in value)
    ):
        raise ValueError("Each rail position must contain three integer coordinates")
    return tuple(value)


def _shape(route: Sequence[Tuple[int, int, int]], index: int) -> str:
    here = route[index]
    neighbors = []
    rises = []
    slope = False
    for other in (
        route[index - 1] if index else None,
        route[index + 1] if index + 1 < len(route) else None,
    ):
        if other is None:
            continue
        dx, dy, dz = other[0] - here[0], other[1] - here[1], other[2] - here[2]
        direction = _HORIZONTAL.get((dx, dz))
        if direction is None:
            raise ValueError("Rail route must move horizontally one block per segment")
        neighbors.append(direction)
        if dy > 0:
            rises.append(direction)
        slope = slope or bool(dy)
        if slope and len(neighbors) == 2:
            opposite = {"north": "south", "south": "north", "east": "west", "west": "east"}
            if neighbors[0] != opposite[neighbors[1]]:
                raise ValueError("Sloped rails must continue straight through the rise")
    # Only the lower rail points uphill. The upper cell can be level or
    # start another one-block rise in the same direction.
    if rises:
        if len(rises) > 1:
            raise ValueError("A rail cannot slope in two directions")
        return "ascending_" + rises[0]
    if len(neighbors) < 2:
        # Endpoints are straight rails and can be extended in either direction.
        axis = neighbors[0] if neighbors else "north"
        return "east_west" if axis in ("east", "west") else "north_south"
    pair = frozenset(neighbors)
    if pair in (frozenset(("north", "south")), frozenset(("east", "west"))):
        return "north_south" if "north" in pair else "east_west"
    for corner in ("south_east", "south_west", "north_west", "north_east"):
        if pair == frozenset(corner.split("_")):
            return corner
    raise ValueError("Rail route has an unsupported junction or reversal")


def validate_route(route: Any) -> List[Dict[str, Any]]:
    """Validate a simple contiguous track path, including corner and slope shapes."""
    if not isinstance(route, (list, tuple)) or not 2 <= len(route) <= _MAX_ROUTE:
        raise ValueError(f"Route must contain 2..{_MAX_ROUTE} explicit rail positions")
    points = [_point(point) for point in route]
    if len(set(points)) != len(points):
        raise ValueError("Rail route cannot revisit a position")
    rows = []
    for i, point in enumerate(points):
        if i:
            prev = points[i - 1]
            if abs(point[0] - prev[0]) + abs(point[2] - prev[2]) != 1 or abs(point[1] - prev[1]) > 1:
                raise ValueError(
                    "Rail route segments must be horizontally adjacent with at most one block of rise"
                )
        rows.append({"position": list(point), "shape": _shape(points, i)})
    return rows


def _call(client: Any, command: str, **params) -> Dict[str, Any]:
    result = response_data(client.transport.dispatch(command, params))
    if result is None:
        raise RuntimeError(f"No valid {command} evidence")
    return result


def _guard(guard):
    if not callable(guard):
        raise ValueError("A safety guard callback is required")
    guard()


def _loaded_block(client: Any, point: Tuple[int, int, int]) -> Dict[str, Any]:
    block = _call(client, "get_block", x=point[0], y=point[1], z=point[2])
    if block.get("loaded") is not True or not isinstance(block.get("id"), str):
        raise RuntimeError("Rail route includes an unloaded or unreadable block")
    return block


def _position(value: Any) -> Tuple[float, float, float]:
    try:
        pos = tuple(float(value[key]) for key in ("x", "y", "z"))
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("Minecart position was malformed") from None
    if not all(math.isfinite(v) for v in pos):
        raise RuntimeError("Minecart position was non-finite")
    return pos


def _centerline_distance(
    position: Sequence[float], plan: Sequence[Mapping[str, Any]]
) -> Tuple[float, float]:
    best_distance, best_progress = float("inf"), -1.0
    for index in range(len(plan) - 1):
        a, b = plan[index]["position"], plan[index + 1]["position"]
        start = (a[0] + 0.5, float(a[1]), a[2] + 0.5)
        end = (b[0] + 0.5, float(b[1]), b[2] + 0.5)
        vector = tuple(end[i] - start[i] for i in range(3))
        denom = sum(value * value for value in vector)
        t = max(0.0, min(1.0, sum((position[i] - start[i]) * vector[i] for i in range(3)) / denom))
        projected = tuple(start[i] + t * vector[i] for i in range(3))
        distance = math.dist(position, projected)
        if distance < best_distance:
            best_distance, best_progress = distance, index + t
    return best_distance, best_progress


def _validate_track(client: Any, plan: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    observed = []
    for row in plan:
        block = _loaded_block(client, tuple(row["position"]))
        if block["id"] != _RAILS[row["family"]] or block.get("state", {}).get("shape") != row["shape"]:
            raise RuntimeError("Requested ride route does not match observed rail family and shape")
        observed.append(block)
    return observed


def _rider_ok(status: Mapping[str, Any], cart_uuid: str) -> bool:
    return (
        status.get("minecart_uuid") == cart_uuid
        and status.get("riding") is True
        and status.get("player_riding") is True
        and status.get("occupied") is True
    )


def _ride(
    client: Any,
    cart_uuid: str,
    plan: Sequence[Mapping[str, Any]],
    timeout: float,
    guard,
    *,
    checked_origin=None,
) -> Dict[str, Any]:
    if (
        not isinstance(cart_uuid, str)
        or not cart_uuid
        or not math.isfinite(timeout)
        or not 1 <= timeout <= 120
    ):
        raise ValueError("Ride needs a minecart UUID and timeout in 1..120 seconds")
    start = time.monotonic()
    deadline = start + timeout
    _guard(guard)
    first = _call(client, "minecart_rider", action="status", minecart_uuid=cart_uuid)
    if not _rider_ok(first, cart_uuid):
        raise ValueError("Player must already be riding the exact minecart")
    # An already powered cart may move during mount acknowledgement.
    # Travel has already checked the origin and track before mounting.
    if checked_origin is None:
        checked_origin = _position(first.get("position"))
        _validate_track(client, plan)
    start_distance, progress = _centerline_distance(checked_origin, plan)
    if start_distance > 0.75 or progress > 0.25:
        raise ValueError("Minecart is not at the start of the requested route")
    current = first
    while True:
        if not _rider_ok(current, cart_uuid):
            raise RuntimeError("Minecart identity or rider state changed during ride")
        position = current.get("position")
        p = _position(position)
        distance, path_progress = _centerline_distance(p, plan)
        if distance > 0.75:
            raise RuntimeError("Minecart left the requested rail centerline")
        if path_progress + 0.05 < progress:
            raise RuntimeError("Minecart moved backward along the requested route")
        progress = max(progress, path_progress)
        if path_progress >= len(plan) - 1 - 0.05 and math.dist(p, checked_origin) >= 0.5:
            return {
                "verified": True,
                "minecart_uuid": cart_uuid,
                "rider_verified": True,
                "position": dict(position),
                "route_progress": progress,
                "status": current,
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.05, remaining))
        _guard(guard)
        current = _call(client, "minecart_rider", action="status", minecart_uuid=cart_uuid)
    raise TimeoutError("Minecart did not make verified progress along the requested route")


def run_rail(client: Any, job: Mapping[str, Any], *, guard) -> Dict[str, Any]:
    """Validate/build a bounded rail path or verify a player riding its exact minecart.

    Jobs use ``family``, ``action`` and an explicit ``route`` of block positions.
    Routes contain two or more explicit cells. Build never clears
    occupied blocks and requires solid support observations and a passing guard
    immediately before each placement.
    """
    if not isinstance(job, Mapping):
        raise ValueError("Rail job must be an object")
    family = job.get("family")
    if family not in _RAILS:
        raise ValueError("Unsupported rail family")
    action = job.get("action")
    route = job.get("route")
    if route is None:
        raise ValueError(
            "An explicit route is required; a single position never implies adjacent track"
        )
    plan = validate_route(route)
    families = job.get("families", [family] * len(plan))
    if (
        not isinstance(families, (list, tuple))
        or len(families) != len(plan)
        or any(value not in _RAILS for value in families)
    ):
        raise ValueError("families must contain one supported rail family per route position")
    for row, value in zip(plan, families):
        if value != "rail" and row["shape"] in {"south_east", "south_west", "north_west", "north_east"}:
            raise ValueError("Curves require ordinary rail")
        row["family"] = value
    capability = _call(client, "get_version").get("capabilities", {})
    if capability.get("utility_blocks_v1") is not True:
        raise RuntimeError("Bridge lacks guarded utility block support")
    evidence: Dict[str, Any] = {"family": family, "action": action, "route": plan}

    if action == "validate":
        for row in plan:
            point = tuple(row["position"])
            block = _loaded_block(client, point)
            if (
                block["id"] != _RAILS[row["family"]]
                or block.get("state", {}).get("shape") != row["shape"]
            ):
                raise RuntimeError("Observed rail family or shape differs from requested route")
            evidence.setdefault("observed", []).append(block)
        evidence["verified"] = True
        return evidence

    if action == "build":
        max_blocks = job.get("max_blocks", len(plan))
        if type(max_blocks) is not int or not 1 <= max_blocks <= 32 or len(plan) > max_blocks:
            raise ValueError("Build must explicitly bound the route to max_blocks 1..32")
        # Preflight every target, support and item quantity before mutation.
        from .inventory import count_item, select_item

        required = {name: families.count(name) for name in set(families)}
        for name, quantity in required.items():
            if count_item(client, _RAILS[name]) < quantity:
                raise RuntimeError("Insufficient rail inventory for the explicit route")
        for row in plan:
            point = tuple(row["position"])
            target = _loaded_block(client, point)
            support = _loaded_block(client, (point[0], point[1] - 1, point[2]))
            if target["id"] != "minecraft:air" or support["id"] in {
                "minecraft:air",
                "minecraft:cave_air",
                "minecraft:void_air",
                "minecraft:water",
                "minecraft:lava",
            }:
                raise RuntimeError(
                    "Rail build requires empty targets and non-fluid support below every rail"
                )
        _guard(guard)
        selected = None
        for row in plan:
            point = row["position"]
            _guard(guard)
            item = _RAILS[row["family"]]
            if selected != item:
                if not select_item(client, item, allow_swap=False):
                    raise RuntimeError("Could not select required rail stack; no placement dispatched")
                selected = item
            receipt = _call(
                client,
                "place_block",
                x=point[0],
                y=point[1],
                z=point[2],
                block=item,
                expected_item=item,
                expected_placed_block=item,
                support_face="up",
            )
            if receipt.get("placed") is not True or receipt.get("postcondition_verified") is not True:
                raise RuntimeError("Rail placement was not verified; stop and reconcile")
            evidence.setdefault("placements", []).append(receipt)
        # Rail shape is automatically resolved by vanilla after neighbors exist.
        evidence["observed"] = [_loaded_block(client, tuple(row["position"])) for row in plan]
        if any(
            block["id"] != _RAILS[row["family"]] or block.get("state", {}).get("shape") != row["shape"]
            for block, row in zip(evidence["observed"], plan)
        ):
            raise RuntimeError("Placed track did not converge to the requested shape")
        evidence["verified"] = True
        return evidence

    if action in {"mount", "dismount"}:
        _guard(guard)
        cart_uuid = job.get("minecart_uuid")
        if not isinstance(cart_uuid, str) or not cart_uuid:
            raise ValueError("Mount and dismount require minecart_uuid")
        result = _call(client, "minecart_rider", action=action, minecart_uuid=cart_uuid)
        if result.get("minecart_uuid") != cart_uuid or result.get("postcondition_verified") is not True:
            raise RuntimeError("Minecart rider action was not verified")
        expected = action == "mount"
        if (
            result.get("riding") is not expected
            or result.get("player_riding") is not expected
            or (expected and result.get("occupied") is not True)
        ):
            raise RuntimeError("Minecart rider state did not match requested action")
        return {**evidence, "verified": True, "rider": result}

    if action == "ride":
        _guard(guard)
        return {
            **evidence,
            **_ride(client, job.get("minecart_uuid"), plan, float(job.get("timeout", 30)), guard),
        }

    if action == "travel":
        cart_uuid = job.get("minecart_uuid")
        timeout = float(job.get("timeout", 30))
        if (
            not isinstance(cart_uuid, str)
            or not cart_uuid
            or not math.isfinite(timeout)
            or not 1 <= timeout <= 120
        ):
            raise ValueError("Travel needs minecart_uuid and timeout in 1..120 seconds")
        _validate_track(client, plan)
        _guard(guard)
        before = _call(client, "minecart_rider", action="status", minecart_uuid=cart_uuid)
        if (
            before.get("minecart_uuid") != cart_uuid
            or before.get("riding") is not False
            or before.get("player_riding") is not False
            or before.get("occupied") is not False
        ):
            raise ValueError("Travel requires the exact minecart at the origin with an empty seat")
        before_pos = _position(before.get("position"))
        before_distance, before_progress = _centerline_distance(before_pos, plan)
        if before_distance > 0.75 or before_progress > 0.25:
            raise ValueError("Minecart must be at the planned route origin before travel")
        _guard(guard)
        mounted = _call(client, "minecart_rider", action="mount", minecart_uuid=cart_uuid)
        if (
            mounted.get("minecart_uuid") != cart_uuid
            or mounted.get("postcondition_verified") is not True
            or mounted.get("riding") is not True
            or mounted.get("player_riding") is not True
            or mounted.get("occupied") is not True
        ):
            raise RuntimeError(
                "Minecart mount was not fully verified; do not retry without reconciliation"
            )
        ridden = _ride(client, cart_uuid, plan, timeout, guard, checked_origin=before_pos)
        # The only dismount attempt is after the ride observer confirms the destination.
        _guard(guard)
        dismounted = _call(client, "minecart_rider", action="dismount", minecart_uuid=cart_uuid)
        if (
            dismounted.get("minecart_uuid") != cart_uuid
            or dismounted.get("postcondition_verified") is not True
            or dismounted.get("riding") is not False
            or dismounted.get("player_riding") is not False
            or dismounted.get("occupied") is not False
        ):
            raise RuntimeError(
                "Destination reached but dismount is unverified; reconcile before continuing"
            )
        return {
            **evidence,
            "verified": True,
            "ride": ridden,
            "mount": mounted,
            "dismount": dismounted,
            "destination_confirmed": True,
        }
    raise ValueError("Unsupported rail action")
