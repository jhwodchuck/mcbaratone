"""Bounded, replay-safe dispatch for the bridge ``place_recipe`` command."""

from ..core.exceptions import CommandError, RouteError


# The bridge caps one request so its worst-case confirmation polling remains
# below the normal transport deadline.
PLACE_RECIPE_CHUNK_SIZE = 3
# The dispatcher owns a 30-second command deadline. Wait slightly longer so it
# can return a structured outcome instead of abandoning a sent mutation.
PLACE_RECIPE_TIMEOUT_SECONDS = 32.0


def safe_refusal(data):
    """Only a verified rejection before mutation permits another route."""
    return (isinstance(data, dict) and data.get("retry_safe") is True
            and data.get("crafted") is False and type(data.get("crafts_completed")) is int
            and data["crafts_completed"] == 0 and data.get("count", 0) == 0)


def dispatch_craft(client, route, payload):
    """Return None only for an unsupported route or an explicit safe refusal."""
    try:
        response = client.transport.dispatch(route, payload, timeout=PLACE_RECIPE_TIMEOUT_SECONDS)
    except RouteError:
        return None
    except CommandError as exc:
        response = exc.response or {}
        if safe_refusal(response.get("data", response)):
            return None
        raise
    data = response.get("data", response) if isinstance(response, dict) else {}
    if safe_refusal(data):
        return None
    if not isinstance(data, dict) or data.get("retry_safe") is False:
        raise RuntimeError(f"Unverified collection for {route}, refusing duplicate fallback")
    if not data or any(
        part.get("error") or part.get("success") is False or part.get("status") in ("error", "failed")
        for part in (response, data)
    ):
        raise RuntimeError(f"Unconfirmed {route}, refusing duplicate fallback")
    return data


def try_place_recipe(
    client,
    result_id: str,
    placements,
    crafts: int = 1,
    output_per_recipe: int = 1,
) -> bool:
    """Try bounded native crafting without replaying an uncertain mutation."""
    if crafts <= 0:
        return False

    crafts_remaining = crafts
    crafts_completed = 0
    while crafts_remaining > 0:
        chunk = min(PLACE_RECIPE_CHUNK_SIZE, crafts_remaining)
        payload = {
            "placements": [
                {"selector": selector, "grid_slot": slot}
                for selector, slot in placements
            ],
            "expected_output": result_id,
            "expected_count": output_per_recipe,
            "crafts": chunk,
        }
        data = dispatch_craft(client, "place_recipe", payload)
        if data is None and not crafts_completed:
            return False
        data = data or {}
        completed = data.get("crafts_completed")
        if (data.get("crafted") is True and type(completed) is int
                and completed == chunk and not data.get("error")):
            crafts_completed += chunk
            crafts_remaining -= chunk
            continue
        confirmed = crafts_completed + (completed if type(completed) is int else 0)
        raise RuntimeError(
            f"place_recipe stopped after {confirmed}/{crafts} confirmed crafts for {result_id}; "
            "refusing duplicate fallback"
        )

    return True
